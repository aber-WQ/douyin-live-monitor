"""Live discovery must remain independent, bounded, fresh and credential-free."""
import json,tempfile,threading,time,unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

import requests

from live_monitor.capacity import CollectionCapacity
from live_monitor.collector import RoomWorker,Monitor
from live_monitor.database import Database
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.sources import DouyinClient,RoomResolutionError
from test_room_resolution import response,html_room,enter,hydration


def target(key='a',enabled=True):
    return {'id':key,'web_rid':'100001','anchor_id':'900','nickname':'合成主播','url':'https://live.douyin.com/100001','enabled':enabled}


def live_room(room_id='801',status=2):
    return {**target(),'room_id':room_id,'status':status,'avatar':'','title':'fixture'}


class StatusSourceTests(unittest.TestCase):
    def setUp(self):
        self.client=DouyinClient('sessionid=synthetic-private','fixture')
        self.sign=patch('live_monitor.sources.signed_params',side_effect=lambda p,ua:p);self.sign.start()
    def tearDown(self):self.sign.stop();self.client.close()

    def test_live_uses_one_small_json_request_without_viewer_or_browser(self):
        self.client.session.get=Mock(return_value=response(enter()))
        room=self.client.detect_live_status(target())
        self.assertEqual(room['status'],2);self.assertIsNone(self.client.viewer_id)
        self.assertEqual(self.client.session.get.call_count,1)
        self.assertEqual(self.client.resolution['source'],'room_enter')

    def test_old_offline_api_is_checked_against_current_fixed_page(self):
        self.client.session.get=Mock(side_effect=[response(enter('800',4)),response(html_room('801',2))])
        room=self.client.detect_live_status(target())
        self.assertEqual((room['room_id'],room['status']),('801',2))
        self.assertEqual(self.client.session.get.call_args.args[0],target()['url'])
        self.assertEqual(self.client.session.get.call_count,2)

    def test_offline_sources_are_labeled_accurately_and_missing_api_is_not_zero(self):
        self.client.session.get=Mock(side_effect=[response(enter(status=4)),response(html_room(status=4))])
        self.assertEqual(self.client.detect_live_status(target())['status'],4)
        self.assertEqual(self.client.resolution['source'],'confirmed_offline')
        self.client.session.get=Mock(side_effect=[response(''),response(html_room(status=4))])
        self.assertEqual(self.client.detect_live_status(target())['status'],4)
        self.assertEqual(self.client.resolution['source'],'room_page_offline')

    def test_empty_api_can_use_live_alias_page_without_guessing_identity(self):
        self.client.session.get=Mock(side_effect=[response(''),response(html_room())])
        self.assertEqual(self.client.detect_live_status(target())['status'],2)
        self.assertEqual(self.client.resolution['source'],'room_page')
        self.assertIsNone(self.client.viewer_id)

    def test_limit_verification_and_identity_conflict_do_not_start_fallback_loop(self):
        for code in [401,403,429]:
            self.client.session.get=Mock(return_value=response('synthetic-private',code))
            with self.assertRaises(requests.HTTPError):self.client.detect_live_status(target())
            self.assertEqual(self.client.session.get.call_count,1)
        self.client.session.get=Mock(return_value=response(enter(anchor='901')))
        with self.assertRaises(RoomResolutionError) as e:self.client.detect_live_status(target())
        self.assertEqual(e.exception.code,'room_identity_mismatch');self.assertEqual(self.client.session.get.call_count,1)
        self.client.session.get=Mock(side_effect=[response(''),response('<title>验证码中间页</title>')])
        with self.assertRaises(RoomResolutionError) as e:self.client.detect_live_status(target())
        self.assertEqual(e.exception.code,'room_verification_required')

    def test_collection_uses_verified_new_scene_even_if_page_still_says_old_offline(self):
        self.client.session.get=Mock(return_value=response(html_room('800',4)))
        room=self.client.prepare_live_room(live_room('801'))
        self.assertEqual(room['room_id'],'801');self.assertEqual(room['status'],2)
        self.assertEqual(self.client.viewer_id,'123456789')
        self.assertEqual(self.client.session.get.call_count,1)

    def test_collection_rejects_wrong_anchor_and_requires_a_real_viewer(self):
        self.client.session.get=Mock(return_value=response(html_room(anchor='901')))
        with self.assertRaises(RoomResolutionError):self.client.prepare_live_room(live_room())
        self.client.session.get=Mock(side_effect=[response(html_room(viewer=False)),response('<html>no viewer</html>')])
        with self.assertRaises(RoomResolutionError) as e:self.client.prepare_live_room(live_room())
        self.assertEqual(e.exception.code,'viewer_identity_unavailable')

    def test_conflicting_positive_room_ids_are_rechecked_before_subscribing(self):
        self.client.session.get=Mock(return_value=response(html_room('802')))
        with self.assertRaises(RoomResolutionError) as e:self.client.prepare_live_room(live_room('801'))
        self.assertEqual(e.exception.code,'room_changed_during_preparation')


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.generation=1;self.auth_state='valid'
        self.auth=SimpleNamespace(status=lambda:{'state':self.auth_state,'generation':self.generation},credentials=lambda:('synthetic-private','fixture'))
        self.changed=Mock();self.evidence=Mock(return_value=None)
        self.w=LiveStatusWatcher(self.changed,self.evidence,spacing=0)
        self.w.sync([target()])
    def tearDown(self):self.w.stop()
    def run_result(self,room=None,error=None):
        source=Mock(resolution={'source':'room_enter'})
        source.detect_live_status=Mock(side_effect=error,return_value=room)
        self.w.local.client=source
        with patch('live_monitor.live_status.GuestDouyinClient',return_value=source):self.w.check(self.w.take())
        source.close.assert_not_called();return source

    def test_offline_then_live_refreshes_with_no_collection_lease(self):
        self.run_result(live_room(status=4))
        self.assertEqual(self.w.snapshot('a')['stream_status'],'offline')
        self.w.entries['a']['due']=time.monotonic()-1
        self.run_result(live_room('802'))
        self.assertEqual(self.w.live_room('a')['room_id'],'802')
        self.assertEqual(self.w.snapshot('a')['stream_status'],'live')
        self.assertLessEqual(self.w.entries['a']['due']-time.monotonic(),15)

    def test_idle_wait_tracks_dispatch_deadline_instead_of_polling_roundup(self):
        self.w.sync([target(),target('b')]);self.w.spacing=.3
        with self.w.condition:
            self.assertIsNotNone(self.w.take())
            delay=self.w.wait_seconds();self.assertGreater(delay,.25);self.assertLessEqual(delay,.301)
            self.w.entries['b']['due']=time.monotonic()+3
            self.assertGreater(self.w.wait_seconds(),2.9)
            self.w.entries['b']['target']['enabled']=False
            self.assertIsNone(self.w.wait_seconds())

    def test_error_reuses_only_unexpired_confirmation_and_keeps_failure_explicit(self):
        self.run_result(live_room(status=4));self.w.entries['a']['due']=0
        self.run_result(error=RoomResolutionError('offline_unconfirmed'))
        snap=self.w.snapshot('a')
        self.assertEqual(snap['stream_status'],'offline')
        self.assertTrue(snap['status_check']['using_last_confirmation'])
        self.assertIsNotNone(snap['status_check']['checked_at'])
        self.assertEqual(snap['status_check']['error_code'],'offline_unconfirmed')
        self.assertLessEqual(self.w.entries['a']['due']-time.monotonic(),15)
        self.assertIsNone(self.w.live_room('a'))
        self.w.entries['a']['stream_status_at']=time.time()-61
        self.assertEqual(self.w.snapshot('a')['stream_status'],'unknown')
        self.assertNotIn('synthetic-private',json.dumps(snap))

    def test_account_change_keeps_guest_result_but_changed_target_discards_it(self):
        job=self.w.take();self.generation+=1
        with patch('live_monitor.live_status.GuestDouyinClient') as source:
            source.return_value.detect_live_status.return_value=live_room()
            self.w.check(job)
        self.assertEqual(self.w.live_room('a')['room_id'],'801')
        self.w.entries['a']['due']=0;job=self.w.take()
        self.w.sync([target(enabled=False)])
        self.w.check(job)
        self.assertEqual(self.w.snapshot('a')['stream_status'],'unknown')
        self.assertFalse(self.w.inflight)

    def test_control_end_invalidates_older_pending_live_check(self):
        job=self.w.take();self.w.mark_ended('a')
        with patch('live_monitor.live_status.GuestDouyinClient') as source:
            source.return_value.detect_live_status.return_value=live_room()
            self.w.check(job)
        self.assertEqual(self.w.snapshot('a')['stream_status'],'offline')
        self.assertIsNone(self.w.live_room('a'))

    def test_new_connection_invalidates_older_pending_offline_response(self):
        job=self.w.take();self.w.confirm_live('a',live_room('802'))
        with patch('live_monitor.live_status.GuestDouyinClient') as source:
            source.return_value.detect_live_status.return_value=live_room('801',4)
            source.return_value.resolution={'source':'confirmed_offline'}
            self.w.check(job)
        self.assertEqual(self.w.live_room('a')['room_id'],'802')
        self.assertEqual(self.w.snapshot('a')['status_check']['source'],'connection')
        self.changed.assert_not_called()

    def test_connection_confirmation_rejects_mismatched_anchor(self):
        self.w.confirm_live('a',{**live_room(),'anchor_id':'901'})
        self.assertIsNone(self.w.live_room('a'))

    def test_healthy_message_connection_is_reused_without_http_or_reconnection(self):
        self.evidence.return_value=live_room()
        with patch('live_monitor.live_status.GuestDouyinClient') as source:self.w.check(self.w.take())
        source.assert_not_called()
        self.assertEqual(self.w.snapshot('a')['status_check']['source'],'messages')

    def test_rate_limit_cooldown_cannot_be_bypassed_by_manual_check(self):
        r=response('',429,{'Retry-After':'180'})
        self.run_result(error=requests.HTTPError(response=r))
        self.assertGreaterEqual(self.w.request('a')['retry_after'],178)
        self.assertGreater(self.w.entries['a']['due']-time.monotonic(),178)
        self.assertEqual(self.w.snapshot('a')['stream_status'],'unknown')

    def test_manual_check_is_collapsed_and_paused_target_is_not_resumed(self):
        self.w.sync([target(enabled=False)])
        self.assertIsNone(self.w.take())
        self.assertTrue(self.w.request('a')['queued']);self.assertTrue(self.w.request('a')['already_checking'])
        job=self.w.take();self.assertTrue(self.w.request('a')['already_checking'])
        with patch('live_monitor.live_status.GuestDouyinClient') as source:
            source.return_value.detect_live_status.return_value=live_room()
            source.return_value.resolution={'source':'room_enter'}
            self.w.check(job)
        self.assertFalse(self.w.entries['a']['target']['enabled'])
        self.assertIn('retry_after',self.w.request('a'))
        self.assertIsNone(self.w.take())

    def test_stale_confirmation_becomes_unknown(self):
        self.run_result(live_room())
        self.w.entries['a']['stream_status_at']=time.time()-61
        self.assertEqual(self.w.snapshot('a')['stream_status'],'unknown');self.assertIsNone(self.w.live_room('a'))

    def test_one_slow_check_does_not_block_other_room_and_concurrency_is_bounded(self):
        self.w.stop();self.w=LiveStatusWatcher(self.changed,self.evidence,interval=.05,spacing=.005)
        self.w.sync([target('slow'),target('fast'),target('third')])
        entered=threading.Event();release=threading.Event();finished=threading.Event();lock=threading.Lock()
        active=0;peak=0;per_room={};overlap=[]
        def detect(t):
            nonlocal active,peak
            with lock:
                active+=1;peak=max(active,peak);per_room[t['id']]=per_room.get(t['id'],0)+1
                if per_room[t['id']]>1:overlap.append(t['id'])
            try:
                if t['id']=='slow':entered.set();release.wait(3)
                else:finished.set()
                return live_room()
            finally:
                with lock:active-=1;per_room[t['id']]-=1
        with patch('live_monitor.live_status.GuestDouyinClient') as factory:
            factory.side_effect=lambda *a:SimpleNamespace(detect_live_status=detect,resolution={'source':'room_enter'},close=lambda:None)
            self.w.start()
            try:
                self.assertTrue(entered.wait(1));self.assertTrue(finished.wait(1))
                self.w.request('slow');self.assertFalse(overlap);self.assertLessEqual(peak,2)
            finally:release.set();self.w.stop()
        self.assertFalse(any(t.is_alive() for t in self.w.threads))


