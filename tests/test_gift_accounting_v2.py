"""Regressions from the actual 8888/30000-diamond overcount audit."""
import tempfile,time,threading,unittest
from unittest.mock import patch,Mock
from types import SimpleNamespace
from live_monitor.database import Database
from live_monitor.collector import Monitor
from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,User
from live_monitor.updater import check_data_directory

class GiftAccountingTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.db=Database(self.tmp.name)
  self.id=self.db.add_streamer(dict(web_rid='100001',anchor_id='900',nickname='隔离审计',url='https://live.douyin.com/100001'))
 def tearDown(self):self.db.close();self.tmp.cleanup()
 def gift(self,n,msg=1,group=77,combo=False,total=None,created=None,price=8888):
  g=GiftStruct(id=5459,name='隔离礼物',combo=combo,type=1 if combo else 2)
  if price is not None:g.diamond_count=price
  return GiftMessage(common=Common(room_id=800,msg_id=msg,create_time=int(created or time.time()+1)),gift_id=5459,gift=g,
    user=User(id=42),to_user=User(id=900),group_id=group,repeat_count=n,combo_count=n,total_count=n if total is None else total)
 def record(self,m):return self.db.gift(self.id,'800',m,m.common.msg_id,0,'900')
 def test_non_combo_progress_and_end_take_max_in_same_group(self):
  for msg,n in enumerate([1,2,3,3],1):self.record(self.gift(n,msg))
  self.assertEqual(self.db.gift_totals(self.id,'800')['quantity'],3)
  self.assertEqual(self.db.today_totals(self.id)['known_diamonds'],26664)
 def test_three_hundred_positions_do_not_become_45150(self):
  for n in range(1,301):self.record(self.gift(n,n,price=99))
  self.assertEqual(self.db.gift_totals(self.id,'800')['quantity'],300)
 def test_repeat_counter_has_priority_over_other_counter_semantics(self):
  self.record(self.gift(1,total=999))
  self.assertEqual(self.db.gift_totals(self.id,'800')['quantity'],1)
  r=self.db.connection.execute('SELECT * FROM gifts').fetchone()
  self.assertEqual((r['raw_total_count'],r['count_source'],r['accounting_version']),(999,'repeat_count',2))
 def test_separate_groups_and_replays_after_restart(self):
  for group in [77,78]:self.record(self.gift(3,group,group))
  self.db.close();self.db=Database(self.tmp.name)
  self.assertEqual(self.record(self.gift(3,77,77)),0)
  self.assertEqual(self.db.gift_totals(self.id,'800')['quantity'],6)
 def test_unknown_price_is_not_repriced_and_donor_is_unique(self):
  self.record(self.gift(2,1,77,price=None));self.record(self.gift(3,2,78,price=0))
  r=self.db.gift_totals(self.id,'800');self.assertEqual((r['senders'],r['known_diamonds'],r['unpriced_quantity']),(1,0,2))
 def test_cross_day_group_allocates_only_increments(self):
  from datetime import datetime
  from live_monitor.database import SHANGHAI
  a=datetime(2026,11,25,23,59,50,tzinfo=SHANGHAI).timestamp();b=a+20
  with patch('time.time',return_value=a):self.record(self.gift(2,1,created=a))
  with patch('time.time',return_value=b):self.record(self.gift(5,2,created=b))
  self.assertEqual(self.db.reports('day','2026-11-25')['rows'][0]['quantity'],2)
  self.assertEqual(self.db.reports('day','2026-11-26')['rows'][0]['quantity'],3)
 def legacy(self):
  self.record(self.gift(3))
  with self.db.connection:
   self.db.connection.execute("UPDATE gifts SET accounting_version=1,event_key='800:message:1'")
   self.db.connection.execute("DELETE FROM settings WHERE key IN ('gift_accounting_v2_started_at','gift_accounting_legacy_through_day')")
  self.db.close();self.db=Database(self.tmp.name)
 def test_legacy_migration_preserves_raw_values_and_marks_history(self):
  self.legacy();self.assertTrue(self.db.reports()['rows'][0]['counts_need_review'])
  self.assertEqual(self.db.gift_totals(self.id,'800')['quantity'],3)
  self.assertEqual(check_data_directory(self.tmp.name)['status'],'ok')
 def test_old_message_key_is_not_replayed_under_new_group_key(self):
  self.legacy();self.assertEqual(self.record(self.gift(3)),0)
  self.assertEqual(self.db.gift_totals(self.id,'800')['quantity'],3)
 def test_unknown_initial_upgrade_group_uses_baseline_then_only_new_delta(self):
  self.legacy();self.assertEqual(self.record(self.gift(10,2,88)),0)
  self.assertEqual(self.record(self.gift(13,3,88)),3)
  self.assertEqual(self.db.gift_totals(self.id,'800')['quantity'],6)
 def test_new_anchor_does_not_inherit_another_anchors_review_flag(self):
  self.legacy()
  other=self.db.add_streamer(dict(web_rid='100002',anchor_id='901',nickname='新计数',url='https://live.douyin.com/100002'))
  message=self.gift(1,group=99);message.to_user.id=901;message.common.room_id=801
  self.db.gift(other,'801',message,2,0,'901','room')
  self.assertEqual(self.db.today_totals(other)['quantity'],1)
  self.assertFalse(self.db.today_totals(other)['counts_need_review'])

