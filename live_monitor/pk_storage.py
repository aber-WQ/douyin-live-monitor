"""One core PK row per verified anchor/room/battle, using the existing WAL pool."""
import json
import copy
import math
import time

from .reporting import day_key
from .pk_results import settle


def initialize(connection):
    connection.executescript('''
    CREATE TABLE IF NOT EXISTS pk_rounds(
      anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,battle_id TEXT NOT NULL,
      streamer_id TEXT NOT NULL,day TEXT NOT NULL,sort_at REAL NOT NULL,
      started_at REAL,scheduled_end REAL,finished_at REAL,updated_at REAL NOT NULL,
      state TEXT NOT NULL,result TEXT NOT NULL,own_score TEXT,opponents TEXT NOT NULL,
      content TEXT NOT NULL,PRIMARY KEY(anchor_id,room_id,battle_id));
    CREATE INDEX IF NOT EXISTS pk_anchor_room ON pk_rounds(anchor_id,room_id,sort_at DESC,battle_id);
    CREATE INDEX IF NOT EXISTS pk_anchor_day ON pk_rounds(anchor_id,day,sort_at DESC,battle_id);
    CREATE INDEX IF NOT EXISTS pk_day ON pk_rounds(day,sort_at DESC,anchor_id);
    CREATE INDEX IF NOT EXISTS pk_history_order ON pk_rounds(sort_at DESC,anchor_id,battle_id DESC,state,updated_at);
    ''')


