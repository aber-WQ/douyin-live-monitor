"""Recovery is bounded, observable and never changes gift accounting."""
import unittest
from unittest.mock import patch

from live_monitor.diagnostics import RoomDiagnostics
from live_monitor.gift_recovery import recovery_due, recovery_status


class GiftRecoveryTests(unittest.TestCase):
    def test_uploaded_snapshot_is_observing_for_another_fifty_seconds(self):
        now = 1795698928.162
        d = {'connected_at': 1795698138.854, 'last_packet_at': 1795698927.55,
             'last_gift_message_at': 1795698798.278}
        result = recovery_status(d, [], now)
        self.assertEqual(result['state'], 'observing')
        self.assertAlmostEqual(result['next_automatic_at']-now, 50.116, places=2)
        self.assertFalse(recovery_due(d, [], now))

    def test_new_connection_gets_grace_despite_retained_old_gift_timestamp(self):
        d = {'connected_at': 995, 'last_packet_at': 999, 'last_gift_message_at': 10}
        self.assertFalse(recovery_due(d, [], 1000))
        d['last_packet_at'] = 1175
        self.assertTrue(recovery_due(d, [], 1175))

    def test_budget_cooldown_and_sliding_window_are_reported_consistently(self):
        d = {'connected_at': 1, 'last_packet_at': 1000, 'last_gift_message_at': 10}
        self.assertEqual(recovery_status(d, [800], 1000)['state'], 'cooldown')
        result = recovery_status(d, [100, 800], 1000)
        self.assertEqual((result['state'], result['next_automatic_at']), ('attempt_limit', 1900))
        d['last_packet_at'] = 1900
        result = recovery_status(d, [100, 800], 1900)
        self.assertEqual((result['state'], result['automatic_attempts_in_window']), ('due', 1))
        d['last_packet_at'] = 1800
        self.assertFalse(recovery_due(d, [], 1900))
        self.assertEqual(recovery_status({}, [], 1900)['state'], 'waiting_first_gift')

    def test_post_request_old_socket_events_do_not_claim_recovery(self):
        d = RoomDiagnostics()
        with patch('time.time', return_value=100):d.opened()
        with patch('time.time', return_value=200):d.recovery_requested(automatic=True)
        with patch('time.time', return_value=201):d.event('WebcastGiftMessage');d.count('stored_quantity', 1)
        last = d.recovery_snapshot()['last_request']
        self.assertNotIn('first_standard_gift_at', last)
        self.assertNotIn('first_stored_gift_at', last)
        with patch('time.time', return_value=205):d.opened()
        with patch('time.time', return_value=210):d.event('WebcastGiftMessage')
        with patch('time.time', return_value=211):d.count('stored_quantity', 2)
        with patch('time.time', return_value=215):d.event('WebcastGiftMessage')
        result = d.recovery_snapshot()
        self.assertEqual((result['requests'], result['automatic_requests']), (1, 1))
        self.assertEqual(result['last_request']['reconnected_at'], 205)
        self.assertEqual(result['last_request']['first_standard_gift_at'], 210)
        self.assertEqual(result['last_request']['first_stored_gift_at'], 211)
        self.assertEqual(d.snapshot()['stored_quantity'], 3)
        result['last_request']['first_standard_gift_at'] = -1
        self.assertEqual(d.recovery_snapshot()['last_request']['first_standard_gift_at'], 210)

    def test_alternate_gift_signals_are_diagnostic_only_and_bounded(self):
        d = RoomDiagnostics()
        with patch('time.time', return_value=12):d.event('WebcastGiftPlayEventMessage')
        with patch('time.time', return_value=13):d.event('WebcastLightGiftMessage')
        d.event('WebcastChatMessage')
        result = d.snapshot()
        self.assertEqual(result['gift_signal_times'], {'WebcastGiftPlayEventMessage': 12, 'WebcastLightGiftMessage': 13})
        self.assertIsNone(result['last_gift_message_at'])
        self.assertEqual(result['stored_quantity'], 0)
