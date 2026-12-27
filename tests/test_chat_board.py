"""Public text frequency, delivery identity, retention and batch replay."""

from types import SimpleNamespace
import json
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

from live_monitor.chat_board import ChatBoard
from live_monitor.collector import RoomWorker
from live_monitor.database import retention_cutoff
from live_monitor.vendor.douyin_proto import ChatMessage, Common, Message, User
from monitor_fixture import ROOM, confirm, fixture_monitor


def chat(mid, text, rid=801, ts=0, **options):
    m = ChatMessage(
        common=Common(msg_id=mid, room_id=rid, create_time=ts),
        content=text,
        user=User(id=7777, nick_name="only on speaker page"),
        **options,
    )
    return Message(method="WebcastChatMessage", payload=bytes(m), msg_id=mid)


class ChatTests(unittest.TestCase):
    def test_public_and_gift_share_one_room_and_native_ids(self):
        with fixture_monitor(gift=False) as (m, key):
            b = m.chat_board = ChatBoard(m.db)
            confirm(m, key)
            row = m.public.row(key)
            guest = object()
            row.break_traffic("801", True, source="guest_ws", connection=guest)

            def send(event):
                row.process(event, ROOM, 0, guest)

            send(chat(1, "disabled"))
            self.assertEqual(b.read(key)["total"], 0)
            b.configure(key, True)
            send(chat(2, " 666  "))
            send(chat(2, "666"))
            send(chat(3, "666"))
            send(chat(4, "666!"))
            send(chat(5, "审核", send_review=True))
            send(chat(6, "仅本人", visible_to_sender=True))
            send(chat(7, "内部", from_intercom=True))
            send(chat(8, "   "))
            send(chat(9, "其他房间", rid=803))
            send(chat(10, "过期", ts=int(time.time()) - 90))
            send(chat(0, "缺编号"))
            login = object()
            row.break_traffic("801", True, source="gift_ws", connection=login)
            send(chat(11, "旧连接"))
            worker = SimpleNamespace(
                manager=m,
                streamer=m.db.streamers()[0],
                state={"room_id": "801"},
                stop_event=threading.Event(),
                lock=threading.RLock(),
                message_socket=login,
                reconnect=threading.Event(),
            )
            for i in [3, 12]:
                RoomWorker.process(worker, chat(i, "666"), ROOM, 0)
            b.configure(key, False)
            RoomWorker.process(worker, chat(13, "closed"), ROOM, 0)
            data = b.read(key)
            self.assertEqual((data["total"], data["distinct_count"]), (4, 2))
            self.assertEqual(
                [(x["text"], x["count"]) for x in data["items"]],
                [("666", 3), ("666!", 1)],
            )
            self.assertNotIn("only on speaker page", json.dumps(data))
            speakers = b.read(key, "801", speakers_for="666")
            self.assertEqual(
                [(x["id"], x["nickname"], x["count"]) for x in speakers["items"]],
                [("7777", "only on speaker page", 3)],
            )
            self.assertEqual(
                m.db.connection.execute("select count(*) from gifts").fetchone()[0], 0
            )
            self.assertFalse(m.db.streamers()[0]["gift_enabled"])

    def test_pending_committed_and_reopened_counts_are_identical(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            now = time.time()
            s = m.db.streamers()[0]
            for i in range(1, 62):
                b.observe(s, "801", f"文字{i:03}", i, now)
            self.assertEqual(len(b.read(key, page=2)["items"]), 11)
            b.flush()
            b.observe(s, "801", "文字051", 70, now)
            b.observe(s, "801", "文字051", 71, now)
            b.observe(s, "801", "文字042", 72, now)
            b.observe(s, "802", "新的场次", 73, now + 1)
            older = b.read(key, "801")
            self.assertEqual((older["total"], older["items"][0]["count"]), (64, 3))
            self.assertEqual(b.read(key, "801", "字05")["matches"], 10)
            self.assertEqual(b.read(key, "801", "%")["items"], [])
            b.flush()
            b.flush()
            restored = ChatBoard(m.db)
            self.assertTrue(restored.flags(s)["chat_enabled"])
            restored.observe(s, "802", "新的场次", 73, now + 2)
            self.assertEqual(restored.read(key)["total"], 1)
            self.assertEqual(restored.read(key, "801")["items"], older["items"])
            self.assertEqual(restored.read(key, "803")["total"], 0)
            self.assertEqual(
                m.db.connection.execute("select count(*) from chat_counts").fetchone()[
                    0
                ],
                62,
            )

    def test_room_day_and_anchor_isolation(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            other = m.db.add_streamer(dict(ROOM, anchor_id="901", web_rid="100002"))
            a, d = m.db.streamers()
            b.configure(key, True)
            b.configure(other, True)
            boundary = retention_cutoff()
            for i in [1, 2, 3]:
                b.observe(a, "801", "好", i, boundary + i - 2)
            b.observe(d, "804", "另一个", 1, time.time())
            b.flush()
            m.db.prune()
            self.assertEqual(b.read(key)["total"], 2)
            self.assertEqual(b.read(other)["total"], 1)
            self.assertEqual(b.read(key, "804")["total"], 0)
            self.assertEqual(
                m.db.connection.execute(
                    "SELECT sum(times) FROM chat_counts"
                ).fetchone()[0],
                3,
            )
            b.observe(dict(a, anchor_id="changed"), "805", "错主播", 87, time.time())
            self.assertEqual(b.read(key, "805")["total"], 0)
            m.db.remove_streamer(key)
            with self.assertRaises(ValueError):
                b.read(key)

    def test_failed_flush_is_retryable_without_double_count(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            t = time.time()
            s = m.db.streamers()[0]
            b.observe(s, "801", "🙂", 12, t)
            m.db.connection.execute(
                "CREATE TRIGGER simulate_failure BEFORE INSERT ON chat_windows BEGIN SELECT RAISE(ABORT,'test'); END"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                b.flush()
            self.assertEqual(b.read(key)["total"], 1)
            m.db.connection.execute("DROP TRIGGER simulate_failure")
            b.observe(s, "801", "🙂", 13, t)
            b.flush()
            self.assertEqual(b.read(key)["items"][0]["count"], 2)

    def test_multi_day_room_merges_text_and_expires_only_old_part(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            first = retention_cutoff() + 3600
            b.observe(s, "801", "加油", 1, first)
            b.flush()
            b.observe(s, "801", "加油", 2, first + 86400)
            b.observe(s, "801", "加 油", 3, first + 86401)
            self.assertEqual(b.read(key)["items"][0]["count"], 2)
            b.flush()
            with patch("time.time", return_value=time.time() + 86400):
                m.db.prune()
                self.assertEqual(b.read(key)["total"], 2)
                self.assertEqual(b.read(key)["distinct_count"], 2)

    def test_distinguish_same_name_missing_id_and_cross_midnight(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            uid = 7777777777777777777
            b.observe(s, "801", "好", 1, t - 1, User(id=uid, nick_name="old"))
            b.observe(s, "801", "好", 2, t - 1, User(id=22, nick_name="hi"))
            b.flush()
            b.observe(s, "801", "好", 3, t, User(id_str=str(uid), nick_name="hi"))
            b.observe(s, "801", "好", 4, t, User(id=22, id_str="33", nick_name="hi"))
            b.observe(s, "801", "好", 5, t, User(nick_name="hi"))
            b.observe(s, "801", "好吧", 6, t, User(id=22, nick_name="hi"))
            p = b.read(key, "801", speakers_for="好")
            self.assertEqual((p["total"], p["matches"], p["unidentified"]), (5, 2, 2))
            self.assertEqual(
                [(x["id"], x["nickname"], x["count"]) for x in p["items"]],
                [(str(uid), "hi", 2), ("22", "hi", 1)],
            )
            b.flush()
            self.assertEqual(ChatBoard(m.db).read(key, "801", speakers_for="好"), p)
            self.assertEqual(b.read(key, "802", speakers_for="好")["total"], 0)
            with patch("time.time", return_value=time.time() + 86400):
                m.db.prune()
                self.assertEqual(b.read(key, "801", speakers_for="好")["total"], 3)
                self.assertEqual(
                    m.db.connection.execute(
                        "SELECT SUM(times) FROM chat_speakers"
                    ).fetchone()[0],
                    4,
                )

    def test_compact_references_full_id_and_speaker_paging(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            now = time.time()
            for i in range(1, 61):
                u = User(id=i, nick_name="同名")
                b.observe(s, "801", "同文", i, now, u)
                b.observe(s, "801", "内容二", 100 + i, now, u)
            b.observe(s, "801", "同文", 2**64 - 1, now, u)
            b.flush()
            b = ChatBoard(m.db)
            b.observe(s, "801", "同文", 2**64 - 1, now + 2, u)
            p = b.read(key, "801", speakers_for="同文")
            self.assertEqual(
                (p["total"], p["matches"], p["items"][0]["count"]), (61, 60, 2)
            )
            self.assertEqual(
                len(b.read(key, "801", speakers_for="同文", page=2)["items"]), 10
            )
            for table, count in [
                ("chat_windows", 1),
                ("chat_people", 60),
                ("chat_counts", 2),
                ("chat_speakers", 120),
            ]:
                self.assertEqual(
                    m.db.connection.execute(f"select count(*) from {table}").fetchone()[
                        0
                    ],
                    count,
                )
            m.db.prune(now + 86400 * 8)
            for table in (
                "chat_windows",
                "chat_counts",
                "chat_people",
                "chat_speakers",
                "chat_replay",
            ):
                self.assertEqual(
                    m.db.connection.execute(f"select count(*) from {table}").fetchone()[
                        0
                    ],
                    0,
                )

    def test_calendar_range_combines_sessions_and_ids_across_midnight(self):
        from live_monitor.reporting import day_key

        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400 * 4
            a, d = day_key(t - 1), day_key(t)

            def put(i, r, at, uid, nick="小明", text="666"):
                b.observe(s, str(r), text, i, at, User(id=uid, nick_name=nick))

            put(1, 800, t - 86401, 1)
            put(2, 801, t - 2, 11)
            put(3, 802, t - 1, 11)
            put(4, 802, t, 11, "新昵称")
            put(5, 803, t + 2, 22)
            put(6, 802, t + 3, 33, text="晚安")
            b.flush()
            put(7, 803, t + 5, 11, "新昵称")
            put(8, 804, t + 86400, 11)
            put(9, 803, t + 4, 0)
            for saved in [False, True]:
                reader = b
                if saved:
                    b.flush()
                    reader = ChatBoard(m.db)
                r = reader.read(key, start_day=a, end_day=d)
                self.assertEqual([i["count"] for i in r["items"]], [6, 1])
                self.assertEqual(len(r["sessions"]), 3)
                self.assertEqual(reader.read(key, start_day=a, end_day=a)["total"], 2)
                self.assertEqual(reader.read(key, start_day=d, end_day=d)["total"], 5)
                self.assertEqual(reader.read(key, "802")["total"], 3)
                x = reader.read(key, start_day=a, end_day=d, speakers_for="666")
                self.assertEqual(
                    (x["matches"], x["unidentified"], x["total"]), (2, 1, 6)
                )
                self.assertEqual(
                    [(i["id"], i["nickname"], i["count"]) for i in x["items"]],
                    [("11", "新昵称", 4), ("22", "小明", 1)],
                )
            for params in [
                dict(start_day=d, end_day=a),
                dict(start_day=a),
                dict(start_day=a, end_day=d, room_id="802"),
                dict(start_day="2000-01-01", end_day=d),
            ]:
                with self.assertRaises(ValueError):
                    b.read(key, **params)
