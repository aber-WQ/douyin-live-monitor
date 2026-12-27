import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from live_monitor.guest_access import GuestAccess
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.sources import GuestAccessDeferred, GuestDouyinClient
from test_guest_verification import COOKIE
from test_live_status import live_room, target
from test_room_resolution import enter, html_room, response


class MonitorStabilityTests(unittest.TestCase):
    def test_first_offline_crosscheck_then_fast_offline_then_new_room(self):
        clock = [1000.]
        watcher = LiveStatusWatcher(Mock(), lambda _: None, spacing=0)
        client = GuestDouyinClient()
        watcher.local.client = client
        client.session.get = Mock(side_effect=[response(enter(status=4)), response(html_room(status=4)),
                                               response(enter(status=4)), response(enter(room_id='802'))])
        with patch('time.monotonic', lambda: clock[0]), patch('live_monitor.sources.signed_params', side_effect=lambda p, ua: p):
            watcher.sync([target()])
            for expected in ['offline', 'offline', 'live']:
                watcher.check(watcher.take())
                self.assertEqual(watcher.snapshot('a')['stream_status'], expected)
                clock[0] += 15
        self.assertEqual(watcher.live_room('a')['room_id'], '802')
        self.assertEqual(watcher.statistics()['status_http_requests'], {'room_enter': 3, 'fixed_room': 1})
        client.close()

    def test_old_control_does_not_end_a_new_room(self):
        changed = Mock()
        watcher = LiveStatusWatcher(changed, lambda _: None)
        watcher.sync([target()])
        watcher.confirm_live('a', live_room('802'))
        watcher.mark_ended('a', '801')
        self.assertEqual(watcher.live_room('a')['room_id'], '802')
        changed.assert_not_called()
        watcher.mark_ended('a', '802')
        self.assertIsNone(watcher.live_room('a'))
        self.assertIsNone(watcher.entries['a']['room'])
        self.assertEqual(changed.call_args.args[1]['stream_status'], 'offline')

    def test_generation_is_reused_by_new_and_existing_guests(self):
        with tempfile.TemporaryDirectory() as directory:
            guest = GuestAccess(directory)
            existing = guest.client()
            guest.synchronize(existing)
            guest.seed = [COOKIE]
            guest.generation += 1
            new = guest.client()
            clients = [existing, new]
            with patch('live_monitor.sources.signed_params', side_effect=lambda p, ua: p):
                for client in clients:
                    client.session.get = Mock(return_value=response(enter()))
                    client.public_room(target()['url'])
                    client.session.get.assert_called_once()
                    self.assertEqual(client.guest_generation, guest.generation)
                    self.assertEqual(list(client.session.cookies)[0].name, COOKIE['name'])
                    client.close()

    def test_explicit_room_challenge_and_rank_rate_limit_stay_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            guest = GuestAccess(directory)
            watcher = LiveStatusWatcher(Mock(), lambda _: None)
            client = guest.client()
            watcher.bind_public_client(client, target())
            client.access_result('fixed_room', 'guest_verification_required', 60)
            self.assertEqual(guest.status()['restricted_endpoints'], {})
            client.access_result('rank_full', 'http_429', 95)
            self.assertEqual(guest.status()['restricted_endpoints'], {'rank_full': 'http_429'})
            other = guest.client()
            watcher.bind_public_client(other, {'id': 'other', 'anchor_id': '901'})
            with self.assertRaises(GuestAccessDeferred) as raised:
                other.access_before('rank_full')
            self.assertGreaterEqual(raised.exception.retry_seconds, 94)
            other.access_before('rank_hour')
            other.access_result('rank_hour', 'finished', 0)
            other.access_result('rank_hour', 'ok', 0)
            self.assertIn('rank_full', guest.status()['restricted_endpoints'])
            client.close()
            other.close()

    def test_guest_recovery_leaves_healthy_connection_and_real_retry_time_alone(self):
        watcher = LiveStatusWatcher(Mock(), lambda _: live_room())
        watcher.sync([target()])
        watcher.confirm_live('a', live_room())
        watcher.guest_recovered(target(), live_room(status=4), time.time())
        self.assertEqual(watcher.snapshot('a')['stream_status'], 'live')
        watcher.changed.assert_not_called()
        due = watcher.entries['a']['due']
        watcher.guest_recovered(target(), live_room(), time.time())
        self.assertEqual(watcher.entries['a']['due'], due)
