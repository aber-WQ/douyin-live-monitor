"""Real local sockets exercise guest scheduling, handover and stale messages."""
import threading,time,unittest
from unittest.mock import Mock,patch
from contextlib import ExitStack
from scripts.verify_public_capacity import LocalFrames,fake_guest
from live_monitor.public_monitor import GuestConsumer
from live_monitor.vendor.douyin_proto import RoomUserSeqMessage,ControlMessage,Message
from monitor_fixture import fixture_monitor,confirm,until,ROOM


class SharedPublicSocketTests(unittest.TestCase):
    def test_held_identity_blocks_promoted_alias_until_old_gift_connection_exits(self):
        with fixture_monitor(gift=False) as (m,key),LocalFrames() as server,ExitStack() as stack:
            confirm(m,key);hub=m.public
            stack.enter_context(patch.object(hub,'prepare',side_effect=fake_guest))
            stack.enter_context(patch('live_monitor.message_api.MessageAPI.websocket_url',lambda api:f'ws://127.0.0.1:{server.port}/801'))
            stack.enter_context(patch('live_monitor.message_api.MessageAPI.websocket_cookie',return_value='ttwid=synthetic'))
            hub.start();self.assertTrue(until(lambda:server.connections==1))
            hub.suspend(key,threading.Event(),'900')
            alias={**m.db.streamers()[0],'id':'promoted-alias'}
            hub.sync([alias]);m.live_status.sync([alias]);confirm(m,'promoted-alias')
            time.sleep(.35);self.assertEqual(server.connections,1)
            hub.resume(key);self.assertTrue(until(lambda:server.connections==2))
            self.assertEqual(server.peaks['801'],1)

    def test_guest_to_gift_handover_waits_for_socket_close_and_reuses_row(self):
        with fixture_monitor(gift=False) as (m,key),LocalFrames() as server,ExitStack() as stack:
            confirm(m,key);hub=m.public;row=hub.row(key)
            stack.enter_context(patch.object(hub,'prepare',side_effect=fake_guest))
            stack.enter_context(patch('live_monitor.message_api.MessageAPI.websocket_url',lambda api:f'ws://127.0.0.1:{server.port}/{api.room["room_id"]}'))
            stack.enter_context(patch('live_monitor.message_api.MessageAPI.websocket_cookie',return_value='ttwid=synthetic-guest'))
            hub.start();self.assertTrue(until(lambda:bool(row.state.get('online_at'))))
            self.assertEqual(hub.statistics()['guest_connections'],1)
            m.auth.status=Mock(return_value={'state':'missing','generation':2})
            m.auth_changed()
            self.assertIs(hub.row(key),row);self.assertEqual(server.connections,1)
            # A real caller must not start its gift socket until this returns.
            hub.suspend(key,threading.Event())
            self.assertTrue(until(lambda:server.active.get('801')==0))
            self.assertEqual(hub.statistics()['guest_connections'],0)
            self.assertIsNone(hub.evidence(key))
            baseline=row.state['online_at'];row.online(888,'gift_ws','801')
            self.assertGreaterEqual(row.state['online_at'],baseline)
            time.sleep(.35);self.assertEqual(row.state['online'],888)
            hub.resume(key);self.assertTrue(until(lambda:server.connections==2 and row.state['online']!=888))
            self.assertEqual(server.peaks['801'],1)
            self.assertGreater(server.acks,0)
            self.assertEqual(m.db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],0)
            hub.stop();self.assertFalse(hub.thread.is_alive())

    def test_suspend_during_preparation_keeps_cancelled_guest_from_opening(self):
        with fixture_monitor(gift=False) as (m,key),LocalFrames() as server,ExitStack() as stack:
            confirm(m,key);hub=m.public;entered=threading.Event();release=threading.Event()
            def prepare(row,consumer,room):entered.set();release.wait(3);return fake_guest(row,consumer,room)
            stack.enter_context(patch.object(hub,'prepare',side_effect=prepare))
            stack.enter_context(patch('live_monitor.message_api.MessageAPI.websocket_url',lambda api:f'ws://127.0.0.1:{server.port}/801'))
            hub.start();self.assertTrue(entered.wait(2))
            finished=threading.Event()
            thread=threading.Thread(target=lambda:(hub.suspend(key,threading.Event()),finished.set()))
            thread.start()
            try:
                self.assertFalse(finished.wait(.1));release.set();self.assertTrue(finished.wait(2))
                self.assertEqual(server.connections,0);self.assertIn(key,hub.suspended)
            finally:release.set();thread.join(3)

    def test_verified_alias_preserves_row_but_old_scene_cannot_update_or_end_it(self):
        with fixture_monitor(gift=False) as (m,key):
            confirm(m,key);row=m.public.row(key);row.online(10,'guest_ws','801')
            old=GuestConsumer(row,'801')
            changed={**m.db.streamers()[0],'web_rid':'100002','url':'https://live.douyin.com/100002'}
            m.public.sync([changed]);self.assertIs(m.public.row(key),row)
            row.adopt_room({**ROOM,'room_id':'802'});row.online(55,'guest_ws','802')
            row.process(Message(method='WebcastRoomUserSeqMessage',payload=bytes(RoomUserSeqMessage(total=999))),ROOM,0)
            row.process(Message(method='WebcastControlMessage',payload=bytes(ControlMessage(status=3))),ROOM,0)
            self.assertEqual(row.state['online'],55);self.assertEqual(m.live_status.snapshot(key)['stream_status'],'live')
            self.assertIsNone(old.consume(b'',ROOM,0));self.assertTrue(old.stop_event.is_set())

    def test_rate_limit_respects_retry_after_without_guest_connection(self):
        import requests
        with fixture_monitor(gift=False) as (m,key):
            confirm(m,key);row=m.public.row(key)
            response=requests.Response();response.status_code=429;response.headers['Retry-After']='180'
            with patch.object(m.public,'prepare',side_effect=requests.HTTPError(response=response)):
                m.public.start();self.assertTrue(until(lambda:row.retry_at>time.monotonic()))
            self.assertGreaterEqual(row.retry_at-time.monotonic(),178)
            self.assertEqual(row.state['last_error_code'],'http_rate_limited')
            self.assertEqual(m.public.statistics()['guest_connections'],0)


