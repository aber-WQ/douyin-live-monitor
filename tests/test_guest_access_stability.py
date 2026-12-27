"""v28.1 incident: verified API evidence, challenged pages and public limits."""
import tempfile
import threading
import time
import unittest
import requests
from unittest.mock import Mock, patch

from live_monitor.sources import GuestDouyinClient, RoomResolutionError, room_from_enter
from live_monitor.live_status import LiveStatusWatcher
from test_live_status import target
from test_room_resolution import enter, html_room, response

CHALLENGE='<title>验证码中间页</title>'
CHALLENGE+=' '*(6297-len(CHALLENGE.encode('utf-8')))


class GuestIncidentTests(unittest.TestCase):
    def setUp(self):
        self.client=GuestDouyinClient();self.client._guest_bootstrapped=True
        self.sign=patch('live_monitor.sources.signed_params',side_effect=lambda p,ua:p);self.sign.start()

    def tearDown(self):
        self.client.close();self.sign.stop()

    def test_independently_verified_offline_api_survives_guest_page_challenge(self):
        self.client.session.get=Mock(side_effect=[response(enter(status=4)),response(CHALLENGE)])
        result=self.client.detect_live_status(target())
        self.assertEqual(result['status'],4)
        self.assertEqual(self.client.resolution['source'],'room_enter_offline')
        self.assertEqual(self.client.resolution['secondary_reason'],'guest_verification_required')
        self.assertTrue(self.client.resolution['primary_identity_verified'])
        self.assertEqual(self.client.session.get.call_count,2)

    def test_empty_api_and_challenge_stay_unknown_with_guest_specific_error(self):
        self.client.session.get=Mock(side_effect=[response(''),response(CHALLENGE)])
        with self.assertRaises(RoomResolutionError) as raised:self.client.detect_live_status(target())
        self.assertEqual(raised.exception.code,'guest_verification_required')
        self.assertNotIn('登录',str(raised.exception))
        self.assertEqual(self.client.resolution['primary_reason'],'room_response_empty')

    def test_add_failure_preserves_empty_api_stage_and_does_not_retry_api(self):
        self.client.session.get=Mock(side_effect=[response(''),response(CHALLENGE)])
        with self.assertRaises(RoomResolutionError) as raised:self.client.public_room(target()['url'])
        self.assertEqual(raised.exception.code,'guest_verification_required')
        self.assertEqual(self.client.resolution['primary_reason'],'room_response_empty')
        self.assertEqual([s['endpoint'] for s in self.client.resolution['requests']],['room_enter','fixed_room'])

    def test_conflicting_api_ownership_is_not_an_independent_offline_fact(self):
        body=enter(status=4);body['data']['data'][0]['owner_user_id_str']='901'
        with self.assertRaises(RoomResolutionError):room_from_enter(body,'100001')

    def test_api_user_profile_without_room_owner_binding_is_not_offline_evidence(self):
        body=enter(status=4);body['data']['data'][0]['owner']={}
        self.client.session.get=Mock(side_effect=[response(body),response(CHALLENGE)])
        with self.assertRaises(RoomResolutionError) as raised:self.client.detect_live_status(target())
        self.assertEqual(raised.exception.code,'guest_verification_required')
        self.assertFalse(self.client.resolution.get('primary_identity_verified',False))

    def test_live_api_is_independent_and_current_live_page_overrides_old_offline(self):
        self.client.session.get=Mock(return_value=response(enter()))
        self.assertEqual(self.client.detect_live_status(target())['status'],2)
        self.assertEqual(self.client.session.get.call_count,1)
        self.client.session.get=Mock(side_effect=[response(enter(status=4)),response(html_room('802',2))])
        self.assertEqual(self.client.detect_live_status(target())['room_id'],'802')

    def test_candidate_wrong_owner_unknown_status_and_wrong_page_remain_unknown(self):
        for body in [enter(status=None),enter(status='4'),enter(anchor='901',status=4)]:
            self.client.session.get=Mock(side_effect=[response(body),response(CHALLENGE)])
            with self.assertRaises(RoomResolutionError):self.client.detect_live_status(target())
            self.assertFalse(self.client.resolution.get('primary_identity_verified',False))
        self.client.session.get=Mock(side_effect=[response(enter(status=4)),response(html_room(anchor='901',status=4))])
        with self.assertRaises(RoomResolutionError) as raised:self.client.detect_live_status(target())
        self.assertEqual(raised.exception.code,'room_identity_mismatch')

    def test_challenged_api_and_explicit_nonzero_api_stop_before_extra_page_requests(self):
        for body in [CHALLENGE,{'status_code':20003}]:
            self.client.session.get=Mock(return_value=response(body))
            with self.assertRaises(RoomResolutionError):self.client.public_room(target()['url'])
            self.assertEqual(self.client.session.get.call_count,1)

    def test_double_empty_add_and_neutral_page_failure_are_not_offline(self):
        self.client.session.get=Mock(side_effect=[response(''),response('')])
        with self.assertRaises(RoomResolutionError) as raised:self.client.public_room(target()['url'])
        self.assertEqual(raised.exception.code,'room_response_empty')
        self.assertEqual(self.client.session.get.call_count,2)
        self.client.session.get=Mock(side_effect=[response(enter(status=4)),response('',403)])
        self.assertEqual(self.client.detect_live_status(target())['status'],4)
        self.assertEqual(self.client.resolution['secondary_reason'],'http_403')

    def test_http_limit_with_captcha_body_preserves_retry_after_and_redirect_is_not_login(self):
        watcher=LiveStatusWatcher(Mock(),lambda _:None,spacing=0)
        watcher.bind_public_client(self.client,target())
        try:
            self.client.session.get=Mock(return_value=response(CHALLENGE,429,{'Retry-After':'180'}))
            with self.assertRaises(requests.HTTPError):self.client.detect_live_status(target())
            self.assertEqual(self.client.session.get.call_count,1)
            self.assertGreaterEqual(watcher.public_limits['room_enter']['witnesses']['anchor:900']['until']-time.monotonic(),179)
            self.client.access_before=self.client.access_result=None
            self.client.session.get=Mock(return_value=response('',302,{'Location':'/unverified'}))
            with self.assertRaises(RoomResolutionError) as raised:self.client.public_room(target()['url'])
            self.assertEqual(raised.exception.code,'room_interface_error')
            self.assertEqual(self.client.session.get.call_count,1)
        finally:watcher.stop()


