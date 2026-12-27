"""Public room timing with a PC behind the native WebSocket clocks."""

import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from live_monitor.collector import RoomWorker
from live_monitor.message_api import FeedClock
from live_monitor.public_monitor import GuestConsumer
from live_monitor.vendor.douyin_proto import (
    Common,
    ControlMessage,
    HeadersList,
    Message,
    PushFrame,
    Response,
    RoomUserSeqMessage,
)
from monitor_fixture import ROOM, confirm, fixture_monitor


class FeedClockTests(TestCase):
    def test_two_distinct_frames_required_and_no_replay_advancement(self):
        clock = FeedClock()
        now = 1797428430
        for t, offset, inner in [
            (0, 7, 7),
            (0, 7, 7),
            (1, 7, 3),
            (2, 31, 31),
            (3, -7, -7),
            (4, 1, 1),
        ]:
            clock.sample(
                str((now + t + offset) * 1000), (now + t + inner) * 1000, now + t
            )
            self.assertEqual(clock.offset, 0)
        clock.sample(str((now + 60 + 7) * 1000), (now + 60 + 7) * 1000, now + 60)
        self.assertEqual(clock.offset, 0)
        clock.sample(str((now + 61 + 7) * 1000), (now + 61 + 7) * 1000, now + 61)
        self.assertEqual(clock.offset, 7)
        for header in (None, "", "9" * 140, "x" * 13):
            clock.sample(header, 0, now)
            self.assertEqual(clock.offset, 0)

    def test_both_connectors_project_online_preserving_time_and_identity_checks(self):
        for gift in (False, True):
            with self.subTest(gift=gift), fixture_monitor(gift=gift) as (monitor, key):
                confirm(monitor, key)
                row = monitor.public.row(key)
                if gift:
                    peer = RoomWorker(monitor, monitor.db.streamers()[0])
                    peer.state["room_id"] = "801"
                    peer.message_socket = SimpleNamespace(feed_clock=FeedClock())
                else:
                    peer = GuestConsumer(row, "801")
                now = int(time.time())
                with patch("time.time", return_value=now):
                    peer.opened()

                def packet(second, native, count, room=801, end=False):
                    wall = now + second
                    stamp = wall * 1000 + 7500
                    common = Common(room_id=room, create_time=now * 1000 + native)
                    payload = (
                        ControlMessage(common=common, status=3)
                        if end
                        else RoomUserSeqMessage(common=common, total=count)
                    )
                    msg = Message(
                        method="WebcastControlMessage"
                        if end
                        else "WebcastRoomUserSeqMessage",
                        payload=bytes(payload),
                    )
                    frame = PushFrame(
                        payload=bytes(Response(messages_list=[msg], now=stamp - 25)),
                        headers_list=[HeadersList(key="im-now", value=str(stamp))],
                    )
                    with patch("time.time", return_value=wall):
                        self.assertIsNotNone(peer.consume(frame, ROOM, now))

                packet(1, 7500, 99999)
                self.assertIsNone(row.state["online"])
                packet(3, 7000, 90000)
                self.assertIsNone(row.state["online"])  # native time precedes opening
                packet(5, 11000, 13826)
                self.assertEqual(row.state["online_at"], now + 3.5)
                packet(6, 10900, 50000)
                packet(7, 17500, 60000)
                packet(8, 14000, 70000, 802)
                packet(9, 15000, 0, 802, True)
                packet(10, 10900, 0, end=True)
                packet(45, 15000, 80000)
                self.assertEqual(row.state["online"], 13826)
                self.assertEqual(row.state["monitored_online_peak"], 13826)
                with patch("time.time", return_value=now + 46):
                    self.assertEqual(
                        monitor.live_status.snapshot(key)["stream_status"], "live"
                    )
                    packet(46, 52000, 0, end=True)
                    self.assertEqual(
                        monitor.live_status.snapshot(key)["stream_status"], "offline"
                    )