class IndependentGiftIntentTests(unittest.TestCase):
    def test_logged_control_down_cannot_be_reversed_by_old_guest_evidence(self):
        from live_monitor.collector import RoomWorker
        with fixture_monitor() as (m,key):
            confirm(m,key);row=m.public.row(key);row.online(44,'gift_ws','801')
            worker=RoomWorker(m,m.db.streamers()[0]);worker.state.update(room_id='801',status='live',stream_status='live')
            m.workers[key]=worker
            worker.message_socket=object()
            worker.opened()
            worker.process(Message(method='WebcastControlMessage',payload=bytes(ControlMessage(status=3))),ROOM,0)
            self.assertEqual(row.view()['status'],'offline');self.assertIsNone(row.view()['online'])
            self.assertIsNone(m.live_evidence(key))

    def test_public_batch_samples_commit_once_and_do_not_bridge_unknown_intervals(self):
        with fixture_monitor(gift=False) as (m,key):
            second=m.db.add_streamer({**ROOM,'anchor_id':'901','web_rid':'100002'})
            statements=[];m.db.connection.set_trace_callback(statements.append)
            first={'id':key,'room_id':'801','status':'live','online':10,'online_at':1000}
            other={'id':second,'room_id':'802','status':'live','online':20,'online_at':1000}
            with patch('live_monitor.database.time.time',return_value=1000):m.db.snapshot_many([first,other])
            self.assertEqual(sum(q=='COMMIT' for q in statements),1)
            with patch('live_monitor.database.time.time',return_value=1010):m.db.snapshot_many([first,{**other,'online':None}])
            with patch('live_monitor.database.time.time',return_value=1020):m.db.snapshot_many([{**first,'online':30},other])
            values={r['streamer_id']:(r['peak'],r['seconds'],r['weighted_total']) for r in m.db.connection.execute('SELECT * FROM daily_online')}
            self.assertEqual(values[key],(30,20,200));self.assertEqual(values[second],(20,0,0))
            before=dict(m.db._online_last);count=m.db.connection.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0]
            with self.assertRaises(KeyError):m.db.snapshot_many([first,{'bad':'row'}])
            self.assertEqual(m.db._online_last,before)
            self.assertEqual(m.db.connection.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0],count)

    def test_disable_updates_runtime_members_before_next_sampling_tick(self):
        import json
        with fixture_monitor() as (m,key):
            confirm(m,key);m.control.capture(key,'connection_error','fixture')
            m.set_gift_enabled(key,False)
            members=m.db.connection.execute('SELECT members FROM report_runtime').fetchone()[0]
            self.assertNotIn(key,json.loads(members))
            self.assertIsNotNone(m.db.interruptions()['items'][0]['end_at'])
            self.assertTrue(m.db.streamers()[0]['enabled']);self.assertEqual(m.public.row(key).view()['status'],'live')

    def test_resuming_intent_advances_cutoff_once_and_preserves_existing_history(self):
        from live_monitor.collector import RoomWorker
        from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,User
        with fixture_monitor(gift=False) as (m,key):
            stamp=time.time()-5
            gift=GiftMessage(common=Common(room_id=801,create_time=int(stamp),msg_id=1),gift_id=1,
                gift=GiftStruct(id=1,name='synthetic',diamond_count=3),repeat_count=5,group_id=1,user=User(id=7),to_user=User(id=900))
            self.assertEqual(m.db.gift(key,'801',gift,1,0,'900'),5)
            m.db.set_gift_enabled(key,True);saved=m.db.streamers()[0];cutoff=saved['gift_started_at']
            m.db.set_gift_enabled(key,True);self.assertEqual(m.db.streamers()[0]['gift_started_at'],cutoff)
            worker=RoomWorker(m,saved);gift.repeat_count=99
            worker.process(Message(method='WebcastGiftMessage',payload=bytes(gift)),ROOM,cutoff)
            self.assertEqual(m.db.today_totals(key)['quantity'],5)
            # Same combo, new packet timestamp after resume: the missing period
            # cannot be inferred from the larger platform cumulative counter.
            gift.common.create_time=int(cutoff)+1;gift.common.msg_id=9
            worker.process(Message(method='WebcastGiftMessage',payload=bytes(gift)),ROOM,cutoff)
            self.assertEqual(m.db.today_totals(key)['quantity'],5)
            gift.repeat_count=100;gift.common.msg_id=10
            worker.process(Message(method='WebcastGiftMessage',payload=bytes(gift)),ROOM,cutoff)
            self.assertEqual(m.db.today_totals(key)['quantity'],6)
            gift.common.create_time=int(cutoff)+1;gift.common.msg_id=2;gift.group_id=2;gift.repeat_count=1
            worker.process(Message(method='WebcastGiftMessage',payload=bytes(gift)),ROOM,cutoff)
            self.assertEqual(m.db.today_totals(key)['quantity'],7)
            self.assertEqual(worker.diagnostics.snapshot()['stored_quantity'],2)
            m.db.set_enabled(key,False);m.db.set_enabled(key,True)
            self.assertGreaterEqual(m.db.streamers()[0]['gift_started_at'],cutoff)
