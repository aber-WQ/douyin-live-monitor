"""Durable gift/day aggregates and collection gaps; no long-lived sender profiles."""
from datetime import datetime,date,timedelta,timezone
from collections import defaultdict
import json,time
from .read_model import read_query
from .identities import report_streamers,representative,report_targets

TZ=timezone(timedelta(hours=8))
def day_key(at):return datetime.fromtimestamp(at,TZ).date().isoformat()
def day_start(day):return datetime.combine(date.fromisoformat(day),datetime.min.time(),TZ).timestamp()
def parts(start,end):
    while start<end:
        day=day_key(start);edge=day_start(day)+86400;finish=min(end,edge)
        yield day,finish-start
        start=finish

class Reporting:
    def _init_reporting(self):
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS report_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS daily_gifts(
          streamer_id TEXT,day TEXT,gift_id TEXT,gift_name TEXT,recipient_kind TEXT,
          quantity INTEGER NOT NULL DEFAULT 0,known_diamonds INTEGER NOT NULL DEFAULT 0,unpriced_quantity INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(streamer_id,day,gift_id,gift_name,recipient_kind));
        CREATE TABLE IF NOT EXISTS rollup_events(
          event_key TEXT PRIMARY KEY,streamer_id TEXT,gift_id TEXT,gift_name TEXT,recipient_kind TEXT,
          unit_diamonds INTEGER,quantity INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS rollup_parts(event_key TEXT,day TEXT,quantity INTEGER NOT NULL,PRIMARY KEY(event_key,day));
        CREATE INDEX IF NOT EXISTS rollup_parts_day ON rollup_parts(day,event_key);
        CREATE INDEX IF NOT EXISTS rollup_event_streamer ON rollup_events(streamer_id,event_key);
        CREATE TABLE IF NOT EXISTS capture_events(
          id INTEGER PRIMARY KEY,streamer_id TEXT,kind TEXT,reason TEXT,start_at REAL,end_at REAL,last_seen REAL,accounted_until REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS capture_open ON capture_events(streamer_id) WHERE end_at IS NULL;
        CREATE INDEX IF NOT EXISTS capture_time ON capture_events(start_at);
        CREATE TABLE IF NOT EXISTS daily_gaps(
          streamer_id TEXT,day TEXT,kind TEXT,count INTEGER NOT NULL DEFAULT 0,seconds REAL NOT NULL DEFAULT 0,
          PRIMARY KEY(streamer_id,day,kind));
        CREATE TABLE IF NOT EXISTS report_runtime(id INTEGER PRIMARY KEY CHECK(id=1),at REAL,clean INTEGER,members TEXT);
        CREATE TABLE IF NOT EXISTS daily_online(
          streamer_id TEXT,day TEXT,peak INTEGER,weighted_total REAL NOT NULL DEFAULT 0,
          seconds REAL NOT NULL DEFAULT 0,samples INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(streamer_id,day));
        """)
        with self.lock,self.connection:
            ready=self.connection.execute("SELECT value FROM report_meta WHERE key='initialized'").fetchone()
            if not ready:
                for row in self.connection.execute('SELECT * FROM gifts ORDER BY observed_at,event_key'):
                    self._rollup_gift(dict(row),row['sent_at'] or row['observed_at'])
                self.connection.execute("INSERT INTO report_meta VALUES('initialized',?)",(str(time.time()),))
            self._online_last={}
            if not self.connection.execute("SELECT 1 FROM report_meta WHERE key='online_initialized'").fetchone():
                for row in self.connection.execute('SELECT streamer_id AS id,room_id,at,online FROM snapshots ORDER BY snapshots.streamer_id,snapshots.at,snapshots.id'):
                    self._online_sample(dict(row),row['at'])
                self.connection.execute("INSERT INTO report_meta VALUES('online_initialized',?)",(str(time.time()),))
            self._online_last={}
            # The original rows/settings remain untouched for upgrade verification.
        self.gift_revision=0
        self.summary_epoch=0
        self.summary_revisions={}
        self.metadata_revisions={}
        self.summary_cache={}

    def _recipient_kind(self,row):
        anchor=self.connection.execute('SELECT anchor_id FROM streamers WHERE id=?',(row['streamer_id'],)).fetchone()
        if row.get('recipient_id'):
            return 'anchor' if anchor and str(anchor[0])==str(row['recipient_id']) else 'other'
        return 'unknown_anchor' if row.get('capture_scope')=='anchor' else 'unknown_room'

    def _daily_delta(self,meta,day,quantity,sign=1):
        price=meta['unit_diamonds']
        self.connection.execute("""INSERT INTO daily_gifts VALUES(?,?,?,?,?,?,?,?)
          ON CONFLICT(streamer_id,day,gift_id,gift_name,recipient_kind) DO UPDATE SET
          quantity=quantity+excluded.quantity,known_diamonds=known_diamonds+excluded.known_diamonds,
          unpriced_quantity=unpriced_quantity+excluded.unpriced_quantity""",
          (meta['streamer_id'],day,meta['gift_id'],meta['gift_name'],meta['recipient_kind'],
           sign*quantity,sign*quantity*price if price is not None else 0,sign*quantity if price is None else 0))

    def _rollup_gift(self,row,at):
        key=row['event_key'];old=self.connection.execute('SELECT * FROM rollup_events WHERE event_key=?',(key,)).fetchone()
        new={k:row[k] for k in ['streamer_id','gift_id','gift_name','unit_diamonds','quantity']}
        new['recipient_kind']=self._recipient_kind(row)
        if old and all(old[k]==new[k] for k in new):return False
        allocations=self.connection.execute('SELECT day,quantity FROM rollup_parts WHERE event_key=?',(key,)).fetchall()
        if old and any(old[k]!=new[k] for k in ['recipient_kind','unit_diamonds','gift_name']):
            for part in allocations:
                self._daily_delta(old,part['day'],part['quantity'],-1)
                self._daily_delta(new,part['day'],part['quantity'])
        delta=new['quantity']-(old['quantity'] if old else 0)
        if delta>0:
            day=day_key(at)
            self.connection.execute("""INSERT INTO rollup_parts VALUES(?,?,?)
              ON CONFLICT(event_key,day) DO UPDATE SET quantity=quantity+excluded.quantity""",(key,day,delta))
            self._daily_delta(new,day,delta)
        self.connection.execute("""INSERT INTO rollup_events VALUES(?,?,?,?,?,?,?)
          ON CONFLICT(event_key) DO UPDATE SET recipient_kind=excluded.recipient_kind,
          unit_diamonds=excluded.unit_diamonds,quantity=excluded.quantity,gift_name=excluded.gift_name""",
          (key,new['streamer_id'],new['gift_id'],new['gift_name'],new['recipient_kind'],new['unit_diamonds'],new['quantity']))
        return True

    def _report_scope(self,identifier):
        row=representative(self.connection,identifier)
        return '' if row and row['gift_scope']=='room' else " AND recipient_kind IN ('anchor','unknown_anchor')"

    def _online_sample(self,row,at,remember=True):
        identifier=row['id'];value=row.get('online');previous=self._online_last.get(identifier)
        if remember:self._online_last[identifier]=(at,value,row.get('room_id'))
        if value is None:return
        self.connection.execute('''INSERT INTO daily_online(streamer_id,day,peak,samples) VALUES(?,?,?,1)
          ON CONFLICT(streamer_id,day) DO UPDATE SET peak=MAX(peak,excluded.peak),samples=samples+1''',(identifier,day_key(at),value))
        if previous and previous[1] is not None and previous[2]==row.get('room_id') and 0<at-previous[0]<=30:
            for day,seconds in parts(previous[0],at):
                self.connection.execute('''INSERT INTO daily_online(streamer_id,day,weighted_total,seconds) VALUES(?,?,?,?)
                  ON CONFLICT(streamer_id,day) DO UPDATE SET
                  weighted_total=weighted_total+excluded.weighted_total,seconds=seconds+excluded.seconds''',
                  (identifier,day,previous[1]*seconds,seconds))

    @read_query
    def today_totals(self,identifier,now=None):
        day=day_key(now or time.time());key=('today',identifier,day)
        with self.lock:
            if key not in self.summary_cache:
                where,args=self._identity_filter(identifier)
                r=self.connection.execute(f"""SELECT COALESCE(SUM(quantity),0) quantity,
                   COALESCE(SUM(known_diamonds),0) known_diamonds,COALESCE(SUM(unpriced_quantity),0) unpriced_quantity
                   FROM daily_gifts WHERE {where} AND day=?"""+self._report_scope(identifier),(*args,day)).fetchone()
                self.summary_cache[key]={**dict(r),'day':day}
                self.summary_cache[key]=self._today_flags(identifier,day,self.summary_cache[key])
            return dict(self.summary_cache[key])

    def _today_flags(self,identifier,day,totals):
        legacy=self._legacy_day(identifier)
        reasons=self.review_info(identifier,day,(date.fromisoformat(day)+timedelta(days=1)).isoformat())
        return {**totals,'day':day,'review_reasons':reasons,
            'counts_need_review':bool(reasons or legacy and day<=legacy and totals['quantity'])}

    def _batch_review_flags(self, targets, args, start, end):
        legacy={r[0]:r[1] for r in self.connection.execute(f"""WITH {targets}
            SELECT t.id,MAX(l.through_day) FROM targets t CROSS JOIN gift_legacy_days l
            ON l.streamer_id=t.streamer_id GROUP BY t.id""",args)}
        reasons=defaultdict(list)
        for key,reason in self.connection.execute(f"""WITH {targets}
            SELECT DISTINCT t.id,r.reason FROM targets t CROSS JOIN gift_review_days r
            ON r.streamer_id=t.streamer_id WHERE r.day>=? AND r.day<? ORDER BY t.id,r.reason""",(*args,start,end)):
            reasons[key].append(reason)
        return legacy,reasons

    @read_query
    def reports(self,period='day',value=None,compare=False):
        today=datetime.now(TZ).date()
        try:
            if period=='month':
                start=date.fromisoformat((value or today.strftime('%Y-%m'))+'-01')
                end=(start.replace(day=28)+timedelta(days=4)).replace(day=1)
            elif period in {'day','week'}:
                start=date.fromisoformat(value or today.isoformat())
                if period=='week':start-=timedelta(days=start.weekday())
                end=start+timedelta(days=7 if period=='week' else 1)
            else:raise ValueError()
            if start.year<2000 or start.year>2100:raise ValueError()
        except (ValueError,TypeError):raise ValueError('请选择有效的日期、周起始日期或月份') from None
        groups=report_streamers(self.connection)
        targets,args=report_targets(groups)
        window=[*args,start.isoformat(),end.isoformat()]
        join="""FROM targets t CROSS JOIN daily_gifts d ON d.streamer_id=t.streamer_id
            WHERE (t.room_scope=1 OR d.recipient_kind IN ('anchor','unknown_anchor'))"""
        sums="SUM(d.quantity) quantity,SUM(d.known_diamonds) known_diamonds,SUM(d.unpriced_quantity) unpriced_quantity"
        parts_by_id=[]
        for fields,order in (('d.gift_id,d.gift_name','known_diamonds DESC,quantity DESC,d.gift_id,d.gift_name'),('d.day','d.day')):
            by_id=defaultdict(list)
            for row in self.connection.execute(f"""WITH {targets} SELECT t.id,{fields},{sums} {join}
                AND d.day>=? AND d.day<? GROUP BY t.id,{fields} HAVING SUM(d.quantity)>0 ORDER BY t.id,{order}""",window):
                item=dict(row)
                by_id[item.pop('id')].append(item)
            parts_by_id.append(by_id)
        gifts,days=parts_by_id
        limits={r[0]:tuple(r)[1:] for r in self.connection.execute(f"""WITH {targets}
            SELECT t.id,MIN(d.day),MAX(d.day) {join} AND d.quantity>0 GROUP BY t.id""",args)}
        gaps={r[0]:tuple(r)[1:] for r in self.connection.execute(f"""WITH {targets}
            SELECT t.id,SUM(d.count),SUM(d.seconds) FROM targets t CROSS JOIN daily_gaps d
            ON d.streamer_id=t.streamer_id WHERE d.day>=? AND d.day<? GROUP BY t.id""",window)}
        online={r[0]:tuple(r)[1:] for r in self.connection.execute(f"""WITH {targets}
            SELECT t.id,MAX(d.peak),SUM(d.weighted_total),SUM(d.seconds),SUM(d.samples)
            FROM targets t CROSS JOIN daily_online d ON d.streamer_id=t.streamer_id
            WHERE d.day>=? AND d.day<? GROUP BY t.id""",window)}
        legacy,reasons=self._batch_review_flags(targets,args,start.isoformat(),end.isoformat())
        rows=[]
        for streamer in groups:
            key=streamer['id']
            first,last=limits.get(key,(None,None))
            gap_count,gap_seconds=gaps.get(key,(0,0))
            peak,weight,seconds,samples=online.get(key,(None,None,0,0))
            rows.append({**streamer,'gifts':gifts[key],'days':days[key],
                **{k:sum(g[k] for g in gifts[key]) for k in ('quantity','known_diamonds','unpriced_quantity')},
                'first_data_day':first,'last_data_day':last,'interruption_count':gap_count,'interruption_seconds':gap_seconds,
                'peak_online':peak,'average_online':weight/seconds if seconds else None,
                'online_seconds':seconds or 0,'online_samples':samples or 0,'review_reasons':reasons[key],
                'counts_need_review':bool(reasons[key] or key in legacy and any(d['day']<=legacy[key] for d in days[key]))})
        meta=self.connection.execute("SELECT value FROM report_meta WHERE key='initialized'").fetchone()
        result={'period':period,'from':start.isoformat(),'to':end.isoformat(),'rows':rows,'summary_initialized_at':float(meta[0]),
                'timezone':'Asia/Shanghai','detail_days':7,'legacy_counts_through_day':self.setting('gift_accounting_legacy_through_day')}
        if compare:
            before=start-timedelta(days=1 if period=='day' else 7 if period=='week' else 1)
            result['previous']=self.reports(period,before.strftime('%Y-%m') if period=='month' else before.isoformat())
        return result

    def _gap_advance(self,event,until):
        until=max(event['accounted_until'],until)
        for day,seconds in parts(event['accounted_until'],until):
            self.connection.execute("""INSERT INTO daily_gaps VALUES(?,?,?,0,?)
              ON CONFLICT(streamer_id,day,kind) DO UPDATE SET seconds=seconds+excluded.seconds""",
              (event['streamer_id'],day,event['kind'],seconds))
        self.connection.execute('UPDATE capture_events SET last_seen=?,accounted_until=? WHERE id=?',(until,until,event['id']))

    def record_capture(self,identifier,kind,reason='',at=None):
        at=at if at is not None else time.time()
        with self.lock,self.connection:
            self._record_capture(identifier,kind,reason,at)

    def _record_capture(self,identifier,kind,reason,at):
        old=self.connection.execute('SELECT * FROM capture_events WHERE streamer_id=? AND end_at IS NULL',(identifier,)).fetchone()
        if old:
            at=max(at,old['accounted_until'])
            self._gap_advance(old,at)
            if old['kind']==kind:return
            self.connection.execute('UPDATE capture_events SET end_at=? WHERE id=?',(at,old['id']))
        if kind:
            self.connection.execute('INSERT INTO capture_events(streamer_id,kind,reason,start_at,last_seen,accounted_until) VALUES(?,?,?,?,?,?)',
                                    (identifier,kind,str(reason or '')[:80],at,at,at))
            self.connection.execute("""INSERT INTO daily_gaps VALUES(?,?,?,1,0)
              ON CONFLICT(streamer_id,day,kind) DO UPDATE SET count=count+1""",(identifier,day_key(at),kind))
    def start_capture_runtime(self,members,now=None):
        now=now or time.time()
        with self.lock,self.connection:
            previous=self.connection.execute('SELECT * FROM report_runtime WHERE id=1').fetchone()
            for event in self.connection.execute('SELECT * FROM capture_events WHERE end_at IS NULL').fetchall():
                self._gap_advance(event,event['last_seen'])
                self.connection.execute('UPDATE capture_events SET end_at=last_seen WHERE id=?',(event['id'],))
            if previous and previous['at']<now:
                for identifier in json.loads(previous['members']):
                    kind='program_stopped' if previous['clean'] else 'abnormal_exit'
                    # Create a closed gap for the time when no process could receive messages.
                    self._record_capture(identifier,kind,'程序未运行，直播状态未确认',previous['at'])
                    self._record_capture(identifier,None,'',now)
            self.connection.execute('INSERT OR REPLACE INTO report_runtime VALUES(1,?,0,?)',(now,json.dumps(members)))

    def capture_heartbeat(self,members,now=None,clean=False):
        now=now or time.time()
        with self.lock,self.connection:
            self.connection.execute('INSERT OR REPLACE INTO report_runtime VALUES(1,?,?,?)',(now,int(clean),json.dumps(members)))

    def touch_capture_events(self,now=None):
        now=now or time.time()
        with self.lock,self.connection:
            for event in self.connection.execute('SELECT * FROM capture_events WHERE end_at IS NULL').fetchall():
                self._gap_advance(event,now)

    @read_query
    def interruptions(self,identifier=None,page=1,page_size=50,as_of=None):
        from .database import retention_cutoff
        now=time.time()
        as_of=now if as_of is None else as_of
        if page<1 or not 1<=page_size<=200:raise ValueError('分页参数无效')
        with self.lock:
            where='WHERE start_at>=? OR end_at IS NULL OR end_at>=?'
            args=[retention_cutoff(),retention_cutoff()]
            if identifier:
                identity,identifiers=self._identity_filter(identifier)
                where='WHERE '+identity+' AND (start_at>=? OR end_at IS NULL OR end_at>=?)'
                args=[*identifiers,*args]
            where='WHERE ('+where[6:]+') AND start_at<=?'
            args.append(as_of)
            total=self.connection.execute('SELECT COUNT(*) FROM capture_events '+where,args).fetchone()[0]
            rows=self.connection.execute('SELECT capture_events.*,streamers.nickname FROM capture_events LEFT JOIN streamers ON streamers.id=capture_events.streamer_id '+where+' ORDER BY capture_events.start_at DESC,capture_events.id DESC LIMIT ? OFFSET ?',[*args,page_size,(page-1)*page_size]).fetchall()
            return {'items':[{**dict(r),'duration':max(0,min(r['end_at'] or r['last_seen'],as_of)-r['start_at'])} for r in rows],
                    'captured_at':now,'as_of':as_of,'page':page,'pages':max(1,(total+page_size-1)//page_size),'total':total}

    def clear_reports(self,before):
        from .database import retention_cutoff
        try:boundary=date.fromisoformat(before)
        except (TypeError,ValueError):raise ValueError('日期格式应为YYYY-MM-DD') from None
        if boundary.isoformat()>day_key(retention_cutoff()):raise ValueError('只能清理七天明细保留期之前的汇总')
        with self.lock,self.connection:
            self.connection.execute('DELETE FROM daily_gifts WHERE day<?',(before,))
            self.connection.execute('DELETE FROM daily_gaps WHERE day<?',(before,))
            self.connection.execute('DELETE FROM daily_online WHERE day<?',(before,))
            self.invalidate_summaries()