class SharedAccessTests(unittest.TestCase):
    def setUp(self):
        self.clock=1000.
        self.patch=patch('live_monitor.live_status.time.monotonic',lambda:self.clock);self.patch.start()
        self.events=[];self.w=LiveStatusWatcher(Mock(),lambda _:None,spacing=0,event_sink=lambda **e:self.events.append(e))
    def tearDown(self):self.w.stop();self.patch.stop()
    def restrict(self,actor,verified=True,endpoint='fixed_room',reason='guest_verification_required',retry=0):
        self.w._public_result(endpoint,actor,verified,reason,retry)
    def test_two_distinct_verified_anchors_share_bounded_endpoint_backoff_and_one_probe(self):
        self.restrict('a');self.restrict('b')
        from live_monitor.sources import GuestAccessDeferred
        for key in ['a','b','c']:
            with self.assertRaises(GuestAccessDeferred):self.w._public_before('fixed_room',key)
        self.w._public_before('room_enter','a')
        self.clock+=61;self.w._public_before('fixed_room','a')
        with self.assertRaises(GuestAccessDeferred):self.w._public_before('fixed_room','c')
        self.restrict('a')
        self.assertEqual(self.w.statistics()['public_access']['fixed_room']['retry_seconds'],120)
        self.clock+=121;self.w._public_before('fixed_room','c')
        self.w._public_result('fixed_room','c',True,'finished',0)
        self.w._public_result('fixed_room','c',True,'ok',0)
        self.w._public_before('fixed_room','c')
        self.assertFalse(self.w.statistics()['public_access']['fixed_room']['shared'])
        self.assertEqual(self.events[-1]['reason_code'],'public_access_recovered')
    def test_same_anchor_or_unresolved_additions_do_not_invent_shared_failure(self):
        self.restrict('a');self.restrict('a');self.restrict('unresolved',verified=False)
        self.assertFalse(self.w.statistics()['public_access']['fixed_room']['shared'])
        self.w._public_before('fixed_room','different')
    def test_retry_after_and_probe_transport_failure_cannot_bypass_known_limit(self):
        from live_monitor.sources import GuestAccessDeferred
        self.restrict('a',reason='http_429',retry=180);self.restrict('b',reason='http_429',retry=180)
        self.clock+=121
        with self.assertRaises(GuestAccessDeferred):self.w._public_before('fixed_room','c')
        self.clock+=60;self.w._public_before('fixed_room','c')
        self.w._public_result('fixed_room','c',True,'finished',0)
        with self.assertRaises(GuestAccessDeferred):self.w._public_before('fixed_room','d')
        self.assertLessEqual(len(self.w.public_limits),5)
    def test_shared_page_failure_preserves_usable_api_but_empty_api_stays_unknown(self):
        self.restrict('anchor:900');self.restrict('anchor:901')
        c=GuestDouyinClient();c._guest_bootstrapped=True;self.w.bind_public_client(c,target())
        try:
            with patch('live_monitor.sources.signed_params',side_effect=lambda p,ua:p):
                c.session.get=Mock(return_value=response(enter(status=4)))
                self.assertEqual(c.detect_live_status(target())['status'],4)
                self.assertEqual(c.session.get.call_count,1)
                self.assertEqual(c.resolution['deferred_endpoint'],'fixed_room')
                c.session.get=Mock(return_value=response(''))
                with self.assertRaises(RoomResolutionError) as raised:c.detect_live_status(target())
                self.assertEqual(raised.exception.code,'guest_access_limited')
                self.assertEqual(c.session.get.call_count,1)
        finally:c.close()

    def test_incident_distribution_retains_19_verified_facts_and_14_unknowns_with_fewer_pages(self):
        calls={'api':0,'page':0};confirmed=unknown=0
        c=GuestDouyinClient();c._guest_bootstrapped=True
        try:
            with patch('live_monitor.sources.signed_params',side_effect=lambda p,ua:p):
                for i in range(33):
                    row={**target(str(i%4)),'anchor_id':str(900+i%4)}
                    def read(url,**kwargs):
                        if '/webcast/room/web/enter/' in url:
                            calls['api']+=1;return response(enter(anchor=row['anchor_id'],status=4) if i<19 else '')
                        calls['page']+=1;return response(CHALLENGE)
                    c.session.get=Mock(side_effect=read);self.w.bind_public_client(c,row)
                    try:
                        self.assertEqual(c.detect_live_status(row)['status'],4);confirmed+=1
                    except RoomResolutionError:unknown+=1
                    self.clock+=1
            self.assertEqual((confirmed,unknown),(19,14));self.assertEqual(calls,{'api':33,'page':2})
        finally:c.close()

    def test_half_open_probe_is_atomic_across_twenty_requests(self):
        from concurrent.futures import ThreadPoolExecutor
        from live_monitor.sources import GuestAccessDeferred
        self.restrict('a');self.restrict('b');self.clock+=61
        def attempt(i):
            try:self.w._public_before('fixed_room',str(i));return True
            except GuestAccessDeferred:return False
        with ThreadPoolExecutor(max_workers=20) as pool:self.assertEqual(sum(pool.map(attempt,range(20))),1)