class RecoveryTests(unittest.TestCase):
 def test_manual_recovery_clears_checkpoint_without_new_worker_or_database(self):
  m=Monitor.__new__(Monitor);m.settings_lock=threading.RLock();m.lock=threading.RLock();m.cache_at=1
  from live_monitor.diagnostics import RoomDiagnostics
  w=SimpleNamespace(transport='message_ws',state={'status':'live'},renew_session=Mock(),record_diagnostic=Mock(),diagnostics=RoomDiagnostics())
  m.workers={'x':w};m.reconnect_gifts('x');w.renew_session.assert_called_once()
  with self.assertRaises(ValueError):m.reconnect_gifts('x')
 def test_auto_recovery_is_bounded_and_ignores_room_with_no_initial_gifts(self):
  from live_monitor.gift_recovery import recovery_due
  d={'last_gift_message_at':1,'last_packet_at':999}
  self.assertTrue(recovery_due(d,[],1000))
  self.assertFalse(recovery_due(d,[800],1000))
  self.assertFalse(recovery_due(d,[200,300],1000))
  self.assertFalse(recovery_due({'last_packet_at':999},[],1000))
 def test_sample_requests_only_two_automatic_recoveries(self):
  m=Monitor.__new__(Monitor);m.settings_lock=threading.RLock();m.lock=threading.RLock();m.stop_event=threading.Event()
  m._collection_control=Mock();m.db=Mock();m.db.streamers.return_value=[];m.state_changed=Mock()
  w=SimpleNamespace(transport='message_ws',state={'status':'live'},streamer={'id':'x'},renew_session=Mock(),record_diagnostic=Mock(),
     stop_event=threading.Event(),sampling_view=Mock(return_value={'id':'x'}),diagnostics=Mock())
  w.gift_recovery_attempts=m.recovery_budget_for(w.streamer)['attempts']
  m.workers={'x':w}
  for now in [1000,1300,1600,1700]:
   w.diagnostics.snapshot.return_value={'last_gift_message_at':1,'last_packet_at':now}
   with patch('time.time',return_value=now):m.sample()
  self.assertEqual(w.renew_session.call_count,2)
 def test_real_worker_recovery_drops_old_checkpoint(self):
  from live_monitor.collector import RoomWorker
  w=RoomWorker.__new__(RoomWorker);w.message_checkpoint={'cursor':'old'};w.message_checkpoint_key=('old',1)
  w.reconnect=threading.Event();w.ws=Mock();w.browser_page=None
  w.renew_session();self.assertEqual(w.message_checkpoint,{});self.assertIsNone(w.message_checkpoint_key);self.assertTrue(w.reconnect.is_set());w.ws.close.assert_called_once()
