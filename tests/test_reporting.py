"""Calendar, durable aggregation, scheduling and patch contracts; all isolated."""
import json,tempfile,threading,time,unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from live_monitor.database import Database,SHANGHAI
from live_monitor.collector import RoomWorker
from live_monitor.paths import web_directory
from types import SimpleNamespace
from unittest.mock import Mock
from live_monitor.scheduling import PeriodicTask
from live_monitor.state_sync import state_patch
from live_monitor.updater import check_data_directory
from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,User

def stamp(text):return datetime.fromisoformat(text).replace(tzinfo=SHANGHAI).timestamp()

class ReportingTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.db=Database(self.tmp.name)
  self.id=self.db.add_streamer(dict(web_rid='100001',anchor_id='900',nickname='合成主播',url='https://live.douyin.com/100001'))
 def tearDown(self):self.db.close();self.tmp.cleanup()
 def gift(self,at,count,price=100,group=10,msg=1,recipient=900,scope='anchor'):
  gift=GiftStruct(id=7,name='合成礼物',combo=True,type=1)
  if price is not None:gift.diamond_count=price
  message=GiftMessage(common=Common(room_id=800,create_time=int(at),msg_id=msg),gift_id=7,
    gift=gift,user=User(id=42),to_user=User(id=recipient),group_id=group,total_count=count,repeat_count=count)
  with patch('time.time',return_value=at):return self.db.gift(self.id,'800',message,msg,0,'900',scope)
 def row(self,period,value):return self.db.reports(period,value)['rows'][0]

 def test_midnight_combo_week_cross_month_replay_and_restart(self):
  a=stamp('2026-11-30T23:59:50');b=stamp('2026-12-01T00:00:05')
  self.assertEqual(self.gift(a,2),2);self.assertEqual(self.gift(b,5,msg=2),3)
  self.assertEqual(self.gift(b,5,msg=2),0)
  self.assertEqual(self.row('month','2026-11')['known_diamonds'],200)
  self.assertEqual(self.row('month','2026-12')['known_diamonds'],300)
  week=self.db.reports('week','2026-12-02')
  self.assertEqual((week['from'],week['to']),('2026-11-30','2026-12-07'))
  self.assertEqual(week['rows'][0]['quantity'],5)
  self.db.close()
  with patch('time.time',return_value=b+20):self.db=Database(self.tmp.name)
  self.assertEqual(self.gift(b+30,5,msg=2),0)
  self.assertEqual(self.row('month','2026-12')['known_diamonds'],300)

 def test_prune_deletes_detail_and_progress_but_keeps_monthly_totals(self):
  at=stamp('2026-11-01T10:00:00');self.gift(at,4)
  self.db.prune(stamp('2026-11-20T12:00:00'))
  for table in ['gifts','rollup_events','rollup_parts']:self.assertEqual(self.db.connection.execute('SELECT count(*) FROM '+table).fetchone()[0],0)
  self.assertEqual(self.row('month','2026-11')['known_diamonds'],400)
  with patch('time.time',return_value=stamp('2026-11-20T12:00:00')):
   self.assertEqual(self.gift_old_without_clock_patch(at),0)
 def gift_old_without_clock_patch(self,at):
  gift=GiftMessage(common=Common(room_id=800,create_time=int(at),msg_id=99),gift_id=7,gift=GiftStruct(id=7,name='x'),total_count=4)
  return self.db.gift(self.id,'800',gift,99,0,'900')

 def test_transaction_failure_rolls_back_detail_and_summary(self):
  at=stamp('2026-11-24T10:00:00')
  original=self.db._daily_delta
  def fail(*a,**k):original(*a,**k);raise RuntimeError('synthetic failure')
  with patch.object(self.db,'_daily_delta',side_effect=fail):
   with self.assertRaises(RuntimeError):self.gift(at,3)
  self.assertEqual(self.db.connection.execute('SELECT count(*) FROM gifts').fetchone()[0],0)
  self.assertEqual(self.row('day','2026-11-24')['quantity'],0)
  self.assertEqual(self.gift(at,3),3)
  self.assertEqual(self.row('day','2026-11-24')['quantity'],3)

 def test_unknown_price_zero_price_scope_and_cache(self):
  at=stamp('2026-11-24T10:00:00')
  self.gift(at,2,None)
  # Independent gift events have independent platform message IDs.
  self.db.set_gift_scope(self.id,'room');self.gift(at,3,50,group=11,msg=2,recipient=901,scope='room')
  self.gift(at,4,0,group=12,msg=3)
  r=self.row('day','2026-11-24');self.assertEqual((r['quantity'],r['known_diamonds'],r['unpriced_quantity']),(9,150,2))
  self.db.set_gift_scope(self.id,'anchor')
  self.assertEqual(self.row('day','2026-11-24')['quantity'],6)
  with patch('time.time',return_value=at):
   self.assertEqual(self.db.today_totals(self.id)['unpriced_quantity'],2)
  traces=[];self.db.readers.trace_callback=traces.append
  self.db.gift_summary(self.id,'800');self.db.gift_summary(self.id,'800')
  self.assertEqual(sum('GROUP BY gift_id,gift_name' in sql for sql in traces),1)
  self.db.readers.trace_callback=None

 def test_backfill_idempotent_without_changing_original_records_or_salt(self):
  at=stamp('2026-11-24T10:00:00');self.gift(at,2)
  salt=self.db.salt
  with self.db.connection:
   for table in ['daily_gifts','rollup_parts','rollup_events']:self.db.connection.execute('DELETE FROM '+table)
   self.db.connection.execute('DELETE FROM report_meta')
  original=tuple(self.db.connection.execute('SELECT * FROM gifts').fetchone());self.db.close()
  with patch('time.time',return_value=at+10):self.db=Database(self.tmp.name)
  self.assertEqual(tuple(self.db.connection.execute('SELECT * FROM gifts').fetchone()),original)
  self.assertEqual(self.db.salt,salt)
  self.assertEqual(self.row('day','2026-11-24')['known_diamonds'],200)
  self.db.close()
  with patch('time.time',return_value=at+20):self.db=Database(self.tmp.name)
  self.assertEqual(self.row('day','2026-11-24')['known_diamonds'],200)

 def test_gap_split_restart_and_no_duplicate_advance(self):
  a=stamp('2026-11-30T23:59:50');b=stamp('2026-12-01T00:00:10')
  self.db.record_capture(self.id,'connection_error',at=a)
  self.db.record_capture(self.id,'connection_error',at=b)
  self.db.record_capture(self.id,None,at=b)
  self.assertEqual(self.row('month','2026-11')['interruption_seconds'],10)
  self.assertEqual(self.row('month','2026-12')['interruption_seconds'],10)
  self.assertEqual(self.row('week','2026-12-01')['interruption_count'],1)
  self.db.start_capture_runtime([self.id],now=b)
  self.db.capture_heartbeat([self.id],now=b+10)
  self.db.start_capture_runtime([self.id],now=b+30)
  with patch('time.time',return_value=b+30):
   self.assertEqual(self.db.interruptions(as_of=b+30)['items'][0]['kind'],'abnormal_exit')

 def test_paused_interval_advances_without_an_active_room_worker(self):
  from live_monitor.collector import Monitor
  at=stamp('2026-11-24T10:00:00');self.db.record_capture(self.id,'paused',at=at)
  monitor=Monitor.__new__(Monitor);monitor.db=self.db;monitor.lock=threading.RLock();monitor.workers={};monitor.stop_event=threading.Event()
  monitor._collection_control=Mock(reconcile=Mock())
  with patch('time.time',return_value=at+60):monitor.sample()
  self.assertEqual(self.row('day','2026-11-24')['interruption_seconds'],60)

 def test_active_room_does_not_invalidate_another_rooms_cached_gifts(self):
  other=self.db.add_streamer(dict(web_rid='100002',anchor_id='901',nickname='另一个合成主播',url='https://live.douyin.com/100002'))
  self.db.gift_summary(other,'801');traces=[];self.db.connection.set_trace_callback(traces.append)
  self.gift(stamp('2026-11-24T10:00:00'),3)
  self.db.gift_summary(other,'801')
  self.db.connection.set_trace_callback(None)
  self.assertFalse(any('GROUP BY gift_id,gift_name' in sql for sql in traces))

 def test_interruption_pagination_has_no_overlap_when_new_events_arrive(self):
  # Both pages must stay inside the real seven-day retention window.
  at=time.time()-5
  for i in range(60):
   start=at-600+i*10;self.db.record_capture(self.id,'connection_error',at=start);self.db.record_capture(self.id,None,at=start+1)
  with patch('time.time',return_value=at):first=self.db.interruptions()
  self.db.record_capture(self.id,'connection_error',at=at+1);self.db.record_capture(self.id,None,at=at+2)
  second=self.db.interruptions(page=2,as_of=first['as_of'])
  self.assertEqual((first['total'],len(first['items']),second['total'],len(second['items'])),(60,50,60,10))
  self.assertFalse({x['id'] for x in first['items']}&{x['id'] for x in second['items']})

 def test_clear_archive_and_upgrade_checker_preserve_new_aggregates(self):
  self.gift(stamp('2026-11-01T10:00:00'),2)
  self.db.prune(stamp('2026-11-20T10:00:00'))
  self.db.close();self.db=Database(self.tmp.name)
  self.assertEqual(check_data_directory(self.tmp.name)['status'],'ok')
  self.assertEqual(self.row('month','2026-11')['quantity'],2)
  with patch('time.time',return_value=stamp('2026-11-20T10:00:00')):
   with self.assertRaises(ValueError):self.db.clear_reports('2026-11-20')
   self.db.clear_reports('2026-11-02')
  self.assertEqual(self.row('month','2026-11')['quantity'],0)

