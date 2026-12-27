"""Independent request counts, continuation identity, cancellation and partial cards."""
import tempfile
import unittest
from unittest.mock import patch

from live_monitor.database import Database
from live_monitor.fans_query import FansClient, FansQueries, FansQueryError
from test_fans_query import Response, Session, TARGET, card


class Clock:
    def __init__(self):
        self.now = 1000.

    def sleep(self, seconds):
        self.now += seconds


class QueryContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.service = FansQueries(self.db)
        self.anchors = [{'anchor_id': str(234560 + n), 'nickname': 'synthetic-' + str(n), 'avatar': ''} for n in range(3)]
        self.db.set_setting('fans_query_anchors', self.anchors)
        self.clock = Clock()
        self.monotonic = patch('live_monitor.fans_query.time.monotonic', lambda: self.clock.now)
        self.sleep = patch('live_monitor.fans_query.time.sleep', self.clock.sleep)
        self.sign = patch('live_monitor.fans_query.signed_params', side_effect=lambda values, agent: values)
        for patcher in [self.monotonic, self.sleep, self.sign]:
            patcher.start()
        self.target = 'https://www.douyin.com/user/' + TARGET['sec_uid']

    def tearDown(self):
        self.service.close()
        for patcher in [self.sign, self.sleep, self.monotonic]:
            patcher.stop()
        self.db.close()
        self.temp.cleanup()

    def responses(self):
        identity = {'status_code': 0, 'data': {**TARGET, 'id': TARGET['uid'], 'pay_grade': {'level': 40}}}
        cards = [Response(card(owner=a['anchor_id'], level=level)) for a, level in zip(self.anchors, [16, 10, 0])]
        return [Response('<html>guest</html>'), Response(identity), *cards]

    def query(self, **kwargs):
        return self.service.query(self.target, [], reference_ids=[a['anchor_id'] for a in self.anchors], **kwargs)

    def test_two_batches_reuse_one_guest_and_identity_without_accelerating_requests(self):
        session = Session(self.responses() + self.responses()[2:])
        with patch('live_monitor.fans_query.FansClient', side_effect=lambda cancelled: FansClient(cancelled, session)) as factory:
            first = self.query(keep_context=True)
            starts = [self.clock.now]
            self.clock.sleep(10.5)
            second = self.query(query_token=first['query_token'])
            starts.append(self.clock.now)
        self.assertEqual(factory.call_count, 1)
        self.assertEqual([first['request_count'], second['request_count']], [5, 3])
        self.assertEqual(len(session.calls), 8)
        self.assertGreaterEqual(starts[1] - starts[0], 10.5)
        self.assertEqual([r['level'] for r in first['results']], [16, 10, None])
        self.assertEqual(first['results'], second['results'])
        self.assertEqual(first['person']['uid'], TARGET['uid'])
        self.assertTrue(session.closed)
        self.assertIsNone(self.service.context)
        self.assertEqual(self.db.streamers(), [])

    def test_restriction_returns_verified_partial_batch_and_stops_without_retry(self):
        session = Session(self.responses()[:3] + [Response({}, status=403), Response(card())])
        with patch('live_monitor.fans_query.FansClient', side_effect=lambda cancelled: FansClient(cancelled, session)):
            result = self.query(keep_context=True)
        self.assertEqual(len(session.calls), 4)
        self.assertEqual([r['level'] for r in result['results']], [16])
        self.assertEqual(result['stopped']['code'], 'platform_restricted')
        self.assertNotIn('query_token', result)
        self.assertTrue(session.closed)

    def test_identity_conflict_preserves_only_prior_verified_cards(self):
        session = Session(self.responses()[:3] + [Response(card(uid='999990'))])
        with patch('live_monitor.fans_query.FansClient', side_effect=lambda cancelled: FansClient(cancelled, session)):
            result = self.query(keep_context=True)
        self.assertEqual([r['level'] for r in result['results']], [16])
        self.assertEqual(result['stopped']['code'], 'target_mismatch')
        self.assertTrue(session.closed)

    def test_cancel_idle_context_closes_and_rejects_continuation_without_new_session(self):
        session = Session(self.responses())
        with patch('live_monitor.fans_query.FansClient', side_effect=lambda cancelled: FansClient(cancelled, session)) as factory:
            first = self.query(keep_context=True)
            self.assertTrue(self.service.cancel_context(first['query_token'])['cancelled'])
            with self.assertRaises(FansQueryError) as raised:
                self.query(query_token=first['query_token'])
            self.assertEqual(raised.exception.code, 'query_expired')
        self.assertEqual(factory.call_count, 1)
        self.assertTrue(session.closed)
        self.assertIsNone(self.service.context)
        self.assertEqual(len(self.service.references()), 3)

    def test_first_request_can_cancel_before_any_response_token_is_received(self):
        token = 'c' * 48
        session = Session(self.responses())
        original = session.get
        def cancel_during_get(*args, **kwargs):
            self.assertEqual(self.service.context['token'], token)
            self.assertTrue(self.service.cancel_context(token)['cancelled'])
            return original(*args, **kwargs)
        session.get = cancel_during_get
        with patch('live_monitor.fans_query.FansClient', side_effect=lambda cancelled: FansClient(cancelled, session)):
            with self.assertRaises(FansQueryError) as raised:
                self.query(query_token=token, start_context=True, keep_context=True)
        self.assertEqual(raised.exception.code, 'cancelled')
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.closed)
        self.assertIsNone(self.service.context)

    def test_timeout_and_changed_target_do_not_silently_initialize_a_replacement(self):
        for expire in [False, True]:
            with self.subTest(expire=expire):
                self.service.last_started = float('-inf')
                session = Session(self.responses())
                with patch('live_monitor.fans_query.FansClient', side_effect=lambda cancelled: FansClient(cancelled, session)) as factory:
                    first = self.query(keep_context=True)
                    self.clock.sleep(80 if expire else 10.5)
                    if expire:
                        self.service.maintenance()
                    with self.assertRaises(FansQueryError) as raised:
                        self.service.query('different-user', [], reference_ids=[self.anchors[0]['anchor_id']], query_token=first['query_token'])
                    self.assertEqual(raised.exception.code, 'query_expired' if expire else 'target_mismatch')
                    self.assertEqual(factory.call_count, 1)
                    self.assertEqual(len(session.calls), 5)
                self.assertTrue(session.closed)
                self.assertIsNone(self.service.context)

    def test_busy_query_and_cooldown_remain_global_and_local_add_does_not_use_network(self):
        session = Session(self.responses())
        with patch('live_monitor.fans_query.FansClient', side_effect=lambda cancelled: FansClient(cancelled, session)) as factory:
            first = self.query(keep_context=True)
            with self.assertRaises(FansQueryError) as raised:
                self.query()
            self.assertEqual(raised.exception.code, 'query_busy')
            with self.assertRaises(FansQueryError) as raised:
                self.query(query_token=first['query_token'])
            self.assertEqual(raised.exception.code, 'query_cooldown')
            saved = self.service.save_reference(self.anchors[0])
            self.assertTrue(saved['already_added'])
            self.assertEqual(factory.call_count, 1)


if __name__ == '__main__':
    unittest.main()
