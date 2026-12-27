"""Local workbench publication tests. No platform sessions or sockets."""

import asyncio
import json
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from live_monitor.collector import Monitor, ViewCache
from live_monitor.database import Database
from live_monitor.state_sync import StatePublisher, Subscriptions, state_patch


class SavedSamplesTests(unittest.TestCase):
    def test_one_seek_per_alias_one_statement_for_the_list(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(folder)
            try:
                entries = [(str(i), str(1000 + i)) for i in range(200)]
                entries.extend([('removed', '1001'), ('x', '0'), ('y', '0'), ('empty', '')])
                with db.connection:
                    db.connection.executemany(
                        """INSERT INTO streamers(id,web_rid,nickname,url,created_at,anchor_id,removed)
                           VALUES (?,?,'same','',0,?,?)""",
                        [(key, key, anchor, key == 'removed') for key, anchor in entries],
                    )
                    db.connection.executemany(
                        'INSERT INTO snapshots(streamer_id,at,room_id,online) VALUES (?,?,?,?)',
                        [(str(i), 5, str(i), i) for i in range(200)]
                        + [('removed', 5, 'old', 654), ('removed', 4, 'older', 999),
                           ('x', 11, 'only', 90)],
                    )
                    db.connection.execute(
                        """INSERT INTO sessions(room_id,streamer_id,monitor_started_at,last_seen,session_likes)
                           VALUES('old','removed',1,5,1234)"""
                    )
                ids = [key for key, _ in entries] + ['1', 'missing']
                expected = {key: row for key in ids if (row := db.latest(key))}
                statements = []
                db.connection.set_trace_callback(statements.append)
                self.assertEqual(db.latest_many([]), {})
                self.assertEqual(db.latest_many(ids), expected)
                self.assertEqual(len(statements), 1)
                self.assertNotIn('y', expected)
                self.assertNotIn('empty', expected)
                self.assertEqual(expected['1']['online'], 654)
                self.assertEqual(expected['1']['session_likes'], 1234)
            finally:
                db.close()


class PublicationTests(unittest.TestCase):
    def test_critical_change_during_read_does_not_revalidate_the_old_view(self):
        monitor = Monitor.__new__(Monitor)
        monitor.lock = threading.RLock()
        monitor.cache_at = 0
        monitor.workers = {}
        monitor.boards = {}
        monitor.last_cleanup = None
        monitor.db = Mock()
        monitor.db.streamers.return_value = []
        monitor.db.setting.return_value = {}
        monitor.auth = Mock()
        monitor._collection_control = Mock()
        monitor.pk_listeners = set()
        monitor.db.monitor_groups.side_effect = [[], ['new']]

        def change():
            monitor.pk_changed(critical=True)
            monitor.auth.status.side_effect = None
            return {}

        monitor.auth.status.side_effect = change
        with patch('live_monitor.collector.time.time', return_value=7202):
            self.assertEqual(monitor.view()['monitor_groups'], [])
            self.assertEqual(monitor.cache_at, 0)
            second = monitor.view()
            self.assertEqual(second['monitor_groups'], ['new'])
            self.assertIs(monitor.view(), second)

    def test_hour_boundary_and_clock_rollback_expire_a_warm_view(self):
        slot = ViewCache(7199.8, {'server_time': 7199.5})
        self.assertTrue(slot.reusable(7199.99))
        self.assertFalse(slot.reusable(7200.01))
        self.assertFalse(slot.reusable(7000))

    def test_one_transition_three_sequences_private_details_and_late_client(self):
        publisher = StatePublisher(None, None)
        old = {'streamers': [{'id': 'a', 'stale': 1}, {'id': 'b'}, {'id': 'c'}]}
        new = {'streamers': [{'id': 'c'}, {'id': 'a', 'added': None}, {'id': 'd'}]}
        blank = {'detail': None, 'pk_detail': None}
        gift = {**blank, 'detail': {'senders': ['private']}}
        pk = {**blank, 'pk_detail': {'current': {'battle_id': '123'}}}
        with patch('live_monitor.state_sync.state_patch', wraps=state_patch) as diff:
            first = publisher.frame((old, blank), (new, gift), 9)
            second = publisher.frame((old, blank), (new, pk), 2)
            third = publisher.frame((old, gift), (new, blank), 7)
            self.assertEqual(diff.call_count, 1)
        self.assertEqual([f['seq'] for f in (first, second, third)], [9, 2, 7])
        self.assertEqual(first['meta'], {'detail': gift['detail']})
        self.assertEqual(second['meta'], {'pk_detail': pk['pk_detail']})
        self.assertEqual(third['meta'], {'detail': None})
        self.assertEqual(first['order'], ['c', 'a', 'd'])
        self.assertEqual(first['removed'], ['b'])
        self.assertEqual(first['streamers'], [{'id': 'a', 'added': None, '__unset': ['stale']}, {'id': 'd'}])
        lagging = {'streamers': [{'id': 'x'}]}
        self.assertEqual(publisher.frame((lagging, blank), (new, blank), 13)['removed'], ['x'])

    def test_compact_drawer_avoids_duplicate_categories_without_changing_other_readers(self):
        row = {"id": "a", "gifts": [{"id": i} for i in range(120)]}
        full = {
            "streamer_id": "a", "gifts": row["gifts"], "points": [], "today_gifts": {},
            "top_senders": [{"quantity": 10}], "recent_gifts": [{"quantity": 2}],
            "gift_totals": {"quantity": 10, "top_senders": [{"quantity": 10}]},
        }
        monitor = Mock()
        monitor.view.return_value = {"streamers": [row]}
        database = Mock()
        database.today_detail.return_value = full
        publisher = StatePublisher(monitor, database)
        selection = Subscriptions().apply(json.dumps({
            "type": "detail_subscription", "streamer_id": "a", "compact": True, "include_senders": True,
        })).apply('{"type":"pk_subscription","streamer_id":"b"}')
        view, private = publisher.read(selection)
        self.assertEqual(view["streamers"], [row])
        self.assertEqual(private["detail"], {
            "streamer_id": "a", "gift_totals": {"quantity": 10},
            "top_senders": [{"quantity": 10}], "recent_gifts": [{"quantity": 2}],
        })
        old = publisher.read(Subscriptions(("a", True)))[1]["detail"]
        self.assertIs(old, full)
        self.assertEqual(old["gift_totals"]["top_senders"], old["top_senders"])
        self.assertEqual(len(old["gifts"]), 120)
        self.assertFalse(selection.apply('{"type":"detail_subscription","streamer_id":null}').compact_detail)

    def test_pk_detail_uses_the_frame_room_without_another_view_read(self):
        row = {'id': 'a', 'room_id': '42'}
        monitor = Mock()
        monitor.view.side_effect = [{'streamers': [row]}, AssertionError('second read')]
        database = Mock()
        publisher = StatePublisher(monitor, database)
        publisher.read(Subscriptions(('missing', True), 'a'))
        monitor.pk.snapshot.assert_called_once_with(row, '42', detail=True)
        database.today_detail.assert_not_called()
        self.assertEqual(monitor.view.call_count, 1)


class LocalSocket:
    def __init__(self, incremental=True):
        self.query_params = {'protocol': '2'} if incremental else {}
        self.messages = asyncio.Queue()
        self.frames = asyncio.Queue()

    async def command(self, data):
        acknowledged = asyncio.get_running_loop().create_future()
        await self.messages.put((data, acknowledged))
        await asyncio.wait_for(acknowledged, 3)

    async def receive(self):
        data, acknowledged = await self.messages.get()
        acknowledged.set_result(True)
        if data is None:
            return {'type': 'websocket.disconnect'}
        return {'type': 'websocket.receive', 'text': json.dumps(data)}

    async def send_json(self, frame):
        await self.frames.put(frame)

    async def next_frame(self):
        return await asyncio.wait_for(self.frames.get(), 3)


class SubscriptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_replaced_detail_never_publishes_or_consumes_a_sequence(self):
        entered = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        view = {'streamers': [{'id': 'a'}, {'id': 'b'}]}
        monitor = SimpleNamespace(view=lambda: view, pk_listeners=set())

        def read(identifier, include_senders):
            if identifier == 'a':
                loop.call_soon_threadsafe(entered.set)
                self.assertTrue(release.wait(5))
            return {'id': identifier, 'senders': include_senders}

        publisher = StatePublisher(monitor, SimpleNamespace(today_detail=read))
        socket = LocalSocket()
        task = asyncio.create_task(publisher.serve(socket))
        try:
            self.assertEqual((await socket.next_frame())['seq'], 1)
            await socket.command({'type': []})
            await socket.command({'type': 'detail_subscription', 'streamer_id': 'a', 'include_senders': True})
            await asyncio.wait_for(entered.wait(), 3)
            await socket.command({'type': 'detail_subscription', 'streamer_id': 'b'})
            release.set()
            frame = await socket.next_frame()
            self.assertEqual(frame['seq'], 2)
            self.assertEqual(frame['meta'], {'detail': {'id': 'b', 'senders': False}})
            self.assertEqual(frame['streamers'], [])
            await socket.command({'type': 'detail_subscription', 'streamer_id': None})
            self.assertEqual((await socket.next_frame())['meta'], {'detail': None})
        finally:
            release.set()
            await socket.command(None)
            await asyncio.wait_for(task, 3)
        self.assertFalse(monitor.pk_listeners)

    async def test_legacy_full_frame_and_pk_wake_cleanup(self):
        monitor = SimpleNamespace(view=lambda: {'streamers': []}, pk_listeners=set())
        socket = LocalSocket(incremental=False)
        publisher = StatePublisher(monitor, None)
        task = asyncio.create_task(publisher.serve(socket))
        first = await socket.next_frame()
        self.assertEqual(first, {'streamers': [], 'detail': None, 'pk_detail': None})
        await asyncio.to_thread(next(iter(monitor.pk_listeners)))
        self.assertEqual(await socket.next_frame(), first)
        await socket.command(None)
        await asyncio.wait_for(task, 3)
        self.assertFalse(monitor.pk_listeners)
