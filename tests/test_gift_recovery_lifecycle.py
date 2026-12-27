"""The existing recovery budget belongs to the anchor, not a replaceable worker."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import Mock, patch

from live_monitor.collector import RoomWorker
from live_monitor.gift_recovery import recovery_status
from monitor_fixture import fixture_monitor


class RecoveryLifecycleTests(unittest.TestCase):
    def worker(self, monitor, key):
        row = next(row for row in monitor.db.streamers() if row['id'] == key)
        worker = RoomWorker(monitor, row)
        worker.state.update(status='live', room_id='801')
        worker.renew_session = Mock()
        worker.diagnostics.snapshot = Mock(return_value={'connected_at': 1, 'last_gift_message_at': 10, 'last_packet_at': 1000})
        monitor.workers[key] = worker
        return worker

    def test_worker_replacement_gift_toggle_and_alias_keep_cooldown_and_window(self):
        with fixture_monitor() as (monitor, key):
            first = self.worker(monitor, key)
            with patch('live_monitor.collector.time.time', return_value=1000):
                monitor.reconnect_gifts(key, automatic=True)
            # This case supplies replacement workers below; do not launch a
            # real account/network worker while toggling the budget fixture.
            with patch.object(monitor.control,'reconcile'):
                monitor.set_gift_enabled(key, False)
                monitor.set_gift_enabled(key, True)
            second = self.worker(monitor, key)
            self.assertIs(first.recovery_budget, second.recovery_budget)
            self.assertEqual(second.gift_recovery_attempts, [1000])
            second.diagnostics.snapshot.return_value['last_packet_at'] = 1500
            with patch('live_monitor.collector.time.time', return_value=1500), self.assertRaises(ValueError):
                monitor.reconnect_gifts(key, automatic=True)
            second.diagnostics.snapshot.return_value['last_packet_at'] = 1601
            with patch('live_monitor.collector.time.time', return_value=1601):
                monitor.reconnect_gifts(key, automatic=True)
            third = self.worker(monitor, key)
            third.diagnostics.snapshot.return_value['last_packet_at'] = 2202
            with patch('live_monitor.collector.time.time', return_value=2202), self.assertRaises(ValueError):
                monitor.reconnect_gifts(key, automatic=True)
            self.assertEqual(third.gift_recovery_attempts, [1000, 1601])
            self.assertEqual(recovery_status(third.diagnostics.snapshot(), third.gift_recovery_attempts, 2202)['state'], 'attempt_limit')
            alias = dict(third.streamer, id='other-monitor-number', web_rid='100002')
            alias_worker = RoomWorker(monitor, alias)
            self.assertIs(alias_worker.recovery_budget, third.recovery_budget)
            third.diagnostics.snapshot.return_value['last_packet_at'] = 2800
            with patch('live_monitor.collector.time.time', return_value=2800):
                monitor.reconnect_gifts(key, automatic=True)
            self.assertEqual(third.gift_recovery_attempts, [1601, 2800])

    def test_new_connection_grace_and_no_first_gift_are_not_overridden_by_budget(self):
        with fixture_monitor() as (monitor, key):
            worker = self.worker(monitor, key)
            for counters in [
                {'connected_at': 1, 'last_packet_at': 1000, 'last_gift_message_at': None},
                {'connected_at': 995, 'last_packet_at': 1000, 'last_gift_message_at': 10},
                {'connected_at': 1, 'last_packet_at': 800, 'last_gift_message_at': 10},
            ]:
                worker.diagnostics.snapshot.return_value = counters
                with patch('live_monitor.collector.time.time', return_value=1000), self.assertRaises(ValueError):
                    monitor.reconnect_gifts(key, automatic=True)
            worker.renew_session.assert_not_called()
            self.assertEqual(worker.gift_recovery_attempts, [])

    def test_concurrent_requests_claim_one_attempt_and_manual_recovery_keeps_budget(self):
        with fixture_monitor() as (monitor, key):
            worker = self.worker(monitor, key)
            def request(_):
                try:
                    monitor.reconnect_gifts(key, automatic=True)
                    return True
                except ValueError:
                    return False
            with patch('live_monitor.collector.time.time', return_value=1000), ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(request, range(20)))
            self.assertEqual(sum(results), 1)
            worker.renew_session.assert_called_once()
            self.assertEqual(worker.gift_recovery_attempts, [1000])
            with patch('live_monitor.collector.time.time', return_value=1100):
                monitor.reconnect_gifts(key, automatic=False)
            self.assertEqual(worker.gift_recovery_attempts, [1000])
            second = self.worker(monitor, key)
            with patch('live_monitor.collector.time.time', return_value=1101), self.assertRaises(ValueError):
                monitor.reconnect_gifts(key)
            second.diagnostics.snapshot.return_value['last_packet_at'] = 1601
            second.reconnect.set()
            with patch('live_monitor.collector.time.time', return_value=1601), self.assertRaises(ValueError):
                monitor.reconnect_gifts(key, automatic=True)
            self.assertEqual(second.gift_recovery_attempts, [1000])

    def test_other_anchor_does_not_share_budget_and_expired_inactive_entries_are_released(self):
        with fixture_monitor() as (monitor, key):
            worker = self.worker(monitor, key)
            worker.gift_recovery_attempts[:] = [1000]
            other = RoomWorker(monitor, dict(worker.streamer, id='different', anchor_id='901'))
            self.assertIsNot(other.recovery_budget, worker.recovery_budget)
            self.assertEqual(other.gift_recovery_attempts, [])
            other.recovery_budget['created_at'] = 1
            monitor.maintenance()
            self.assertNotIn('anchor:901', monitor.recovery_budgets)
            self.assertIn('anchor:900', monitor.recovery_budgets)


if __name__ == '__main__':
    unittest.main()
