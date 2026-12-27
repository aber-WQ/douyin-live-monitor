"""Local synthetic WS capacity probe; never connects to Douyin or loads auth.

Run: python scripts/verify_public_capacity.py --seconds 15 --output report.json
The local server is included in CPU/memory figures; results aren't platform capacity.
"""
import argparse,asyncio,json,os,statistics,sys,tempfile,threading,time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch
from contextlib import ExitStack

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed
from live_monitor.database import Database
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.public_monitor import PublicMonitor
from live_monitor.sources import GuestDouyinClient
from live_monitor.process_resources import OwnedProcessSampler
from live_monitor.vendor.douyin_proto import PushFrame,Response,Message,RoomUserSeqMessage,GiftMessage,GiftStruct,User,Common


class LocalFrames:
    def __init__(self,interval=.25):
        self.interval=interval;self.active={};self.peaks={};self.connections=0;self.acks=0;self.headers=[]
        self.ready=threading.Event();self.loop=asyncio.new_event_loop()
        self.thread=threading.Thread(target=self.run,name='synthetic-ws-server',daemon=True)
        self.gift_payload=bytes(GiftMessage(common=Common(room_id=0,create_time=int(time.time())),gift_id=9,
            gift=GiftStruct(id=9,name='SYNTHETIC',diamond_count=1),total_count=1,user=User(id=1)))

    async def handler(self,ws):
        key=ws.request.path.lstrip('/');self.headers.append(dict(ws.request.headers))
        self.active[key]=self.active.get(key,0)+1;self.peaks[key]=max(self.peaks.get(key,0),self.active[key]);self.connections+=1
        async def receive():
            async for raw in ws:
                if PushFrame().parse(raw).payload_type=='ack':self.acks+=1
        reader=asyncio.create_task(receive());sequence=0
        try:
            while True:
                sequence+=1
                # Gift messages are intentionally mixed in: guests must ignore
                # them, even though the shared decoder ACKs the valid envelope.
                response=Response(messages_list=[Message(method='WebcastRoomUserSeqMessage',payload=bytes(RoomUserSeqMessage(total=sequence))),
                    Message(method='WebcastGiftMessage',payload=self.gift_payload)],need_ack=True,internal_ext='synthetic',cursor=str(sequence),heartbeat_duration=1)
                await ws.send(bytes(PushFrame(log_id=sequence,payload=bytes(response))))
                await asyncio.sleep(self.interval)
        except ConnectionClosed:pass
        finally:
            self.active[key]-=1;reader.cancel();await asyncio.gather(reader,return_exceptions=True)

    async def main(self):
        self.stop_signal=asyncio.Event()
        async with serve(self.handler,'127.0.0.1',0,ping_interval=None) as server:
            self.port=server.sockets[0].getsockname()[1];self.ready.set();await self.stop_signal.wait()

    def run(self):
        asyncio.set_event_loop(self.loop)
        try:self.loop.run_until_complete(self.main())
        finally:self.loop.close()

    def __enter__(self):self.thread.start();assert self.ready.wait(5);return self
    def __exit__(self,*args):
        self.loop.call_soon_threadsafe(self.stop_signal.set);self.thread.join(5);assert not self.thread.is_alive()


def fake_guest(row,consumer,room):
    client=GuestDouyinClient();client.viewer_id='123456789';client._guest_bootstrapped=True
    return client