class SchedulerAndPatchTests(unittest.TestCase):
 def test_slow_network_task_does_not_stop_local_task(self):
  stop=threading.Event();entered=threading.Event();release=threading.Event();sample=threading.Event()
  network=PeriodicTask('network',10,lambda:(entered.set(),release.wait(2)),stop)
  local=PeriodicTask('sample',.02,sample.set,stop)
  network.start();self.assertTrue(entered.wait(1));local.start()
  try:self.assertTrue(sample.wait(1))
  finally:stop.set();release.set();network.thread.join(2);local.thread.join(2)
  self.assertFalse(network.thread.is_alive());self.assertFalse(local.thread.is_alive())
 def test_field_patch_omits_unchanged_gifts_and_removes_stale_fields(self):
  old={'streamers':[{'id':'a','gifts':[{'name':'x'}],'status':'live','diagnostics':{'packets':2}}],'server_time':1}
  new={'streamers':[{'id':'a','gifts':[{'name':'x'}],'status':'paused'}],'server_time':2}
  p=state_patch(old,new,2)
  self.assertNotIn('gifts',p['streamers'][0]);self.assertIn('diagnostics',p['streamers'][0]['__unset'])
  self.assertEqual(state_patch(None,new,1)['type'],'state_full')


class StatusAndBuildTests(unittest.TestCase):
 def test_unknown_platform_status_is_not_offline(self):
  from monitor_fixture import fixture_monitor,ROOM
  from live_monitor.sources import RoomResolutionError
  with fixture_monitor(gift=False) as (m,key):
   source=Mock(resolution={});source.detect_live_status.side_effect=RoomResolutionError('room_status_unknown')
   with patch('live_monitor.live_status.GuestDouyinClient',return_value=source):m.live_status.check(m.live_status.take())
   self.assertEqual(m.public.row(key).view()['status'],'checking')
   m.live_status.local.client.detect_live_status.side_effect=None
   m.live_status.local.client.detect_live_status.return_value={**ROOM,'status':4}
   m.live_status.entries[key]['due']=0;m.live_status.check(m.live_status.take())
   self.assertEqual(m.public.row(key).view()['status'],'offline')
 def test_source_and_frozen_build_version_checks(self):
  from live_monitor import __version__
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);assets=root/'live_monitor';built=root/'frontend/dist/client';built.mkdir(parents=True)
   (built/'index.html').write_text('new');(built/'build-info.json').write_text(json.dumps({'version':__version__}))
   with patch('live_monitor.paths.HOME',root),patch('live_monitor.paths.ASSETS',assets),patch('sys.frozen',False,create=True):
    self.assertEqual(web_directory(assets),built)
    (built/'build-info.json').write_text(json.dumps({'version':'0.0.0'}));self.assertIsNone(web_directory(assets))
   frozen=assets/'web';frozen.mkdir(parents=True);(frozen/'build-info.json').write_text(json.dumps({'version':__version__}))
   with patch('sys.frozen',True,create=True):self.assertEqual(web_directory(assets),frozen)
