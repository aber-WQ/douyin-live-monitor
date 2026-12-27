"""Reproducible synthetic DB/view benchmark. Never opens an existing user DB."""
import argparse
from collections import Counter
import json
from pathlib import Path
import statistics
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from live_monitor import __version__
from live_monitor.database import Database
from live_monitor.reporting import day_key,day_start

def fixture(directory,count):
    marker=directory/'BENCHMARK_FIXTURE.json'
    if directory.exists():
        meta=json.loads(marker.read_text('utf-8'))
        assert meta['synthetic_only'] and meta['events']==count
        return meta
    directory.mkdir(parents=True)
    db=Database(directory);today=day_key(time.time());edge=day_start(today)
    ids=[]
    for k in range(5):
        iid=db.add_streamer(dict(web_rid=str(600000+k),anchor_id=str(700000+k),nickname='合成负载'+str(k),url='https://live.douyin.com/'+str(600000+k)))
        db.set_enabled(iid,False);ids.append(iid)
    db.set_setting('collection',{'transport':'message_ws','max_rooms':5})
    start=time.perf_counter();rows=[];parts=[];rollups=[];links=[]
    def flush():
        with db.connection:
            db.connection.executemany('''INSERT INTO gifts(event_key,streamer_id,room_id,gift_id,gift_name,sender_key,
             quantity,observed_at,updated_at,sender_name,sender_level,unit_diamonds,sent_at,recipient_id,capture_scope,
             accounting_version,raw_group_id,count_source,raw_repeat_count) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',rows)
            db.connection.executemany('INSERT INTO rollup_events VALUES(?,?,?,?,?,?,?)',rollups)
            db.connection.executemany('INSERT INTO rollup_parts VALUES(?,?,?)',parts)
            db.connection.executemany('INSERT INTO gift_event_links VALUES(?,?)',links)
        rows.clear();parts.clear();rollups.clear();links.clear()
    for i in range(count):
        k=i%5;offset=i%7;day=day_key(edge-offset*86400);at=edge-offset*86400+3600+i%3600
        cross=i%101==0;quantity=3+i%7;key=f'synthetic:{i:012}';gift=str(i%31+1);name='合成礼物'+gift
        recipient=None if i%37==0 else str(800000+k) if i%19==0 else str(700000+k)
        kind='unknown_anchor' if recipient is None else 'other' if recipient==str(800000+k) else 'anchor'
        price=None if i%17==0 else int(gift)*3;room=str(900000+k) if offset<=1 or cross else str(910000+offset*10+k)
        if cross:
            day=day_key(edge-86400);at=edge-2
            parts.extend([(key,day,1),(key,today,quantity-1)])
        else:parts.append((key,day,quantity))
        rows.append((key,ids[k],room,gift,name,'sender'+str(i%15000),quantity,at,
            edge+3600 if cross else at,'合成用户'+str(i%15000),i%75,price,at,recipient,'anchor',2,str(i),'repeat_count',quantity))
        rollups.append((key,ids[k],gift,name,kind,price,quantity));links.append(('m:'+key,key))
        if len(rows)>=5000:flush()
    if rows:flush()
    with db.connection:
        db.connection.execute('''INSERT INTO daily_gifts SELECT g.streamer_id,p.day,g.gift_id,g.gift_name,e.recipient_kind,
          SUM(p.quantity),SUM(COALESCE(p.quantity*g.unit_diamonds,0)),SUM(CASE WHEN g.unit_diamonds IS NULL THEN p.quantity ELSE 0 END)
          FROM rollup_parts p JOIN gifts g ON g.event_key=p.event_key JOIN rollup_events e ON e.event_key=g.event_key
          GROUP BY g.streamer_id,p.day,g.gift_id,g.gift_name,e.recipient_kind''')
    for k,iid in enumerate(ids):
        db.snapshot({'id':iid,'room_id':str(900000+k),'hour_start':int(time.time()//3600)*3600,'popularity':120000+k,'supporters':25+k,'online':1000+k})
    meta={'synthetic_only':True,'events':count,'anchors':5,'days':7,'ids':ids,'day':today,'seed_seconds':round(time.perf_counter()-start,3)}
    db.connection.execute('PRAGMA wal_checkpoint(TRUNCATE)');db.close()
    marker.write_text(json.dumps(meta,indent=2),'utf-8');return meta

def run(directory,output,count,repeats):
    meta=fixture(directory,count);db=Database(directory);sql=Counter()
    def trace(statement):
        text=statement.lstrip().upper()
        sql['statements']+=1
        if text.startswith(('SELECT','WITH')):sql['selects']+=1
    db.readers.trace_callback=trace
    ids=meta['ids'];new=hasattr(db,'today_gift_views')
    def clear():
        with db.lock:db.summary_cache.clear();db.summary_cutoffs.clear();db.read_cache.clear()
    def main_view():
        if new:return db.today_gift_views(ids)
        return {iid:{'gifts':db.gift_summary(iid,str(900000+k)),'today_gifts':db.today_totals(iid)} for k,iid in enumerate(ids)}
    def detail():
        if new:return db.today_detail(ids[0])
        return db.detail(ids[0],1,str(900000),False,False)
    def main_one_dirty():
        db.invalidate_summaries(ids[0],str(900000))
        return main_view()
    def detail_other_dirty():
        db.invalidate_summaries(ids[1],str(900001))
        return detail()
    results={}
    for label,operation,cold in [('main_cold',main_view,True),('main_hot',main_view,False),('detail_cold',detail,True),('detail_hot',detail,False),('main_one_anchor_dirty',main_one_dirty,False),('detail_other_anchor_dirty',detail_other_dirty,False)]:
        values=[]
        if not cold:operation()
        sql.clear();cpu=time.process_time()
        for _ in range(repeats):
            if cold:clear()
            started=time.perf_counter();value=operation();values.append((time.perf_counter()-started)*1000)
        results[label]={'median_ms':round(statistics.median(values),3),'max_ms':round(max(values),3),
            'cpu_ms':round((time.process_time()-cpu)*1000,3),'queries':dict(sql),'payload_bytes':len(json.dumps(value,ensure_ascii=False).encode())}
    db.close()
    report={'version':__version__,'synthetic_only':True,'scope':'database and serialized gift views; not live feed or browser',
        'cache_probes':'Revision invalidations only, no gifts modified in timing runs','fixture':meta,'database_bytes':(directory/'monitor.db').stat().st_size,'repeats':repeats,'results':results}
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8')
    print(json.dumps({k:v['median_ms'] for k,v in results.items()}))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--data',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--events',type=int,default=350000);p.add_argument('--repeats',type=int,default=8);a=p.parse_args()
    run(a.data.resolve(),a.output.resolve(),a.events,a.repeats)
