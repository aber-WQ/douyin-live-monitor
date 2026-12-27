"""Anonymous material fencing, cancelled publication and actual account status gates."""
from contextlib import contextmanager
import json
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock,patch

from live_monitor.auth import AuthManager,protect
from live_monitor.guest_access import GuestAccess,guest_cookies,seed_client
from live_monitor.sources import GuestDouyinClient,RoomResolutionError
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.database import Database
from live_monitor.collector import RoomWorker
from live_monitor.collection_control import CollectionControl
from test_live_status import target,live_room

COOKIE={'name':'ttwid','value':'synthetic-anonymous','domain':'.douyin.com','path':'/','expires':-1}


class GuestVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.g=GuestAccess(self.temp.name)
    def tearDown(self):self.g.stop();self.temp.cleanup()

    def test_account_cookie_rejects_entire_candidate_without_mutating_account(self):
        auth=AuthManager(self.temp.name,Mock())
        try:
            auth.save([{'name':'sessionid','value':'synthetic-account','domain':'.douyin.com'}],'fixture')
            before=auth.path.read_bytes()
            for name in ['sessionid','sessionid_ss','sid_guard','sid_tt','uid_tt']:
                with self.assertRaises(ValueError):guest_cookies([COOKIE,{**COOKIE,'name':name}])
            self.assertEqual(auth.path.read_bytes(),before);self.assertEqual(auth.status()['state'],'valid')
        finally:auth.stop()

    def test_saved_guest_seed_is_separate_encrypted_and_not_exported(self):
        self.g.directory.mkdir(parents=True)
        material={'cookies':[COOKIE],'user_agent':'fixture-guest','verified_at':time.time()}
        self.g.path.write_bytes(protect(json.dumps(material).encode()))
        other=GuestAccess(self.temp.name)
        try:
            client=other.client()
            try:
                other.synchronize(client)
                self.assertEqual(client.session.cookies.get('ttwid'),'synthetic-anonymous')
                self.assertEqual(client.user_agent,'fixture-guest')
                self.assertNotIn('synthetic-anonymous',json.dumps(other.status()))
                self.assertEqual(other.state,'saved')
                self.assertFalse((other.directory.parent/'auth/session.bin').exists())
            finally:client.close()
        finally:other.stop()

    def test_publish_updates_existing_guest_clients_once_without_cookie_rotation_per_request(self):
        c=self.g.client()
        try:
            self.g.synchronize(c);c.session.cookies.set('response_cookie','keep',domain='.douyin.com')
            self.g.synchronize(c);self.assertEqual(c.session.cookies.get('response_cookie'),'keep')
            self.g.seed=[COOKIE];self.g.generation+=1;self.g.synchronize(c)
            self.assertEqual(c.session.cookies.get('ttwid'),'synthetic-anonymous')
            self.assertIsNone(c.session.cookies.get('response_cookie'))
            self.assertFalse(c._guest_bootstrapped)
        finally:c.close()

    def test_expired_material_is_not_declared_verified(self):
        self.g.seed=[{**COOKIE,'expires':time.time()-1}];self.g.generation=1
        c=self.g.client()
        try:self.g.synchronize(c);self.assertEqual(self.g.state,'expired');self.assertFalse(c.session.cookies)
        finally:c.close()

    def test_invalid_material_and_positional_account_input_are_rejected(self):
        for c in [{**COOKIE,'name':3},{**COOKIE,'expires':float('nan')},{**COOKIE,'value':'bad\r\nheader'},{**COOKIE,'path':3}]:
            with self.assertRaises(ValueError):guest_cookies([c])
        with self.assertRaises(TypeError):GuestDouyinClient('sessionid=not-anonymous')

    def fake_browser(self,manager,cookies=None):
        @contextmanager
        def browser(profile,url,cancelled,on_started,on_finished):
            on_started(111);manager.confirmed.set()
            command=Mock(side_effect=lambda method,params=None:{'targetInfos':[]} if method=='Target.getTargets' else {'cookies':cookies or [COOKIE]})
            try:yield command,{'User-Agent':'fixture-guest'}
            finally:on_finished()
        return browser

    def run_verification(self,callback=None,trace=None,error=None):
        self.g.state='waiting';self.g.show.clear()
        candidate=GuestDouyinClient();candidate.resolution=trace or {'source':'room_enter','session_kind':'guest'}
        def room(*args,**kwargs):
            if callback:callback()
            if error:raise error
            return live_room()
        candidate.public_room=Mock(side_effect=room)
        with patch('live_monitor.guest_access.interactive_browser',self.fake_browser(self.g)),patch('live_monitor.guest_access.GuestDouyinClient',return_value=candidate):
            self.g._run(target())

    def test_only_lightweight_verified_identity_publishes_after_browser_closed(self):
        self.run_verification()
        self.assertEqual(self.g.state,'verified');self.assertIsNone(self.g.pid)
        self.assertTrue(self.g.path.exists());self.assertTrue(self.g.proof['identity_verified'])
        self.assertNotIn('trace',self.g.status()['proof'])
        stored=json.loads(protect(self.g.path.read_bytes(),decrypt=True))
        self.assertEqual(stored['cookies'][0]['name'],'ttwid')

    def test_cancel_during_probe_cannot_commit_even_a_late_success(self):
        self.run_verification(callback=self.g.cancel)
        self.assertEqual(self.g.state,'cancelled');self.assertFalse(self.g.path.exists());self.assertIsNone(self.g.pid)

    def test_browser_page_success_with_lightweight_challenge_is_not_success(self):
        self.run_verification(error=RoomResolutionError('guest_verification_required'))
        self.assertEqual(self.g.state,'restricted');self.assertFalse(self.g.path.exists());self.assertIsNone(self.g.pid)

    def test_reliable_offline_but_still_challenged_page_cannot_clear_verification(self):
        self.run_verification(trace={'requests':[{'parse':'verification_page','http_status':200}]})
        self.assertEqual(self.g.state,'restricted');self.assertFalse(self.g.path.exists())

    def test_account_material_in_browser_is_never_probed_or_published(self):
        self.g.state='waiting'
        with patch('live_monitor.guest_access.interactive_browser',self.fake_browser(self.g,[COOKIE,{**COOKIE,'name':'sessionid'}])),patch('live_monitor.guest_access.GuestDouyinClient') as client:
            self.g._run(target())
        client.assert_not_called();self.assertEqual(self.g.state,'failed');self.assertFalse(self.g.path.exists())

    def test_existing_public_budget_still_governs_manual_probe(self):
        self.g.retry_until=time.time()+60
        self.g.limited_endpoints={'fixed_room'}
        with patch('live_monitor.guest_access.threading.Thread') as thread:
            result=self.g.begin(target())
            thread.return_value.start.assert_called_once()
        self.assertEqual(result['state'],'waiting');self.assertGreaterEqual(result['retry_after'],59)
        self.g.thread=None


