import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

from live_monitor.http_data import HTTPData
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.sources import AccountHTTPDeferred, DouyinClient, GuestDouyinClient, RoomResolutionError
from test_live_status import target, live_room
from test_room_resolution import enter, html_room, response
from monitor_fixture import ROOM, confirm, fixture_monitor


class HTTPDataTests(unittest.TestCase):
    def setUp(self):
        self.authentication = {'state': 'valid', 'generation': 1}
        self.auth = SimpleNamespace(status=lambda: dict(self.authentication), credentials=Mock(return_value=('fixture', 'fixture')))
        self.http = HTTPData(self.auth, 'account', threading.Event())
        self.selection = self.http.selection()
        self.addCleanup(self.http.close)

    def test_concurrent_status_and_add_share_one_identity_verified_response(self):
        row = target()
        entered = threading.Event()
        release = threading.Event()
        client = DouyinClient()

        def fetch(*args, **kwargs):
            entered.set()
            if not release.wait(2):
                raise TimeoutError
            return response(enter())

        client.session.get = Mock(side_effect=fetch)
        with (patch('live_monitor.http_data.DouyinClient', return_value=client),
              patch('live_monitor.sources.signed_params', side_effect=lambda p, ua: p),
              ThreadPoolExecutor(max_workers=2) as pool):
            one = pool.submit(self.http.account_room, self.selection, 'add', row['url'])
            self.assertTrue(entered.wait(2))
            two = pool.submit(self.http.account_room, self.selection, 'status', row['url'], row)
            release.set()
            first, second = one.result(3), two.result(3)
        self.assertEqual(first.at, second.at)
        self.assertEqual(first.room, second.room)
        self.assertEqual(second.trace['http_requests'], 0)
        client.session.get.assert_called_once()
        self.assertEqual(self.http.snapshot()['reuse']['account_room_cache_hits'], 1)
        with self.assertRaises(RoomResolutionError) as conflict:
            self.http.cached_room(self.selection, row['url'], expected='901')
        self.assertEqual(conflict.exception.code, 'room_identity_mismatch')

    def test_weak_cached_offline_cannot_settle_a_transition(self):
        row = target()
        client = DouyinClient()
        client.session.get = Mock(side_effect=[response(enter(status=4)), response(enter(status=4)), response(html_room(status=2))])
        with (patch('live_monitor.http_data.DouyinClient', return_value=client),
              patch('live_monitor.http_data.METADATA_SPACING', 0),
              patch('live_monitor.sources.signed_params', side_effect=lambda p, ua: p)):
            self.assertEqual(self.http.account_room(self.selection, 'add', row['url']).room['status'], 4)
            result = self.http.account_room(self.selection, 'status', row['url'], row, confirm_offline=True)
        self.assertEqual(result.room['status'], 2)
        self.assertEqual(result.trace['http_requests'], 2)

    def test_on_demand_fan_club_reuses_live_identity_and_caches_only_for_the_account(self):
        self.http.select('guest')
        row, room = target(), live_room()
        client = DouyinClient()
        club = {'anchor_id': room['anchor_id'], 'total_fans_count': 90487, 'active_fans_count': 403,
                'today_new_fans_count': 16, 'member_list': [{'name':'discarded'}]}
        client.session.get = Mock(return_value=response({'status_code':0, 'data':{'club_info':club}}))
        with (patch('live_monitor.http_data.DouyinClient', return_value=client),
              patch('live_monitor.http_data.METADATA_SPACING', 0),
              patch('live_monitor.sources.signed_params', side_effect=lambda p, ua: p)):
            first = self.http.fan_club_stats(row, room)
            self.assertEqual(first, self.http.fan_club_stats(row, room))
            client.session.get.assert_called_once()
            self.assertEqual(set(first), {'total_members', 'lit_members', 'observed_at'})
            self.assertEqual((first['total_members'],first['lit_members']), (90487,403))
            self.assertEqual(self.http.snapshot()['counts']['account']['fan_club']['requests'], 1)
            self.assertFalse(self.http.snapshot()['counts']['guest'])
            self.authentication.update(state='expired', generation=2)
            with self.assertRaises(AccountHTTPDeferred) as expired:
                self.http.fan_club_stats(row, room)
            self.assertEqual(expired.exception.code, 'account_http_unavailable')
            client.session.get.assert_called_once()
            self.authentication.update(state='valid', generation=3)
            self.http.fan_club_stats(row, room)
            self.assertEqual(client.session.get.call_count, 2)

    def test_fan_club_offline_lookup_rejects_unmatched_or_missing_counts(self):
        row, room = target(), live_room()
        client = DouyinClient()
        fixtures = [{'anchor_id':'901','total_fans_count':0,'active_fans_count':0},
                    {'anchor_id':room['anchor_id'],'total_fans_count':0},
                    {'anchor_id':room['anchor_id'],'total_fans_count':0,'active_fans_count':0}]
        client.session.get = Mock(side_effect=[response(enter(status=4)), *[
            response({'status_code':0,'data':{'club_info':sample}}) for sample in fixtures]])
        with (patch('live_monitor.http_data.DouyinClient', return_value=client),
              patch('live_monitor.http_data.METADATA_SPACING', 0),
              patch('live_monitor.sources.signed_params', side_effect=lambda p, ua: p)):
            with self.assertRaises(RoomResolutionError) as conflict:
                self.http.fan_club_stats(row)
            self.assertEqual(conflict.exception.code, 'room_identity_mismatch')
            with self.assertRaises(RoomResolutionError) as missing:
                self.http.fan_club_stats(row, room)
            self.assertEqual(missing.exception.code, 'fan_club_unavailable')
            self.assertEqual(self.http.fan_club_stats(row, room)['lit_members'], 0)
        self.assertEqual(client.session.get.call_count, 4)

    def test_fan_club_access_denial_stops_additional_platform_requests(self):
        client = DouyinClient()
        client.session.get = Mock(return_value=response({'status_code':20003,'data':{}}))
        with (patch('live_monitor.http_data.DouyinClient', return_value=client),
              patch('live_monitor.sources.signed_params', side_effect=lambda p, ua: p)):
            with self.assertRaises(RoomResolutionError) as denied:
                self.http.fan_club_stats(target(), live_room())
            self.assertEqual(denied.exception.code, 'fan_club_access_denied')
            with self.assertRaises(AccountHTTPDeferred) as deferred:
                self.http.fan_club_stats(target(), live_room())
            self.assertEqual(deferred.exception.restriction,'fan_club_access_denied')
        client.session.get.assert_called_once()

    def test_add_waits_for_a_matching_rank_context_already_in_progress(self):
        row = target()
        entered, release, joining = threading.Event(), threading.Event(), threading.Event()
        ranked = Mock(resolution={'source': 'room_enter', 'http_requests': 1})
        ordinary = Mock()

        def rank_lookup(*args, **kwargs):
            entered.set()
            if not release.wait(2):
                raise TimeoutError
            return live_room()

        ranked.public_room.side_effect = rank_lookup
        original_wait = self.http.condition.wait

        def tracked_wait(seconds):
            joining.set()
            return original_wait(seconds)

        with (patch('live_monitor.http_data.DouyinClient', return_value=ordinary),
              patch.object(self.http.condition, 'wait', side_effect=tracked_wait),
              ThreadPoolExecutor(max_workers=2) as pool):
            context = pool.submit(self.http.account_room, self.selection, 'context', row['url'], rank_client=ranked)
            self.assertTrue(entered.wait(2))
            add = pool.submit(self.http.account_room, self.selection, 'add', row['url'])
            self.assertTrue(joining.wait(2))
            release.set()
            added=add.result(3)
            self.assertEqual(context.result(3).at, added.at)
            self.assertEqual(added.trace['http_requests'], 0)
        ranked.public_room.assert_called_once()
        ordinary.public_room.assert_not_called()

    def test_account_unavailable_never_runs_guest_fallback_and_live_messages_still_win(self):
        self.authentication['state'] = 'expired'
        guest = Mock()
        evidence = Mock(return_value=None)
        watcher = LiveStatusWatcher(Mock(), evidence, spacing=0, client_factory=guest, http_data=self.http)
        self.addCleanup(watcher.stop)
        watcher.sync([target()])
        watcher.check(watcher.take())
        self.assertEqual(watcher.snapshot('a')['status_check']['error_code'], 'account_http_unavailable')
        self.auth.credentials.assert_not_called()
        guest.assert_not_called()
        evidence.return_value = live_room()
        watcher.entries['a']['due'] = 0.
        watcher.check(watcher.take())
        self.assertEqual(watcher.snapshot('a')['status_check']['confirmed_source'], 'messages')
        self.assertEqual(watcher.snapshot('a')['stream_status'], 'live')

    def test_rate_limit_is_shared_across_account_jobs_and_survives_mode_selection(self):
        clock = [100.]
        room, priority, guest = DouyinClient(), DouyinClient(), GuestDouyinClient()
        self.addCleanup(room.close)
        self.addCleanup(priority.close)
        self.addCleanup(guest.close)
        room.session.get = Mock(return_value=response('', 429))
        room.session.get.return_value.headers['Retry-After'] = '95'
        self.http.bind_account(room, 'status', target(), self.selection)
        url = 'https://live.douyin.com/webcast/room/web/enter/'
        with patch('live_monitor.http_data.time.monotonic', side_effect=lambda: clock[0]):
            self.assertEqual(room._metadata_get(url).status_code, 429)
            self.http.select('guest')
            self.http.bind_guest(guest, 'public_message')
            guest.session.get = Mock(return_value=response(''))
            self.assertEqual(guest._metadata_get(url).status_code, 200)
            self.http.select('account')
            self.http.bind_account(priority, 'gift', target(), generation=1)
            priority.session.get = Mock(return_value=response(enter()))
            with self.assertRaises(AccountHTTPDeferred) as limited:
                priority._metadata_get(url)
            self.assertEqual(limited.exception.restriction, 'http_429')
            self.assertEqual(limited.exception.retry_seconds, 95)
            priority.session.get.assert_not_called()
            clock[0] += 96
            priority._metadata_get(url)
            priority._parse_note('ok')
        self.assertFalse(self.http.snapshot()['account_limits'])

    def test_rank_and_gift_can_start_while_ordinary_metadata_is_busy(self):
        metadata, rank, gift = Mock(), Mock(), Mock()
        self.http.bind_account(metadata, 'status', target(), self.selection)
        self.http.bind_account(rank, 'rank', selection=self.selection)
        gift.cancelled.return_value = False
        self.http.bind_account(gift, 'gift', target(), generation=1)
        metadata.access_before('room_enter')
        try:
            self.assertTrue(self.http.normal_active)
            rank.access_before('rank_full')
            rank.access_result('rank_full', 'finished', 0)
            gift.access_before('fixed_room')
            self.assertEqual(self.http.priority_active, 1)
            gift.access_result('fixed_room', 'finished', 0)
            with patch('live_monitor.http_data.time.monotonic', side_effect=[1, 1, 7]):
                with self.assertRaises(AccountHTTPDeferred):
                    metadata.access_before('anchor_profile')
        finally:
            metadata.access_result('room_enter', 'finished', 0)
        self.assertEqual(self.http.priority_active, 0)
        self.assertFalse(self.http.normal_active)

    def test_generation_change_drops_inflight_data_and_closes_idle_client(self):
        row = target()
        client = Mock(resolution={'source': 'room_enter'})

        def delayed_reply(*args, **kwargs):
            self.authentication['generation'] = 2
            return live_room()

        client.public_room.side_effect = delayed_reply
        with patch('live_monitor.http_data.DouyinClient', return_value=client):
            with self.assertRaises(AccountHTTPDeferred) as stale:
                self.http.account_room(self.selection, 'add', row['url'])
        self.assertEqual(stale.exception.code, 'http_source_changed')
        self.assertFalse(self.http.rooms)
        client.close.assert_called_once()

    def test_guest_packets_keep_live_status_current_while_http_waits(self):
        with fixture_monitor(gift=False) as (monitor, identifier):
            confirm(monitor, identifier)
            now = time.time()
            monitor.live_status.entries[identifier]['stream_status_at'] = now - 90
            public = monitor.public.row(identifier)
            public.packet_room, public.packet_at = ROOM['room_id'], now
            row = public.view()
            self.assertEqual((row['stream_status'], row['stream_status_at']), ('live', now))
            self.assertEqual(row['status_check']['confirmed_source'], 'messages')
            public.packet_room = 'stale-room'
            self.assertEqual(public.view()['stream_status'], 'unknown')
