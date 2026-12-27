"""Today's allocated gifts. Original event quantities/prices and retention stay intact."""
import json,time
from .identities import report_streamers,representative,report_targets
from .read_model import daily_views_query,read_query
from .reporting import day_key,day_start


class TodayGifts:
    def _today_join(self,targets,args,day):
        # Pick the smaller existing index range. A sparse live room must not
        # scan every other room's day, nor a dense dashboard all seven days.
        day_rows=self.connection.execute('SELECT COUNT(*) FROM rollup_parts WHERE day=?',(day,)).fetchone()[0]
        target_rows=self.connection.execute(f'''WITH {targets} SELECT COUNT(*) FROM (
          SELECT 1 FROM targets t JOIN rollup_events e ON e.streamer_id=t.streamer_id LIMIT ?)''',
          [*args,day_rows+1]).fetchone()[0]
        if target_rows<=day_rows:
            return '''FROM targets t CROSS JOIN rollup_events e ON e.streamer_id=t.streamer_id
              CROSS JOIN rollup_parts p ON p.event_key=e.event_key JOIN gifts g ON g.event_key=e.event_key'''
        return '''FROM rollup_parts p CROSS JOIN rollup_events e ON e.event_key=p.event_key
          JOIN targets t ON t.streamer_id=e.streamer_id JOIN gifts g ON g.event_key=e.event_key'''

    def _today_targets(self,identifiers):
        return report_targets(report_streamers(self.connection),identifiers)

    @daily_views_query
    def today_gift_views(self,identifiers,now=None):
        day=day_key(time.time() if now is None else now)
        targets,args=self._today_targets(identifiers)
        joins=self._today_join(targets,args,day)
        rows=self.connection.execute(f'''WITH {targets}
          SELECT t.id,g.gift_id,g.gift_name,MAX(g.icon) icon,SUM(p.quantity) quantity,
          COUNT(DISTINCT g.sender_key) senders,MAX(g.updated_at) updated_at,
          SUM(CASE WHEN g.sender_key IS NULL THEN p.quantity ELSE 0 END) unknown_sender_quantity,
          MIN(e.unit_diamonds) min_unit_diamonds,MAX(e.unit_diamonds) max_unit_diamonds,
          SUM(COALESCE(p.quantity*e.unit_diamonds,0)) known_diamonds,
          SUM(CASE WHEN e.unit_diamonds IS NULL THEN p.quantity ELSE 0 END) unpriced_quantity,
          MAX(CASE WHEN g.accounting_version<2 THEN 1 ELSE 0 END) counts_need_review
          {joins}
          WHERE p.day=? AND p.quantity>0 AND (t.room_scope=1 OR e.recipient_kind IN ('anchor','unknown_anchor'))
          GROUP BY t.id,g.gift_id,g.gift_name ORDER BY t.id,updated_at DESC''',[*args,day]).fetchall()
        totals=self.connection.execute(f'''WITH {targets} SELECT t.id,COALESCE(SUM(d.quantity),0) quantity,
          COALESCE(SUM(d.known_diamonds),0) known_diamonds,COALESCE(SUM(d.unpriced_quantity),0) unpriced_quantity
          FROM targets t JOIN daily_gifts d ON d.streamer_id=t.streamer_id
          WHERE d.day=? AND (t.room_scope=1 OR d.recipient_kind IN ('anchor','unknown_anchor')) GROUP BY t.id''',[*args,day]).fetchall()
        amounts={row['id']:{k:row[k] for k in ['quantity','known_diamonds','unpriced_quantity']} for row in totals}
        legacy,reasons=self._batch_review_flags(targets,args,day,day_key(day_start(day)+86400))
        result={}
        for identifier in identifiers:
            amount=amounts.get(identifier,{'quantity':0,'known_diamonds':0,'unpriced_quantity':0})
            total={**amount,'day':day,'review_reasons':reasons[identifier],
                   'counts_need_review':bool(reasons[identifier] or identifier in legacy and day<=legacy[identifier] and amount['quantity'])}
            result[identifier]={'gift_day':day,'gifts':[],'today_gifts':total}
        for row in rows:
            gift=dict(row);identifier=gift.pop('id')
            gift['counts_need_review']=bool(gift['counts_need_review'] or result[identifier]['today_gifts']['counts_need_review'])
            result[identifier]['gifts'].append(gift)
        return result

    @read_query
    def today_detail(self, identifier, *, include_senders=False, now=None):
        now = time.time() if now is None else now
        day = day_key(now)
        # The read facade can pin a dashboard summary from this exact revision.
        # If there isn't one, use the same accounting query on this snapshot.
        view = self.summary_cache.get(('today_view', identifier, day))
        if view is None:
            view = self.today_gift_views([identifier], now)[identifier]
        totals = dict(senders=0, unknown_sender_quantity=0, unnamed_records=0)
        donors, records = [], []
        if view['gifts']:
            result = self._detail_rows(identifier, day, include_senders)
            totals = {key: result[key] for key in totals}
            if include_senders:
                donors = json.loads(result['donors'])
            review = view['today_gifts']['counts_need_review']
            records = [{**r, 'counts_need_review': bool(r['accounting_version'] < 2 or review)}
                       for r in json.loads(result['recent'])]
        streamer = representative(self.connection, identifier)
        return {
            **view, 'gift_scope': streamer['gift_scope'] if streamer else 'anchor',
            'streamer_id': identifier, 'points': [], 'recent_gifts': records,
            'captured_at': time.time(), 'date_basis': 'day_allocation',
            'gift_totals': {**view['today_gifts'], **totals,
                            'gift_types': len(view['gifts']), 'top_senders': donors},
            'top_senders': donors if include_senders else None,
        }

    def _detail_rows(self, identifier, day, include_senders):
        targets, args = self._today_targets([identifier])
        joins = self._today_join(targets, args, day)
        # No icons, names or other wide fields in the temporary aggregate.
        # Only fetch full metadata for the newest 30 records and up to 5 winners.
        cte = f'''WITH {targets}, allocated AS MATERIALIZED (
          SELECT g.rowid record_id,g.event_key,g.sender_key,g.updated_at,g.sender_name IS NULL unnamed,
                 p.quantity day_quantity,e.unit_diamonds day_price {joins}
          WHERE p.day=? AND p.quantity>0 AND (t.room_scope=1 OR e.recipient_kind IN ('anchor','unknown_anchor'))
        )'''
        fields = ['event_key','gift_id','gift_name','updated_at','observed_at','sender_name','sender_level',
                  'room_id','sent_at','recipient_name','recipient_id','capture_scope','accounting_version','count_source']
        record_json = ','.join("'"+field+"',"+field for field in fields)
        donor_query = 'NULL'
        if include_senders:
            cte += ''', winners AS MATERIALIZED (
              SELECT sender_key,SUM(day_quantity) quantity,
                     SUM(COALESCE(day_quantity*day_price,0)) known_diamonds,
                     SUM(CASE WHEN day_price IS NULL THEN day_quantity ELSE 0 END) unpriced_quantity,
                     MAX(updated_at) last_gift_at
              FROM allocated WHERE sender_key IS NOT NULL GROUP BY sender_key
              ORDER BY known_diamonds DESC,quantity DESC,sender_key LIMIT 5
            )'''
            donor_query = '''(SELECT json_group_array(json_object(
              'sender_key',sender_key,'quantity',quantity,'known_diamonds',known_diamonds,
              'unpriced_quantity',unpriced_quantity,'sender_name',sender_name,
              'sender_level',sender_level,'last_gift_at',last_gift_at)) FROM (
                SELECT w.*,g.sender_name,g.sender_level FROM winners w CROSS JOIN gifts g ON g.rowid=(
                  SELECT record_id FROM allocated a WHERE a.sender_key=w.sender_key AND a.updated_at=w.last_gift_at
                  ORDER BY a.event_key DESC LIMIT 1
                ) ORDER BY w.known_diamonds DESC,w.quantity DESC,w.sender_key
            ))'''
        return self.connection.execute(cte + f'''SELECT COUNT(DISTINCT sender_key) senders,
          COALESCE(SUM(CASE WHEN sender_key IS NULL THEN day_quantity ELSE 0 END),0) unknown_sender_quantity,
          COALESCE(SUM(unnamed),0) unnamed_records,
          (SELECT json_group_array(json_object({record_json},'quantity',day_quantity,'combo_quantity',quantity,
            'unit_diamonds',day_price,'total_diamonds',day_quantity*day_price)) FROM (
              SELECT g.*,r.day_quantity,r.day_price FROM (
                SELECT record_id,day_quantity,day_price FROM allocated
                ORDER BY updated_at DESC,event_key DESC LIMIT 30
              ) r CROSS JOIN gifts g ON g.rowid=r.record_id
              ORDER BY g.updated_at DESC,g.event_key DESC
          )) recent, {donor_query} donors FROM allocated''', [*args, day]).fetchone()
