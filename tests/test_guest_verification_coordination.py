"""Real diagnostic's local-defer race, using a virtual clock and no platform IO."""
from contextlib import contextmanager
import tempfile,time,unittest
from unittest.mock import Mock,patch
from live_monitor.guest_access import GuestAccess
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.sources import GuestDouyinClient,GuestAccessDeferred,RoomResolutionError
from live_monitor.collector import Monitor
from test_live_status import target,live_room,html_room
from test_guest_access_stability import response
from test_guest_verification import COOKIE


class GuestCoordinationTests(unittest.TestCase):
    def setUp(self):
        self.folder=tempfile.TemporaryDirectory();self.clock=1000.;self.wall=1796037100.
        self.patches=[patch('time.monotonic',lambda:self.clock),patch('time.time',lambda:self.wall+self.clock-1000)]
        for p in self.patches:p.start()
        self.w=LiveStatusWatcher(Mock(),lambda _:None,spacing=0);self.g=GuestAccess(self.folder.name)
        self.g.run_id='manual-test';self.g.target=target();self.g.coordinator=self.w;self.g.bind_client=self.w.bind_public_client
        self.g.show.clear();self.g._stage('waiting','human');self.waits=[];self.cancel_wait=False;self.timeout_wait=False
        def event(**e):
            if e['outcome']=='waiting':
                self.waits.append(e);self.assertEqual(self.g.state,'waiting_backoff');self.assertEqual(self.g.generation,0)
                if self.cancel_wait:self.g.cancelled.set()
                else:self.clock+=e['retry_seconds']+(2 if self.timeout_wait else .01)
        self.g.event_sink=event
    def tearDown(self):
        self.g.stop();self.w.stop()
        for p in reversed(self.patches):p.stop()
        self.folder.cleanup()
    def restrict(self,seconds=60):
        self.w._public_result('fixed_room','anchor:900',True,'guest_verification_required',seconds)
        self.w._public_result('fixed_room','anchor:901',True,'guest_verification_required',seconds)
    def run_probe(self,client=None,on_cookies=None,on_poll=None):
        client=client or GuestDouyinClient()
        if not hasattr(client,'synthetic_configured'):
            def public_room(*args,**kwargs):
                client.access_before('fixed_room');client.access_result('fixed_room','finished',0)
                client.resolution={'requests':[{'endpoint':'fixed_room','parse':'ok','http_status':200}]}
                client.access_result('fixed_room','ok',0);return live_room()
            client.public_room=Mock(side_effect=public_room)
        @contextmanager
        def browser(profile,url,cancelled,started,finished):
            started(111);self.g.manual_confirmed_at=time.time();self.g.confirmed.set()
            def command(method,*args):
                if method=='Target.getTargets':
                    if on_poll:on_poll()
                    return {'targetInfos':[]}
                if on_cookies and not getattr(command,'cookies_read',False):on_cookies();command.cookies_read=True
                return {'cookies':[COOKIE]}
            try:yield command,{'User-Agent':'fixture-guest'}
            finally:finished()
        with patch('live_monitor.guest_access.interactive_browser',browser),patch('live_monitor.guest_access.GuestDouyinClient',return_value=client):self.g._run(target())
        return client
    def test_confirm_waits_for_existing_34_second_backoff_then_probes_once(self):
        self.restrict();self.clock+=25.8
        c=self.run_probe()
        self.assertEqual(c.public_room.call_count,1);self.assertEqual(len(self.waits),1)
        self.assertAlmostEqual(self.waits[0]['retry_seconds'],34.2)
        self.assertEqual(self.g.state,'verified');self.assertEqual(self.g.generation,1);self.assertIsNone(self.g.pid)
        self.assertEqual([s['stage'] for s in self.g.stage_history],['waiting','waiting_backoff','checking','saving','resuming','verified'])
        self.assertIsNone(self.w.verification_owner)
    def test_background_limit_while_human_verifies_is_respected(self):
        c=self.run_probe(on_cookies=lambda:self.restrict(180))
        self.assertEqual(c.public_room.call_count,1);self.assertGreaterEqual(self.waits[0]['retry_seconds'],180)
        self.assertEqual(self.g.state,'verified')
    def test_cancellation_and_timeout_do_not_publish_or_leave_owner(self):
        self.restrict();self.cancel_wait=True;c=self.run_probe()
        self.assertEqual(c.public_room.call_count,0);self.assertEqual(self.g.state,'cancelled')
        self.assertFalse(self.g.path.exists());self.assertIsNone(self.w.verification_owner)
    def test_wait_timeout_is_not_platform_challenge_or_success(self):
        self.restrict();self.g.verification_timeout=1;self.timeout_wait=True;c=self.run_probe()
        self.assertEqual(c.public_room.call_count,0);self.assertEqual(self.g.error_kind,'timeout')
        self.assertEqual(self.g.generation,0);self.assertIsNone(self.g.pid);self.assertIsNone(self.w.verification_owner)
    def test_closed_browser_during_wait_is_distinct_and_releases_reservation(self):
        self.restrict();polls=[]
        def closed():
            polls.append(1)
            if len(polls)>1:raise RuntimeError('closed synthetic browser')
        c=self.run_probe(on_poll=closed)
        self.assertEqual(c.public_room.call_count,0);self.assertEqual(self.g.error_kind,'browser')
        self.assertEqual(self.g.generation,0);self.assertIsNone(self.w.verification_owner);self.assertIsNone(self.g.pid)
    def test_defer_mid_reflow_resumes_fixed_request_without_repeating_reflow(self):
        c=GuestDouyinClient();c.synthetic_configured=True;c.bootstrap=Mock()
        calls=[]
        def get(url,**kwargs):
            calls.append(url)
            if len(calls)==1:self.restrict(60)
            return response(html_room())
        c.session.get=Mock(side_effect=get)
        t={**target(),'url':'https://webcast.amemv.com/douyin/webcast/reflow/800'}
        real=c.public_room;c.public_room=lambda *a,**kw:real(t['url'],expected_anchor_id=t['anchor_id'])
        self.run_probe(client=c)
        self.assertEqual(len(calls),2);self.assertIn('/reflow/',calls[0]);self.assertEqual(calls[1],target()['url'])
        self.assertEqual(self.g.state,'verified');self.assertEqual(len(self.waits),1)
    def test_platform_challenge_after_wait_stops_once_without_saving(self):
        self.restrict();c=GuestDouyinClient();c.synthetic_configured=True
        def denied(*a,**kw):
            c.access_before('fixed_room');c.access_result('fixed_room','guest_verification_required',60);c.access_result('fixed_room','finished',0)
            raise RoomResolutionError('guest_verification_required')
        c.public_room=Mock(side_effect=denied);self.run_probe(c)
        self.assertEqual(c.public_room.call_count,1);self.assertEqual(self.g.state,'restricted');self.assertEqual(self.g.error_kind,'platform_verification')
        self.assertEqual(self.g.generation,0);self.assertFalse(self.g.path.exists())
    def test_reservation_waits_for_old_request_and_blocks_new_background_only(self):
        c=GuestDouyinClient();self.w.bind_public_client(c,target());c.access_before('room_enter')
        self.w.reserve_verification('manual-test');self.assertGreater(self.w.verification_delay('manual-test',target())[0],0)
        with self.assertRaises(GuestAccessDeferred):c.access_before('fixed_room')
        c.access_result('room_enter','finished',0)
        self.assertEqual(self.w.verification_delay('manual-test',target())[0],0)
        self.w.release_verification('manual-test');c.access_before('fixed_room');c.access_result('fixed_room','finished',0);c.close()
    def test_unresolved_share_cannot_skip_a_known_anchor_endpoint_cooldown(self):
        self.w._public_result('fixed_room','anchor:900',True,'guest_verification_required',90)
        self.w.reserve_verification('manual-test')
        self.assertEqual(self.w.verification_delay('manual-test',{'id':'unknown-share'})[0],90)
    def test_long_retry_after_is_not_discarded_by_a_later_other_target_failure(self):
        self.w._public_result('fixed_room','anchor:900',True,'http_429',180)
        self.clock+=125
        self.w._public_result('fixed_room','anchor:901',True,'guest_verification_required',60)
        with self.assertRaises(GuestAccessDeferred):self.w._public_before('fixed_room','anchor:900')
    def test_rank_guest_home_initialization_also_honors_manual_reservation(self):
        manager=Monitor.__new__(Monitor);manager.guests=self.g;manager.live_status=self.w
        c=manager.guest_client();c.session.get=Mock()
        self.w.reserve_verification('manual-test')
        with self.assertRaises(GuestAccessDeferred) as raised:c.bootstrap()
        self.assertEqual(raised.exception.wait_reason,'manual_verification');c.session.get.assert_not_called();c.close()
    def test_account_evidence_is_reused_without_advancing_time_then_expires(self):
        self.w.sync([target()]);key=target()['id'];token=self.w.target_token(key)
        self.assertTrue(self.w.accept_account_status(key,live_room(status=4),token));original=self.w.snapshot(key)['stream_status_at']
        self.clock+=16;self.w.local.client=Mock();self.w.local.client.resolution={}
        self.w.check(self.w.take())
        self.assertEqual(self.w.snapshot(key)['stream_status_at'],original);self.w.local.client.detect_live_status.assert_not_called()
        self.assertTrue(self.w.snapshot(key)['status_check']['account_evidence_fresh'])
        self.clock+=46;self.w.local.client.detect_live_status.side_effect=RoomResolutionError('guest_verification_required')
        self.w.check(self.w.take());s=self.w.snapshot(key)
        self.assertEqual(s['stream_status'],'unknown');self.assertFalse(s['status_check']['account_evidence_fresh'])
        self.assertEqual(s['stream_status_at'],original)


if __name__=='__main__':unittest.main()