class PKStorage:
    def __init__(self,database):self.db=database

    @staticmethod
    def _repair(record):
        """Project legacy evidence without turning a stale reader into a writer."""
        if record and record.get('state') == 'finished' and (
            record.get('result') == 'unknown' or any('result' not in p for p in record['players'])
        ):
            derived=copy.deepcopy(record)
            settle(derived)
            if record.get('result') in ('unknown',derived['result']):
                return derived
        return record

    def save(self,record):
        anchor,room,battle=(record[k] for k in ['anchor_id','room_id','battle_id'])
        if not all(isinstance(v,str) and v.isdigit() and int(v)>0 for v in [anchor,room,battle]):
            raise ValueError('PK身份缺失')
        first=record.get('started_at') or record['first_observed_at']
        if not math.isfinite(first) or first<=0:raise ValueError('PK时间无效')
        own=record.get('own_score')
        if own is not None and (not isinstance(own,str) or not own.isdigit()):raise ValueError('PK积分无效')
        names=' / '.join(p.get('nickname','') for p in record['players'] if p['anchor_id']!=anchor)
        values=(anchor,room,battle,record['streamer_id'],day_key(first),first,
                record.get('started_at'),record.get('scheduled_end'),record.get('finished_at'),record['updated_at'],
                record['state'],record.get('result','unknown'),own,names,json.dumps(record,ensure_ascii=False,separators=(',',':')))
        with self.db.lock,self.db.connection:
            self.db.connection.execute('''INSERT INTO pk_rounds VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(anchor_id,room_id,battle_id) DO UPDATE SET
              streamer_id=excluded.streamer_id,day=excluded.day,sort_at=excluded.sort_at,
              started_at=excluded.started_at,scheduled_end=excluded.scheduled_end,finished_at=excluded.finished_at,
              updated_at=excluded.updated_at,state=excluded.state,result=excluded.result,
              own_score=excluded.own_score,opponents=excluded.opponents,content=excluded.content''',values)

    def latest(self,anchor,room):
        with self.db.readers.snapshot() as c:
            row=c.execute('SELECT content FROM pk_rounds WHERE anchor_id=? AND room_id=? ORDER BY sort_at DESC,battle_id DESC LIMIT 1',(anchor,room)).fetchone()
            record=json.loads(row[0]) if row else None
        return self._repair(record)

    def get(self,anchor,room,battle):
        with self.db.readers.snapshot() as c:
            row=c.execute('SELECT content FROM pk_rounds WHERE anchor_id=? AND room_id=? AND battle_id=?',(anchor,room,battle)).fetchone()
            record=json.loads(row[0]) if row else None
        return self._repair(record)

    def session_summary(self,anchor,room):
        result={'rounds':0,'wins':0,'losses':0,'draws':0,'unknown_results':0,'interrupted_rounds':0,'finished_rounds':0,
                'confirmed_scored_rounds':0,'cumulative_score':None,'peak_score':None,'average_score':None,'win_rate':None}
        total=0;peak=None
        with self.db.readers.snapshot() as c:
            rows=c.execute("""SELECT state,result,own_score,
                CASE WHEN result='unknown' AND state='finished' THEN content END evidence
                FROM pk_rounds WHERE anchor_id=? AND room_id=?""",(anchor,room))
            for row in rows:
                result['rounds']+=1
                if row['state']=='finished':
                    result['finished_rounds']+=1
                    outcome=self._repair(json.loads(row['evidence']))['result'] if row['evidence'] else row['result']
                    key={'win':'wins','loss':'losses','draw':'draws'}.get(outcome,'unknown_results');result[key]+=1
                    if row['own_score'] is not None:
                        score=int(row['own_score']);total+=score;peak=score if peak is None else max(peak,score)
                        result['confirmed_scored_rounds']+=1
                elif row['state']!='active':
                    result['unknown_results']+=1
                    result['interrupted_rounds']+=1
        count=result['confirmed_scored_rounds'];decided=result['wins']+result['losses']+result['draws']
        if count:result.update(cumulative_score=str(total),peak_score=str(peak),average_score={'sum':str(total),'count':count})
        if decided:result['win_rate']=result['wins']/decided
        return result

    def identity(self,streamer_id):
        with self.db.readers.snapshot() as c:
            row=c.execute("SELECT id,anchor_id,nickname FROM streamers WHERE id=? AND anchor_id NOT IN ('','0')",(streamer_id,)).fetchone()
            if not row:raise ValueError('未找到已核实主播')
            return dict(row)

    def history(self,*,streamer_id=None,day=None,opponent='',page=1,page_size=30,as_of=None):
        if type(page) is not int or not 1<=page<=100000 or type(page_size) is not int or not 1<=page_size<=100:
            raise ValueError('PK分页参数无效')
        if len(opponent)>80:raise ValueError('对手筛选过长')
        as_of=time.time() if as_of is None else as_of
        if not isinstance(as_of,(int,float)) or not math.isfinite(as_of) or not 0<as_of<=time.time()+5:raise ValueError('PK查询时间无效')
        clauses=["state!='active'",'updated_at<=?'];args=[as_of]
        if streamer_id:
            clauses.append('anchor_id=?');args.append(self.identity(streamer_id)['anchor_id'])
        if day:
            from datetime import date
            try:
                if date.fromisoformat(day).isoformat()!=day:raise ValueError()
            except (ValueError,TypeError):raise ValueError('PK日期格式应为YYYY-MM-DD') from None
            clauses.append('day=?');args.append(day)
        if opponent:clauses.append("opponents LIKE ? ESCAPE '\\'");args.append('%'+opponent.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%')
        where=' AND '.join(clauses)
        with self.db.readers.snapshot() as c:
            total=c.execute('SELECT COUNT(*) FROM pk_rounds WHERE '+where,args).fetchone()[0]
            rows=c.execute('SELECT content FROM pk_rounds WHERE '+where+' ORDER BY sort_at DESC,anchor_id,battle_id DESC LIMIT ? OFFSET ?',(*args,page_size,(page-1)*page_size)).fetchall()
            items=[json.loads(r[0]) for r in rows]
        items = [self._repair(record) for record in items]
        for record in items:
            if record.pop('contribution_ranks', None):
                record['has_contribution_ranks'] = True
            if record.pop('observed_contribution_ranks', None):
                record['has_observed_contribution_ranks'] = True
        return {'items':items,'total':total,'page':page,'page_size':page_size,'as_of':as_of,'date_basis':'北京时间PK开始日期；开始未知时为首次观测日期'}