class CapacityIndependentDiscovery(unittest.TestCase):
    def test_confirmed_down_ends_gift_without_connection_error(self):
        from monitor_fixture import fixture_monitor,confirm,until
        with fixture_monitor() as (m,key):
            confirm(m,key);source=Mock(resolution={});source.prepare_live_room.return_value=live_room()
            def down():
                worker=m.workers[key];worker.opened();m.live_status.mark_ended(key)
                m.live_status_changed(key,m.live_status.snapshot(key),None)
            socket=Mock();socket.run.side_effect=down
            with patch('live_monitor.collector.DouyinClient',return_value=source),patch('live_monitor.collector.MessageSocket',return_value=socket):
                m.control.reconcile()
                self.assertTrue(until(lambda:m.capacity.count()==0))
            self.assertEqual(m.public.row(key).view()['status'],'offline')
            self.assertEqual(m.db.interruptions()['items'],[])

    def test_full_gift_capacity_keeps_guest_discovery_and_creates_no_wait_thread(self):
        from monitor_fixture import fixture_monitor
        with fixture_monitor() as (m,key):
            owner=object();m.capacity.try_acquire('occupied',owner)
            source=Mock(resolution={'source':'room_enter'});source.detect_live_status.return_value=live_room()
            with patch('live_monitor.live_status.GuestDouyinClient',return_value=source):m.live_status.check(m.live_status.take())
            self.assertEqual(m.public.row(key).view()['stream_status'],'live')
            self.assertEqual(m.control.gift_status(m.db.streamers()[0])[0],'waiting_capacity')
            self.assertFalse(m.workers);self.assertEqual(m.capacity.count(),1)
            m.live_status.mark_ended(key);m.control.reconcile()
            self.assertEqual(m.control.gift_status(m.db.streamers()[0])[0],'waiting_live')
            self.assertEqual(m.public.row(key).view()['status'],'offline')

    def test_new_scene_stores_valid_gift_with_actual_ledger(self):
        from monitor_fixture import fixture_monitor,confirm,until
        from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,Message,PushFrame,Response,User
        with fixture_monitor() as (m,key):
            room=live_room('802');confirm(m,key,room)
            source=Mock(resolution={});source.prepare_live_room.return_value=room
            def receive():
                worker=m.workers[key];worker.opened()
                gift=GiftMessage(common=Common(room_id=802,msg_id=1,create_time=int(time.time())+1),gift_id=10,
                    gift=GiftStruct(id=10,name='合成开播礼物',diamond_count=100),total_count=2,user=User(id=1),to_user=User(id=900))
                worker.consume(bytes(PushFrame(payload=bytes(Response(messages_list=[Message(method='WebcastGiftMessage',payload=bytes(gift),msg_id=1)])))),room,worker.state['monitor_since'])
                worker.stop_event.set()
            socket=Mock();socket.run.side_effect=receive
            with patch('live_monitor.collector.DouyinClient',return_value=source),patch('live_monitor.collector.MessageSocket',return_value=socket):
                m.control.reconcile();self.assertTrue(until(lambda:m.capacity.count()==0))
            self.assertEqual(m.db.today_totals(key)['quantity'],2)
            self.assertEqual(m.workers[key].diagnostics.snapshot()['stored_quantity'],2)


class CheckEndpointTests(unittest.TestCase):
    def test_manual_check_requires_token_and_reports_unknown_target_without_resuming(self):
        from fastapi.testclient import TestClient
        from live_monitor.app import create_app
        with tempfile.TemporaryDirectory() as directory:
            with patch('live_monitor.app.Monitor') as manager:
                manager.return_value.view.return_value={'streamers':[]}
                manager.return_value.check_live_status.side_effect=lambda key:({'queued':True} if key=='known' else (_ for _ in ()).throw(ValueError('主播不存在')))
                with TestClient(create_app(directory)) as client:
                    host={'Host':'127.0.0.1'}
                    token=client.get('/api/bootstrap',headers=host).json()['token']
                    self.assertEqual(client.post('/api/streamers/known/check-live',headers=host).status_code,403)
                    good={**host,'X-App-Token':token}
                    self.assertTrue(client.post('/api/streamers/known/check-live',headers=good).json()['queued'])
                    self.assertEqual(client.post('/api/streamers/gone/check-live',headers=good).status_code,404)
                    manager.return_value.set_enabled.assert_not_called()


if __name__=='__main__':unittest.main()
