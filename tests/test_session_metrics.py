"""Native cumulative fields and persisted observed maxima, with no gift inference."""
from datetime import datetime, timedelta, timezone
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from live_monitor.collector import RoomWorker
from live_monitor.database import Database
from live_monitor.public_monitor import GuestConsumer, PublicRoom
from live_monitor.vendor.douyin_proto import Common, ControlMessage, LikeMessage, Message, RoomUserSeqMessage
from monitor_fixture import fixture_monitor, confirm, ROOM


def likes(total=None, count=1, room=801, guest=0):
    fields = dict(common=Common(room_id=room), count=count, linkmic_guest_uid=guest)
    if total is not None:
        fields['total'] = total
    payload = bytes(LikeMessage(**fields))
    if total == 0:
        # An explicitly present wire zero must be distinguished from omission.
        payload += b'\x18\x00'
    return Message(method='WebcastLikeMessage', payload=payload)


class RoomSignalAuditTests(unittest.TestCase):
    def test_online_and_control_use_same_admission_for_both_connectors(self):
        for source in ('guest_ws','gift_ws'):
            with self.subTest(source=source), fixture_monitor() as (monitor,key):
                confirm(monitor,key)
                room=monitor.public.row(key)
                if source=='guest_ws':
                    consumer=GuestConsumer(room,ROOM['room_id'])
                else:
                    consumer=RoomWorker(monitor,monitor.db.streamers()[0])
                    consumer.state['room_id']=ROOM['room_id']
                    consumer.message_socket=object()
                now=int(time.time())
                with patch('time.time',return_value=now-2):
                    consumer.opened()

                def frame(payload,method):
                    consumer.process(Message(method=method,payload=payload),ROOM,now-90)

                def online(count,stamp):
                    payload=bytes(RoomUserSeqMessage(common=Common(room_id=801,create_time=stamp),total=count))
                    if count==0:payload+=b'\x18\x00'
                    frame(payload,'WebcastRoomUserSeqMessage')

                with patch('time.time',return_value=now):
                    online(200,now)
                with patch('time.time',return_value=now+2):
                    online(9000,now-61)
                    online(7000,now-1)
                    for native,stamp in ((802,now+2),(801,now-1)):
                        frame(bytes(ControlMessage(common=Common(room_id=native,create_time=stamp),status=3)),'WebcastControlMessage')
                    self.assertEqual(room.state['online'],200)
                    self.assertEqual(monitor.live_status.snapshot(key)['stream_status'],'live')
                    self.assertEqual(room.traffic.previous[1],200)
                    room.flush_session()
                    self.assertEqual(monitor.db.session_metrics(key,'801')['monitored_online_peak'],200)
                    online(0,now+2)
                    self.assertEqual(room.state['online'],0)
                    frame(bytes(ControlMessage(common=Common(room_id=801,create_time=now+2),status=3)),'WebcastControlMessage')
                    self.assertEqual(monitor.live_status.snapshot(key)['stream_status'],'offline')

    def test_replaced_peer_cannot_change_online_or_disconnect_current_feed(self):
        with fixture_monitor(gift=False) as (monitor,key):
            confirm(monitor,key)
            room=monitor.public.row(key)
            retired=GuestConsumer(room,'801')
            retired.opened()
            replacement=GuestConsumer(room,'801')
            replacement.opened()
            retired.process(Message(method='WebcastRoomUserSeqMessage',payload=bytes(RoomUserSeqMessage(total=9000))),ROOM,0)
            retired.process(Message(method='WebcastControlMessage',payload=bytes(ControlMessage(status=3))),ROOM,0)
            room.break_traffic('801',source='guest_ws',connection=retired)
            replacement.process(Message(method='WebcastRoomUserSeqMessage',payload=bytes(RoomUserSeqMessage(total=200))),ROOM,0)
            self.assertEqual(room.state['online'],200)
            self.assertEqual(room.state['monitored_online_peak'],200)
            self.assertEqual(monitor.live_status.snapshot(key)['stream_status'],'live')