class AddDiagnosticsTests(unittest.TestCase):
    def test_diagnostic_sink_failure_does_not_turn_success_into_an_add_failure(self):
        from live_monitor.collector import Monitor
        monitor=Monitor.__new__(Monitor);monitor.diagnostic_history=Mock()
        monitor.diagnostic_history.record.side_effect=OSError('synthetic full log sink')
        monitor.record_diagnostic(phase='anchor_add',outcome='success',session_kind='guest')

    def test_add_diagnostics_are_safe_and_independent_of_account_state(self):
        from live_monitor.collector import Monitor
        from live_monitor.database import Database
        from live_monitor.diagnostic_history import safe_event
        with tempfile.TemporaryDirectory() as directory:
            db=Database(directory);watcher=LiveStatusWatcher(Mock(),lambda _:None,spacing=0)
            m=Monitor.__new__(Monitor);m.db=db;m.live_status=watcher;m.stop_event=threading.Event()
            m.settings_lock=threading.RLock();m.lock=threading.RLock();m.workers={};m.cache_at=0
            m.public=Mock();m._collection_control=Mock();m.sync_live_status=Mock();m.record_diagnostic=Mock();m.auth=Mock()
            try:
                with patch('live_monitor.sources.signed_params',side_effect=lambda p,ua:p):
                    for auth in ['missing','valid','logging_in','expired']:
                        m.auth.state=auth;c=GuestDouyinClient();c._guest_bootstrapped=True
                        c.session.get=Mock(return_value=response(enter()))
                        with patch('live_monitor.collector.GuestDouyinClient',return_value=c):key=m.add(target()['url'])
                        event=safe_event(m.record_diagnostic.call_args.kwargs)
                        self.assertEqual(event['phase'],'anchor_add');self.assertEqual(event['session_kind'],'guest')
                        self.assertEqual(event['outcome'],'success');self.assertFalse(db.streamers()[0]['gift_enabled'])
                        m.auth.credentials.assert_not_called()
                    before=db.streamers();c=GuestDouyinClient();c._guest_bootstrapped=True
                    c.session.get=Mock(side_effect=[response(''),response(CHALLENGE)])
                    with patch('live_monitor.collector.GuestDouyinClient',return_value=c):
                        with self.assertRaises(RoomResolutionError):m.add(target()['url'])
                    event=safe_event(m.record_diagnostic.call_args.kwargs)
                    self.assertEqual(event['outcome'],'failed');self.assertEqual(event['trace']['primary_reason'],'room_response_empty')
                    self.assertNotIn('https:',str(event));self.assertNotIn('sessionid',str(event).lower())
                    self.assertEqual(db.streamers(),before)
            finally:watcher.stop();db.close()

    def test_patch_version_and_backup_metadata_are_compatible(self):
        from live_monitor.updater import version_tuple,UpdateError
        from live_monitor.backups import backup_manifest,PRODUCT
        self.assertGreater(version_tuple('0.2.28.1'),version_tuple('0.2.28'))
        self.assertLess(version_tuple('0.2.28.1'),version_tuple('0.2.29'))
        self.assertEqual(version_tuple('0.2.28.0'),version_tuple('0.2.28'))
        with self.assertRaises(UpdateError):version_tuple('0.2.28.1.1')
        b={'product':PRODUCT,'format':1,'version':'0.2.28.1','created_at':time.time(),
           'database_bytes':1,'database_sha256':'a'*64,'contains_login':False}
        self.assertEqual(backup_manifest(b)['version'],'0.2.28.1')

    def test_diagnostic_endpoint_accepts_patch_client_version_and_rejects_invalid_version(self):
        from fastapi.testclient import TestClient
        from live_monitor.app import create_app
        with tempfile.TemporaryDirectory() as directory,patch('live_monitor.collector.Monitor.poll',lambda m:m.stop_event.wait()):
            app=create_app(directory,port=19155)
            with TestClient(app,base_url='http://127.0.0.1:19155') as client:
                from live_monitor import __version__
                r=client.get('/api/diagnostics',params={'client_version':__version__})
                self.assertEqual(r.status_code,200)
                self.assertTrue(r.json()['runtime']['client_build_matches_backend'])
                self.assertEqual(client.get('/api/diagnostics',params={'client_version':'0.2.28.1.1'}).status_code,422)


if __name__=='__main__':unittest.main()
