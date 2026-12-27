"""Read path invariants for the local monitor drawer and public interaction boards."""

import time
import unittest
from unittest.mock import patch

from live_monitor.chat_board import ChatBoard
from live_monitor.entry_board import EntryBoard
from live_monitor.profile_board import ProfileBoard
from live_monitor.reporting import day_key, day_start
from live_monitor.audience import minute_at
from live_monitor.sampling import _workbench
from monitor_fixture import ROOM, confirm, fixture_monitor
from test_profile_board import native_user


class PanelReadTests(unittest.TestCase):
    def test_panel_projects_open_metrics_once_across_flush_and_retry(self):
        with fixture_monitor(gift=False) as (monitor, key):
            confirm(monitor, key)
            room = monitor.public.row(key)
            at = minute_at(time.time()) + 40
            row = dict(ROOM, stream_status="live")
            samples = [(room, row)]

            def read():
                _workbench(monitor, [row], samples, at + 75)
                return monitor.workbench_data[1][("900", "801")]

            def check():
                data = read()
                self.assertEqual(data["chat_count"], 5)
                self.assertEqual(data["entry_count"], 2)
                self.assertEqual(data["share_events"], 1)
                self.assertEqual(data["club_upgrades"], 1)
                self.assertIsNone(data["follow_events"])
                self.assertIsNone(data["club_joins"])
                self.assertEqual(data["monitor_seconds"], 40)
                self.assertEqual(data["online_seconds"], 40)
                self.assertAlmostEqual(data["average_online"], 62.5)
                self.assertNotIn("online_weighted", data)

            traffic = room.traffic
            for offset, value in [(0, 100), (10, 150), (20, 0), (40, 777)]:
                traffic.observe(value, at + offset, "guest_ws")
                traffic.observe_packet(at + offset, "guest_ws")
            traffic.disconnect()
            traffic.observe(950, at + 75, "gift_ws")
            traffic.observe_packet(at + 75, "gift_ws")
            traffic.add(at + 5, "chat_count", 2)
            traffic.add(at + 32, "chat_count", 3)
            traffic.add(at + 75, "entry_count", 2)
            traffic.add(at + 75, "share_events")
            traffic.add(at, "club_upgrades")
            check()
            check()
            # The first minute has left the room but has not reached SQLite yet.
            with patch.object(monitor.db, "save_audience", side_effect=OSError("busy")):
                with self.assertRaises(OSError):
                    monitor.public.save_traffic(samples, at + 80)
            self.assertTrue(monitor.public.pending_batches)
            check()
            monitor.public.save_traffic(samples, at + 80)
            check()
            monitor.public.save_traffic(samples, at + 210)
            check()
            self.assertFalse(room.traffic.minutes)
            self.assertFalse(monitor.public.pending_batches)
            samples[0] = (room, dict(row, room_id="802"))
            _workbench(monitor, [row], samples, at + 211)
            self.assertNotIn(("900", "801"), monitor.workbench_data[1])

    def test_panel_open_zero_online_and_unobserved_events_stay_distinct(self):
        with fixture_monitor(gift=False) as (monitor, key):
            confirm(monitor, key)
            room = monitor.public.row(key)
            row = dict(ROOM, stream_status="live")
            at = time.time()
            for offset in (0, 10):
                room.traffic.observe(0, at + offset, "guest_ws")
                _workbench(monitor, [row], [(room, row)], at + offset)
                data = monitor.workbench_data[1][("900", "801")]
                self.assertEqual(data["average_online"], 0 if offset else None)
                self.assertIsNone(data["chat_count"])
                self.assertIsNone(data["entry_count"])

    def setUp(self):
        monitor, self.key = self.enterContext(fixture_monitor(gift=False))
        self.db = monitor.db
        self.row = self.db.streamers()[0]
        self.chat = ChatBoard(self.db)
        self.entry = EntryBoard(self.db)
        self.profile = ProfileBoard(self.db)
        self.chat.configure(self.key, True)
        self.entry.configure(self.key, True)
        self.profile.sync_enabled(self.entry.enabled)
        self.now = int(day_start(day_key(time.time()))) - 3600
        self.scope = dict(
            start_day=day_key(self.now - 86400), end_day=day_key(self.now)
        )
        self.a = native_user(7134567890000000001, "同名", "dy_a")
        self.b = native_user(7134567890000000002, "同名", "dy_b")

    def test_paged_frequency_pending_rooms_and_zero_known_speakers(self):
        def put(i, text, owner, saved=False):
            self.chat.observe(
                self.row,
                "801" if saved else "802",
                text,
                i,
                self.now - (86400 if saved else 0),
                owner,
            )

        put(1, "关键词", self.a, True)
        put(2, "关键词", self.a, True)
        put(3, "关键词", self.b, True)
        put(4, "仅匿名", None, True)
        self.chat.flush()
        put(5, "关键词", self.a)
        put(6, "关键词", None)
        put(7, "另一条", self.b)
        for i in range(8, 61):
            put(i, f"文本{i}", None)

        def check():
            data = self.chat.read(self.key, view="frequency", **self.scope)
            self.assertEqual(
                (
                    data["total"],
                    data["matches"],
                    data["participants"],
                    data["returning"],
                    data["rooms"],
                ),
                (60, 56, 2, 2, 2),
            )
            self.assertEqual(data["unidentified"], 55)
            self.assertEqual(
                len(
                    self.chat.read(self.key, page=2, view="frequency", **self.scope)[
                        "items"
                    ]
                ),
                6,
            )
            word = data["items"][0]
            self.assertEqual(
                (word["text"], word["people"], word["count"], word["top_count"]),
                ("关键词", 2, 5, 3),
            )
            only = self.chat.read(
                self.key, view="frequency", query="关键词", **self.scope
            )
            self.assertEqual(
                (only["total"], only["returning"], only["unidentified"]), (5, 1, 1)
            )
            anonymous = self.chat.read(
                self.key, view="frequency", query="仅匿名", **self.scope
            )
            self.assertEqual(anonymous["participants"], 0)
            self.assertIsNone(anonymous["items"][0]["top_count"])
            empty = self.chat.read(self.key, view="frequency", query="%", **self.scope)
            self.assertEqual(
                (empty["total"], empty["participants"], empty["rooms"]), (0, 0, 0)
            )
            by_user = self.chat.read(self.key, view="speakers", **self.scope)
            self.assertEqual(
                (by_user["repeat_speakers"], by_user["top_ten_messages"]), (2, 5)
            )
            return data["items"]

        before = check()
        self.chat.flush()
        self.assertEqual(before, check())

    def test_latest_room_is_independent_of_searched_speaker(self):
        self.chat.observe(self.row, "801", "旧记录", 1, self.now, self.a)
        self.chat.flush()
        self.chat.observe(self.row, "802", "新场次", 2, self.now + 1, self.b)
        uid = str(self.a.id)
        opts = dict(view="lookup", speaker_id=uid)
        now = self.chat.read(self.key, **opts)
        self.assertEqual((now["room_id"], now["total"]), ("802", 0))
        self.assertEqual(self.chat.read(self.key, "801", **opts)["total"], 1)
        self.chat.observe(self.row, "802", "新发言", 3, self.now + 2, self.a)
        new = self.chat.read(self.key, **opts)
        self.assertEqual(new["total"], 1)
        self.assertEqual(new["items"][0]["text"], "新发言")

    def test_frequency_uses_actual_pairs_and_small_page_cache(self):
        for mid in range(1, 301):
            self.chat.observe(
                self.row, "801", f"正文{mid}", mid, self.now, native_user(mid, "甲")
            )
        self.chat.flush()
        sql = []
        self.db.readers.trace_callback = sql.append
        first = self.chat.read(self.key, "801", view="frequency")
        self.assertEqual(len(first["items"]), 50)
        self.assertTrue(any("CROSS JOIN chat_speakers" in stmt for stmt in sql))
        sql.clear()
        again = self.chat.read(self.key, "801", view="frequency")
        self.assertEqual(first, again)
        self.assertFalse(any("chat_speakers" in stmt for stmt in sql))
        self.chat.observe(self.row, "801", "正文1", 400, self.now + 1, self.a)
        changed = self.chat.read(self.key, "801", view="frequency")
        self.assertEqual((changed["total"], changed["items"][0]["count"]), (301, 2))
        self.chat.configure(self.key, False)
        self.assertFalse(self.chat.read(self.key, "801", view="frequency")["enabled"])
        with patch(
            "live_monitor.chat_board.time.time", return_value=self.now + 8 * 86400
        ):
            self.assertEqual(
                self.chat.read(self.key, "801", view="frequency")["total"], 0
            )

    def test_entry_bodies_opt_in_and_export(self):
        self.entry.observe(self.row, "801", 1, self.now, self.a)
        self.chat.observe(self.row, "801", "最近一句", 1, self.now, self.a)
        self.chat.flush()
        with patch(
            "live_monitor.entry_board.recent_bodies",
            side_effect=AssertionError("unneeded text query"),
        ):
            self.assertIsNone(
                self.entry.read(self.key, "801", include_bodies=False)["items"][0][
                    "body"
                ]
            )
        self.assertEqual(
            self.entry.read(self.key, "801")["items"][0]["body"], "最近一句"
        )
        out = self.entry.read(
            self.key, "801", include_bodies=False, export=lambda rows: rows
        )
        self.assertEqual(out[0]["body"], "最近一句")

    def test_profile_page_groups_before_limit_and_uses_latest_identity(self):
        observe = self.profile.observe
        old = native_user(9, "原名", "a")
        new = native_user(9, "最新", "b")
        for i in range(60):
            observe(
                self.row,
                "801",
                i + 1,
                self.now - 86400 + i,
                old,
                events=[("chat", str(i))],
            )
        self.profile.flush()
        observe(
            self.row, "802", 91, self.now, new, events=[("chat", "59"), ("entry", "")]
        )
        observe(self.row, "802", 92, self.now + 1, self.b, events=[("chat", "59")])
        for _ in range(2):
            params = {**self.scope, "view": "events", "kind": "chat"}
            one = self.profile.read(self.key, **params)
            two = self.profile.read(self.key, page=2, **params)
            self.assertEqual((one["matches"], one["event_people"]), (61, 2))
            self.assertEqual(
                (one["items"][0]["nickname"], one["items"][0]["times"]), ("最新", 2)
            )
            full = self.profile.read(self.key, export=lambda rows, view: rows, **params)
            self.assertEqual(one["items"] + two["items"], full)
            person = self.profile.read(self.key, **self.scope)["items"][0]
            self.assertEqual(person["display_id"], "b")
            self.assertEqual(person["actions"], {"chat": 61, "entry": 1})
            self.profile.flush()

    def test_profile_search_preserves_counts_after_rename_and_filters_only_latest_label(
        self,
    ):
        old = native_user(321, "旧昵称", "dy_1")
        new = native_user(321, "阿ß", "dy_2")
        self.profile.observe(
            self.row, "801", 1, self.now - 86400, old, events=[("chat", "Code 001")]
        )
        self.profile.flush()
        self.profile.observe(
            self.row, "802", 2, self.now, new, events=[("chat", "Code 001")]
        )
        self.profile.observe(
            self.row, "802", 3, self.now + 1, self.b, events=[("share", "")]
        )
        for _ in range(2):
            for query in ["阿ss", "弹幕", "001", "cOdE", "chat"]:
                data = self.profile.read(
                    self.key, view="events", query=query, **self.scope
                )
                self.assertEqual(
                    [("阿ß", 2)], [(r["nickname"], r["times"]) for r in data["items"]]
                )
            self.assertFalse(
                self.profile.read(
                    self.key, view="events", query="旧昵称", **self.scope
                )["items"]
            )
            self.assertEqual(
                1,
                self.profile.read(
                    self.key, view="events", query="旧昵称", room_id="801"
                )["matches"],
            )
            self.assertEqual(
                0,
                self.profile.read(
                    self.key, view="people", query="无记录", **self.scope
                )["event_rows"],
            )
            person = self.profile.read(
                self.key, view="people", query="dy_2", **self.scope
            )
            self.assertEqual((person["event_rows"], person["event_people"]), (1, 1))
            self.assertEqual(person["items"][0]["actions"], {"chat": 2})
            self.profile.flush()

    def test_trend_bucket_remembers_supporter_hole_even_when_last_sample_is_valid(self):
        start = int(time.time() // 3600 - 1) * 3600
        with self.db.connection:
            self.db.connection.executemany(
                "INSERT INTO snapshots(streamer_id,room_id,at,hour_start,online,popularity,supporters) VALUES (?,?,?,?,?,?,?)",
                [
                    (self.key, "801", start + i, start, 100, 900 + i, n)
                    for i, n in [
                        (20, 0),
                        (30, None),
                        (40, 100),
                        (50, 101),
                        (60, 104),
                        (100, 112),
                    ]
                ],
            )
        with patch("live_monitor.trends.time.time", return_value=start + 110):
            points = self.db.trends([self.key], 1)["series"][0]["points"]
        self.assertEqual([p["supporters"] for p in points], [0, 101, 104, 112])
        self.assertEqual([p["gap_supporters"] for p in points], [0, 1, 0, 1])
        self.assertEqual([p["gap_popularity"] for p in points], [0, 0, 0, 1])

    def test_aggregate_cache_reuses_only_same_scope_and_revision(self):
        for i, (user, kind) in enumerate(
            [(self.a, "chat"), (self.b, "chat"), (self.a, "entry")]
        ):
            self.profile.observe(
                self.row, "801", i + 1, self.now + i, user, events=[(kind, str(i))]
            )
        self.profile.flush()
        initial = self.profile.read(self.key, "801")
        self.assertEqual((3, 2), (initial["event_rows"], initial["event_people"]))
        with patch(
            "live_monitor.profile_board._event_summary",
            side_effect=AssertionError("repeat"),
        ):
            subset = self.profile.read(self.key, "801", view="events", kind="entry")
            self.assertEqual((1, 1), (subset["event_rows"], subset["event_people"]))
            everything = self.profile.read(self.key, "801", view="events")
            self.assertEqual(everything["matches"], 3)
            self.assertEqual(subset["kinds"], initial["kinds"])
        self.assertEqual(
            self.profile.read(self.key, "802", view="events")["matches"], 0
        )
        self.profile.observe(
            self.row, "801", 5, self.now + 5, self.b, events=[("entry", "new")]
        )
        self.assertEqual(
            self.profile.read(self.key, "801", view="events", kind="entry")["matches"],
            2,
        )
        self.assertEqual(
            self.profile.read(self.key, "801", view="events", query="new")["matches"], 1
        )
        self.assertEqual(
            self.profile.read(self.key, "801", view="events")["matches"], 4
        )