class SessionMetricTests(unittest.TestCase):
    def test_likes_are_native_cumulative_not_a_sum_and_absent_is_not_zero(self):
        with fixture_monitor(gift=False) as (monitor, key):
            confirm(monitor, key)
            row = monitor.public.row(key)
            row.process(likes(count=50), ROOM, 0)
            self.assertIsNone(row.state['session_likes'])
            row.process(likes(100, count=5), ROOM, 0)
            row.process(likes(count=999), ROOM, 0)
            row.process(likes(90, count=90), ROOM, 0)
            self.assertEqual(row.state['session_likes'], 100)
            row.process(likes(103, count=1), ROOM, 0)
            self.assertEqual(row.state['session_likes'], 103)
            row.adopt_room({**ROOM, 'room_id': '802'})
            self.assertIsNone(row.state['session_likes'])
            row.process(likes(0, room=802), {**ROOM, 'room_id': '802'}, 0)
            self.assertEqual(row.state['session_likes'], 0)

    def test_wrong_room_guest_target_and_oversized_counts_cannot_change_statistics(self):
        with fixture_monitor(gift=False) as (monitor, key):
            confirm(monitor, key)
            row = monitor.public.row(key)
            for event in [likes(500, room=802), likes(500, guest=999), likes(2**64-1)]:
                row.process(event, ROOM, 0)
            self.assertIsNone(row.state['session_likes'])
            row.process(Message(method='WebcastRoomUserSeqMessage', payload=bytes(RoomUserSeqMessage(common=Common(room_id=802), total=999))), ROOM, 0)
            self.assertIsNone(row.state['monitored_online_peak'])
            for count in [True, -1, 1.2, '300', 2**64-1]:
                row.online(count, 'guest_ws', '801')
            self.assertIsNone(row.state['monitored_online_peak'])

    def test_peak_retains_first_highest_sample_and_does_not_write_per_frame(self):
        with fixture_monitor(gift=False) as (monitor, key):
            confirm(monitor, key)
            row = monitor.public.row(key)
            sql = []
            monitor.db.connection.set_trace_callback(sql.append)
            with patch('time.time', return_value=100):
                row.online(50, 'guest_ws', '801')
            with patch('time.time', return_value=120):
                row.online(20, 'gift_ws', '801')
                row.online(50, 'gift_ws', '801')
                row.process(likes(300), ROOM, 0)
            monitor.db.connection.set_trace_callback(None)
            self.assertEqual(sql, [])
            self.assertEqual(row.state['monitored_online_peak'], 50)
            self.assertEqual(row.state['monitored_online_peak_at'], 100)
            monitor.sample()
            saved = monitor.db.session_metrics(key, '801')
            self.assertEqual(saved['monitored_online_peak'], 50)
            self.assertEqual(saved['session_likes'], 300)

    def test_same_scene_survives_midnight_restart_and_connection_source_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(directory)
            key = db.add_streamer(ROOM)
            manager = SimpleNamespace(db=db, cache_at=0)
            row = PublicRoom(manager, db.streamers()[0])
            row.adopt_room(ROOM)
            zone = timezone(timedelta(hours=8))
            local = datetime.now(zone).replace(hour=23, minute=59, second=59, microsecond=0)
            with patch('time.time', return_value=local.timestamp()):
                row.online(90, 'guest_ws', '801')
                row.process(likes(1000), ROOM, 0)
                db.snapshot(row.state)
            with patch('time.time', return_value=local.timestamp()+3):
                row.online(30, 'gift_ws', '801')
                row.process(likes(1002), ROOM, 0)
                db.snapshot(row.state)
            before = db.session_metrics(key, '801')
            self.assertEqual((before['monitored_online_peak'], before['session_likes']), (90, 1002))
            db.close()
            db = Database(directory)
            try:
                manager.db = db
                restored = PublicRoom(manager, db.streamers()[0])
                restored.adopt_room(ROOM)
                restored.online(40, 'guest_ws', '801')
                self.assertEqual(restored.state['monitored_online_peak'], 90)
                self.assertEqual(restored.state['session_likes'], 1002)
                restored.adopt_room({**ROOM, 'room_id': '802'})
                self.assertIsNone(restored.state['session_likes'])
                self.assertIsNone(restored.state['monitored_online_peak'])
                restored.online(0, 'guest_ws', '802')
                self.assertEqual(restored.state['monitored_online_peak'], 0)
                self.assertEqual(db.session_metrics(key, '801')['monitored_online_peak'], 90)
            finally:
                db.close()

    def test_pause_flushes_even_before_next_ten_second_sample(self):
        with fixture_monitor(gift=False) as (monitor, key):
            confirm(monitor, key)
            row = monitor.public.row(key)
            row.online(87, 'guest_ws', '801')
            row.process(likes(123), ROOM, 0)
            self.assertIsNone(monitor.db.session_metrics(key, '801')['session_likes'])
            monitor.set_enabled(key, False)
            saved = monitor.db.session_metrics(key, '801')
            self.assertEqual((saved['monitored_online_peak'], saved['session_likes']), (87, 123))
            monitor.set_enabled(key, True)
            confirm(monitor, key)
            restored = monitor.public.row(key)
            self.assertEqual(restored.state['monitored_online_peak'], 87)
            self.assertEqual(restored.state['session_likes'], 123)

    def test_gift_worker_forwards_only_verified_public_fields_to_existing_logical_room(self):
        with fixture_monitor() as (monitor, key):
            confirm(monitor, key)
            worker = RoomWorker(monitor, monitor.db.streamers()[0])
            worker.state.update(room_id='801', status='live')
            worker.message_socket=object()
            worker.opened()
            worker.process(likes(86014), ROOM, 0)
            worker.process(Message(method='WebcastRoomUserSeqMessage', payload=bytes(RoomUserSeqMessage(total=895))), ROOM, 0)
            row = monitor.public.row(key)
            self.assertEqual((row.state['session_likes'], row.state['monitored_online_peak']), (86014, 895))
            self.assertEqual(monitor.db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0], 0)
            worker.process(likes(99999, room=802), ROOM, 0)
            self.assertEqual(row.state['session_likes'], 86014)

    def test_old_five_column_session_migration_preserves_original_values_and_unknowns(self):
        with tempfile.TemporaryDirectory() as directory:
            original = ('801', 'old-id', 10., 20., None)
            with closing(sqlite3.connect(Path(directory)/'monitor.db')) as connection, connection:
                connection.execute('CREATE TABLE sessions(room_id TEXT PRIMARY KEY,streamer_id TEXT,monitor_started_at REAL,last_seen REAL,ended_at REAL)')
                connection.execute('INSERT INTO sessions VALUES(?,?,?,?,?)', original)
            # Keep this synthetic old row inside the retention window.
            with patch('live_monitor.database.retention_cutoff', return_value=0):
                db = Database(directory)
            try:
                saved = tuple(db.connection.execute('SELECT * FROM sessions').fetchone())
                self.assertEqual(saved[:5], original)
                self.assertEqual(saved[5:], (None, None, None, None))
                db.open_session('old-id', '801')
                self.assertEqual(db.connection.execute('SELECT monitor_started_at FROM sessions').fetchone()[0], 10.)
            finally:
                db.close()

    def test_failed_snapshot_batch_rolls_back_metrics_with_original_samples(self):
        with fixture_monitor(gift=False) as (monitor, key):
            confirm(monitor, key)
            row = monitor.public.row(key)
            row.online(55, 'guest_ws', '801')
            row.process(likes(200), ROOM, 0)
            with self.assertRaises(KeyError):
                monitor.db.snapshot_many([row.state, {'room_id': '801'}])
            self.assertIsNone(monitor.db.session_metrics(key, '801')['session_likes'])
            self.assertEqual(monitor.db.connection.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