def run(size,seconds,interval=2):
    with tempfile.TemporaryDirectory() as directory,LocalFrames(interval) as server,ExitStack() as patches:
        db=Database(directory)
        manager=SimpleNamespace(db=db,cache_at=0,record_diagnostic=Mock())
        manager.live_status=LiveStatusWatcher(Mock(),lambda _:None,spacing=0)
        hub=manager.public=PublicMonitor(manager)
        for index in range(size):
            db.add_streamer({'anchor_id':str(9000+index),'web_rid':str(100001+index),
                'nickname':'SYNTHETIC'+str(index),'url':f'https://live.douyin.com/{100001+index}'})
        streamers=db.streamers();manager.live_status.sync(streamers);hub.sync(streamers)
        for index,row in enumerate(streamers):
            room={**row,'room_id':str(8000+index),'status':2}
            manager.live_status.confirm_live(row['id'],room);hub.changed(row['id'],{'stream_status':'live'},room)
        patches.enter_context(patch.object(hub,'prepare',side_effect=fake_guest))
        patches.enter_context(patch('live_monitor.message_api.MessageAPI.websocket_url',lambda api:f'ws://127.0.0.1:{server.port}/{api.room["room_id"]}'))
        patches.enter_context(patch('live_monitor.message_api.MessageAPI.websocket_cookie',return_value='ttwid=synthetic-anonymous'))
        start=time.monotonic();cpu=time.process_time();samples=[];first=None;sql=[]
        db.connection.set_trace_callback(sql.append)
        try:
            hub.start();deadline=start+seconds
            while time.monotonic()<deadline:
                rows=[r.view() for r in list(hub.rows.values())]
                if first is None and all(r.get('online_at') for r in rows):first=time.monotonic()-start
                t=time.perf_counter()
                db.snapshot_many(rows)
                elapsed=(time.perf_counter()-t)*1000
                resources=OwnedProcessSampler().view()
                samples.append({'at':time.monotonic()-start,'connections':hub.statistics()['guest_connections'],
                    'threads':threading.active_count(),'sample_sql_ms':elapsed,'fresh_rows':sum(bool(r.get('online_at') and time.time()-r['online_at']<2) for r in rows),
                    'working_bytes':resources.get('working_bytes')})
                time.sleep(.5)
            result={'rooms':size,'synthetic_only':True,'frame_interval_seconds':interval,'duration_seconds':time.monotonic()-start,'all_rooms_first_update_seconds':first,
                'steady_fresh_rows':min((s['fresh_rows'] for s in samples if first is not None and s['at']>=first),default=0),
                'guest_connections_peak':max(s['connections'] for s in samples),'peak_python_threads_including_server':max(s['threads'] for s in samples),
                'sample_all_rooms_ms_median':statistics.median(s['sample_sql_ms'] for s in samples),
                'sql_selects':sum(q.lstrip().upper().startswith('SELECT') for q in sql),'sql_statements':len(sql),
                'cpu_percent_normalized':100*(time.process_time()-cpu)/(time.monotonic()-start)/max(1,os.cpu_count() or 1),
                'working_bytes_max':max(s['working_bytes'] or 0 for s in samples),'server_connections':server.connections,'server_acks':server.acks,
                'no_account_cookies':all('sessionid' not in h.get('cookie','') for h in server.headers),
                'gift_rows':db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],
                'maximum_physical_connections_per_room':max(server.peaks.values(),default=0)}
        finally:
            t=time.monotonic();hub.stop();manager.live_status.stop();result_cleanup={'shutdown_seconds':time.monotonic()-t,'hub_thread_alive':hub.thread.is_alive()}
            db.close()
        result.update(result_cleanup);return result


def status_run(size):
    """Real default scheduler, synthetic 20 ms offline HTTP responses."""
    checks={};active=peak=0;guard=threading.Lock();overlaps=[];changed={}
    def detect(target):
        nonlocal active,peak
        key=target['id'];now=time.monotonic()
        with guard:
            active+=1;peak=max(peak,active)
            if key in running:overlaps.append(key)
            running.add(key);checks.setdefault(key,[]).append(now)
        try:time.sleep(.02);return {**target,'room_id':str(8000+int(key)),'status':4}
        finally:
            with guard:active-=1;running.remove(key)
    running=set()
    watcher=LiveStatusWatcher(lambda key,*args:changed.setdefault(key,time.monotonic()),lambda _:None)
    targets=[{'id':str(i),'anchor_id':str(9000+i),'web_rid':str(100000+i),'enabled':True,
        'nickname':'SYNTHETIC','url':f'https://live.douyin.com/{100000+i}'} for i in range(size)]
    watcher.sync(targets);start=time.monotonic();lags=[]
    with patch('live_monitor.live_status.GuestDouyinClient',side_effect=lambda:SimpleNamespace(detect_live_status=detect,resolution={'source':'room_enter_offline'},close=lambda:None)):
        watcher.start()
        try:
            while time.monotonic()-start<max(60,size*1.2):
                lags.append(watcher.statistics()['maximum_dispatch_lag_seconds'])
                if len(checks)==size and min(map(len,checks.values()))>=2:break
                time.sleep(.1)
            periods=[times[1]-times[0] for times in checks.values() if len(times)>1]
            return {'synthetic_only':True,'rooms':size,'latency_seconds':.02,'default_spacing_seconds':.3,'default_interval_seconds':15,
                'two_cycles_completed':len(periods)==size,'all_first_checked_seconds':max(changed.values())-start if len(changed)==size else None,
                'observed_refresh_seconds_median':statistics.median(periods) if periods else None,'refresh_seconds_max':max(periods,default=None),
                'maximum_dispatch_lag_seconds':max(lags),'peak_checks_inflight':peak,'same_room_overlap':overlaps,
                'scheduler_threads':len(watcher.threads),'connections_for_offline_rooms':0,'actual_platform_http_requests':0}
        finally:watcher.stop()


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--sizes',default='10,30,50,100');p.add_argument('--seconds',type=float,default=15);p.add_argument('--interval',type=float,default=2);p.add_argument('--status-only',action='store_true');p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    result={'platform_test':False,'note':'Synthetic local server included in resource figures; not a real platform stable capacity.',
        'results':[(status_run(int(n)) if args.status_only else run(int(n),args.seconds,args.interval)) for n in args.sizes.split(',')]}
    args.output.write_text(json.dumps(result,indent=2),'utf-8');print(json.dumps(result,indent=2))
