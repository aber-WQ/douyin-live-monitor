"""Uncertain login checks must not tear down healthy message collectors."""
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from live_monitor.auth import AuthManager
from live_monitor.collector import Monitor


class AuthenticationContinuity(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.auth = AuthManager(self.directory.name, lambda: None)
        self.auth.save([{'name': 'sessionid', 'value': 'synthetic-only', 'domain': '.douyin.com'}], 'fixture-browser')
        self.monitor = Monitor.__new__(Monitor)
        self.monitor.lock = threading.RLock()
        self.monitor.auth = self.auth
        self.monitor.auth_generation = self.auth.status()['generation']
        self.monitor.cache_at = 123
        self.worker = Mock()
        self.monitor.workers = {'fixture': self.worker}
        self.monitor.public = Mock()
        self.monitor._collection_control = Mock()
        self.monitor.live_status = Mock()
        self.auth.on_change = self.monitor.auth_changed

    def tearDown(self):
        self.auth.stop()
        self.directory.cleanup()

    def test_transient_network_uncertainty_and_recovery_do_not_restart_healthy_socket(self):
        generation = self.auth.status()['generation']
        with patch('live_monitor.auth.DouyinClient.session_valid', side_effect=[None, True]):
            self.assertEqual(self.auth.verify()['state'], 'unknown')
            self.assertEqual(self.auth.status()['generation'], generation)
            self.assertEqual(self.monitor.cache_at, 0)
            self.assertEqual(self.auth.verify()['state'], 'valid')
        self.assertEqual(self.auth.status()['generation'], generation)
        self.worker.renew_session.assert_not_called()
        self.monitor.public.stop.assert_not_called()
        self.monitor.live_status.invalidate.assert_not_called()

    def test_initial_confirmation_of_saved_session_does_not_interrupt_bootstrap(self):
        self.auth.state = 'checking'
        generation = self.auth.generation
        with patch('live_monitor.auth.DouyinClient.session_valid', return_value=True):
            self.auth.verify()
        self.assertEqual(self.auth.generation, generation)
        self.worker.renew_session.assert_not_called()

    def test_expiration_stops_collection_and_valid_recovery_renews_once(self):
        generation = self.auth.generation
        with patch('live_monitor.auth.DouyinClient.session_valid', side_effect=[False, None, True]):
            self.assertEqual(self.auth.verify()['state'], 'expired')
            self.assertEqual(self.auth.credentials()[0], '')
            self.assertEqual(self.auth.generation, generation + 1)
            self.worker.renew_session.assert_called_once()
            self.worker.close.assert_called_once()
            self.monitor.public.stop.assert_not_called()
            self.monitor.live_status.invalidate.assert_not_called()
            self.assertEqual(self.auth.verify()['state'], 'expired')
            self.assertEqual(self.worker.renew_session.call_count, 1)
            self.assertEqual(self.auth.verify()['state'], 'valid')
            self.assertEqual(self.auth.generation, generation + 2)
            self.assertEqual(self.worker.renew_session.call_count, 2)

    def test_new_login_and_logout_still_replace_collection_session(self):
        self.auth.save([{'name': 'sessionid', 'value': 'synthetic-new-account', 'domain': '.douyin.com'}], 'new-fixture-browser')
        self.worker.renew_session.assert_called_once()
        self.auth.logout()
        self.assertEqual(self.auth.status()['state'], 'missing')
        self.assertEqual(self.worker.renew_session.call_count, 2)
        self.monitor.public.stop.assert_not_called()
        self.monitor.live_status.invalidate.assert_not_called()