class AccountEvidenceTests(unittest.TestCase):
    def test_account_evidence_requires_current_target_identity_and_not_unknown(self):
        w=LiveStatusWatcher(Mock(),lambda _:None);w.sync([target()]);token=w.target_token('anchor')
        # Fixture IDs are whatever the target helper defines.
        key=target()['id'];token=w.target_token(key)
        for changed in [{'anchor_id':'other'},{'web_rid':'other'},{'status':None}]:
            self.assertFalse(w.accept_account_status(key,{**live_room(),**changed},token))
        self.assertTrue(w.accept_account_status(key,live_room(),token))
        self.assertEqual(w.snapshot(key)['status_check']['source'],'account_status')

    def test_pause_or_replacement_rejects_late_account_evidence(self):
        w=LiveStatusWatcher(Mock(),lambda _:None);w.sync([target()]);key=target()['id'];token=w.target_token(key)
        w.sync([target(enabled=False)])
        self.assertFalse(w.accept_account_status(key,live_room(),token))
        self.assertEqual(w.snapshot(key)['stream_status'],'unknown')

    def test_logged_in_unknown_guest_status_can_lease(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder:
            db=Database(folder)
            try:
                key=db.add_streamer(live_room());db.set_gift_enabled(key,True)
                room=db.streamers()[0];watcher=LiveStatusWatcher(Mock(),lambda _:None);watcher.sync([room])
                from live_monitor.capacity import CollectionCapacity
                m=SimpleNamespace(db=db,lock=threading.RLock(),settings_lock=threading.RLock(),stop_event=threading.Event(),
                    workers={},retiring=[],auth=SimpleNamespace(status=lambda:{'state':'valid','generation':1}),live_status=watcher,capacity=CollectionCapacity(1))
                worker=Mock();worker.thread=None;worker.state={'status':'connecting'};worker.retry_at=0;worker.streamer=room
                control=CollectionControl(m,lambda manager,s:worker);control.reconcile()
                worker.start.assert_called_once();self.assertEqual(m.capacity.count(),1)
            finally:db.close()

    def test_guest_unknown_account_probe_can_connect_without_unverified_room(self):
        with tempfile.TemporaryDirectory() as folder:
            db=Database(folder)
            try:
                key=db.add_streamer(live_room());db.set_gift_enabled(key,True);row=db.streamers()[0]
                from types import SimpleNamespace
                watcher=LiveStatusWatcher(Mock(),lambda _:None);watcher.sync([row])
                m=SimpleNamespace(db=db,auth=SimpleNamespace(status=lambda:{'state':'valid','generation':1},credentials=lambda:('synthetic-account','fixture')),
                    live_status=watcher,record_diagnostic=Mock(),public=SimpleNamespace(suspend=Mock(),resume=Mock()),
                    capacity=SimpleNamespace(release=Mock()),lock=threading.RLock())
                worker=RoomWorker(m,row)
                account=Mock();account.resolution={};account.detect_live_status.return_value=live_room();account.prepare_live_room.return_value=live_room()
                with patch('live_monitor.collector.DouyinClient',return_value=account),patch('live_monitor.collector.MessageSocket') as socket:
                    worker.run();socket.assert_called_once();account.detect_live_status.assert_called_once()
                self.assertEqual(watcher.snapshot(key)['stream_status'],'live')
                m.public.suspend.assert_called_once()
            finally:db.close()

    def test_account_offline_unknown_wrong_owner_or_changed_login_cannot_open_socket(self):
        from types import SimpleNamespace
        cases=[('offline',live_room(status=4),False),('unknown',{**live_room(),'status':None},False),
               ('wrong_owner',{**live_room(),'anchor_id':'901'},False),('changed_login',live_room(),True)]
        for name,answer,change in cases:
            with self.subTest(name=name),tempfile.TemporaryDirectory() as folder:
                db=Database(folder)
                try:
                    key=db.add_streamer(live_room());row=db.streamers()[0]
                    w=LiveStatusWatcher(Mock(),lambda _:None);w.sync([row]);generation=[1]
                    m=SimpleNamespace(db=db,auth=SimpleNamespace(status=lambda:{'state':'valid','generation':generation[0]},credentials=lambda:('synthetic','fixture')),
                        live_status=w,record_diagnostic=Mock(),public=SimpleNamespace(suspend=Mock(),resume=Mock()),
                        capacity=SimpleNamespace(release=Mock()),lock=threading.RLock())
                    account=Mock();account.resolution={}
                    def detect(_):
                        if change:generation[0]+=1
                        return answer
                    account.detect_live_status.side_effect=detect
                    with patch('live_monitor.collector.DouyinClient',return_value=account),patch('live_monitor.collector.MessageSocket') as socket:
                        worker=RoomWorker(m,row);worker.run();socket.assert_not_called()
                    self.assertEqual(w.snapshot(key)['stream_status'],'offline' if name=='offline' else 'unknown')
                finally:db.close()


if __name__=='__main__':unittest.main()
