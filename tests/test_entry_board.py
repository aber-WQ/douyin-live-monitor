"""Opt-in entry board: additive schema, latest-observation profiles, distribution and export."""
import csv
import io
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from live_monitor.app import create_app
from live_monitor.database import retention_cutoff
from live_monitor.entry_board import EntryBoard, WEALTH_BUCKETS, initialize, prune
from live_monitor.entry_export import write_rows
from live_monitor.public_monitor import ObservedEntry
from live_monitor.reporting import day_key
from live_monitor.vendor.douyin_proto import FansClub, FansClubData, PayGrade, User
from monitor_fixture import ROOM, fixture_monitor

ANCHOR = int(ROOM["anchor_id"])


def native_user(uid, name, display, club_level=0, status=0, wealth=0, owner=ANCHOR):
    return User(
        id=uid, nick_name=name, display_id=display,
        fans_club=FansClub(data=FansClubData(
            level=club_level, user_fans_club_status=status, anchor_id=owner)),
        pay_grade=PayGrade(level=wealth),
    )


def core(data):
    return {k: data[k] for k in ("total", "people", "club", "states", "wealth")}


class EntrySchemaTests(unittest.TestCase):
    def test_additive_migration_keeps_old_rows_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            c = sqlite3.connect(folder + "/old.db")
            c.executescript("""
                CREATE TABLE entry_windows(id INTEGER PRIMARY KEY,anchor_id TEXT NOT NULL,
                  room_id TEXT NOT NULL,day TEXT NOT NULL,first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,
                  UNIQUE(anchor_id,room_id,day));
                CREATE TABLE entry_people(id INTEGER PRIMARY KEY,window_id INTEGER NOT NULL,
                  speaker_id TEXT NOT NULL,nickname TEXT NOT NULL,times INTEGER NOT NULL,
                  first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,UNIQUE(window_id,speaker_id));
                INSERT INTO entry_people VALUES(1,1,'777','旧昵称',3,100,200);
            """)
            initialize(c)
            columns = {row[1] for row in c.execute("PRAGMA table_info(entry_people)")}
            for field in ("display_id", "club_level", "club_state", "wealth_level"):
                self.assertIn(field, columns)
            self.assertEqual(tuple(c.execute("SELECT * FROM entry_people").fetchone()),
                             (1, 1, "777", "旧昵称", 3, 100, 200, None, None, None, None))
            initialize(c)  # idempotent
            c.close()

    def test_prune_removes_old_windows_and_people(self):
        with fixture_monitor(gift=False) as (m, key):
            b = EntryBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            b.observe(s, "801", 1, t, native_user(11, "甲", "dy.a", 7, 1, 12))
            b.flush()
            self.assertEqual(m.db.connection.execute("SELECT count(*) FROM entry_people").fetchone()[0], 1)
            prune(m.db.connection, time.time() + 9 * 86400)
            self.assertEqual(m.db.connection.execute("SELECT count(*) FROM entry_people").fetchone()[0], 0)
            self.assertEqual(m.db.connection.execute("SELECT count(*) FROM entry_windows").fetchone()[0], 0)

    def test_member_message_user_field_numbers(self):
        from pathlib import Path
        path = (Path(__file__).resolve().parents[1] / "research" / "douyin-live-proto"
                / "sampled_payload" / "MemberMessage.bin")
        if not path.exists():
            self.skipTest("研究样本未随工作区提供")
        message = ObservedEntry().parse(path.read_bytes())
        self.assertEqual(message.action, 1)
        self.assertTrue(message.user.id or message.user.id_str)
        self.assertTrue(message.user.display_id)
        self.assertIsNotNone(message.user.fans_club)
        self.assertIsNotNone(message.user.pay_grade)


class EntryBoardTests(unittest.TestCase):
    def test_pending_and_committed_are_identical(self):
        with fixture_monitor(gift=False) as (m, key):
            b = EntryBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            users = [
                native_user(11, "点亮", "dy.lit", 7, 1, 12),
                native_user(22, "未点亮", "dy.dim", 4, 2, 30),
                native_user(33, "未加入", "dy.none"),
                native_user(44, "错主播", "dy.other", 5, 1, 9, 999),
            ]
            for i, user in enumerate(users, 1):
                b.observe(s, "801", i, t, user)
            pending = b.read(key, "801")
            b.flush()
            saved = EntryBoard(m.db).read(key, "801")
            self.assertEqual(core(pending), core(saved))
            self.assertEqual(pending["items"], saved["items"])
            self.assertEqual(saved["people"], 4)
            self.assertEqual(saved["total"], 4)
            self.assertEqual(saved["states"], {"lit": 1, "unlit": 1, "none": 1, "unknown": 1})
            by_id = {x["id"]: x for x in saved["items"]}
            self.assertEqual((by_id["11"]["club_level"], by_id["11"]["club_state"]), (7, 1))
            self.assertEqual((by_id["22"]["club_level"], by_id["22"]["club_state"]), (4, 2))
            self.assertIsNone(by_id["44"]["club_state"])
            self.assertEqual(by_id["44"]["wealth_level"], 9)
            self.assertEqual(saved["wealth"], [
                {"label": label, "n": n} for label, n in zip(
                    [b[0] for b in WEALTH_BUCKETS], [3, 0, 0, 0, 0, 0])
            ])

    def test_latest_observation_updates_the_whole_club_pair(self):
        with fixture_monitor(gift=False) as (m, key):
            b = EntryBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            b.observe(s, "801", 1, t, native_user(11, "甲", "dy.a", 7, 1, 12))
            b.flush()
            b.observe(s, "801", 2, t + 1, native_user(11, "甲", "dy.a2", 0, 0, 15))
            b.flush()
            row = m.db.connection.execute(
                "SELECT display_id,club_level,club_state,wealth_level,times FROM entry_people"
            ).fetchone()
            self.assertEqual(tuple(row), ("dy.a2", None, 0, 15, 2))
            data = b.read(key, "801")
            self.assertEqual(data["people"], 1)
            self.assertEqual(data["total"], 2)
            self.assertEqual(data["club"], [])
            self.assertEqual(data["states"]["none"], 1)

    def test_range_dedup_counts_people_once_with_latest_profile(self):
        with fixture_monitor(gift=False) as (m, key):
            b = EntryBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            b.observe(s, "801", 1, t, native_user(11, "甲", "dy.a", 7, 1, 12))
            b.flush()
            b.observe(s, "801", 2, t + 86400, native_user(11, "甲", "dy.a2", 9, 1, 20))
            b.flush()
            data = b.read(key, "801")
            self.assertEqual(data["people"], 1)
            self.assertEqual(data["total"], 2)
            self.assertEqual(data["club"], [{"level": 9, "n": 1, "lit": 1, "unlit": 0}])
            self.assertEqual(data["items"][0]["display_id"], "dy.a2")
            self.assertEqual(data["items"][0]["times"], 2)
            by_date = b.read(key, start_day=day_key(t), end_day=day_key(t + 86400))
            self.assertEqual(by_date["people"], 1)
            self.assertEqual(by_date["total"], 2)
            self.assertIsNone(by_date["room_id"])

    def test_replay_guard_and_unidentified_user(self):
        with fixture_monitor(gift=False) as (m, key):
            b = EntryBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            now = time.time()
            b.observe(s, "801", 7001, now, native_user(11, "甲", "dy.a", 7, 1, 12))
            b.observe(s, "801", 7001, now, native_user(11, "甲", "dy.a", 7, 1, 12))
            b.observe(s, "801", 7002, now, None)
            self.assertEqual(b.read(key, "801")["total"], 1)
            self.assertEqual(b.read(key, "801")["people"], 1)

    def test_search_and_paging(self):
        with fixture_monitor(gift=False) as (m, key):
            b = EntryBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            for i in range(1, 6):
                b.observe(s, "801", i, t, native_user(700 + i, f"用户{i}", f"dy{i}", i, 1, 10 + i))
            b.flush()
            found = b.read(key, "801", query="dy3")
            self.assertEqual(found["matches"], 1)
            self.assertEqual(found["items"][0]["id"], "703")
            self.assertEqual(b.read(key, "801", page=2)["page"], 2)


class EntryExportTests(unittest.TestCase):
    def test_columns_and_formula_guard(self):
        rows = [
            dict(id="11", nickname="=cmd", display_id="=1+1", club_level=7,
                 club_state=1, wealth_level=12, times=3, first_at=100, last_at=200,
                 body="=SUM(A1)"),
            dict(id="22", nickname="乙", display_id=None, club_level=None,
                 club_state=0, wealth_level=None, times=1, first_at=100, last_at=200,
                 body=None),
        ]
        out = io.StringIO()
        write_rows(csv.writer(out, quoting=csv.QUOTE_ALL), rows)
        text = out.getvalue()
        parsed = list(csv.DictReader(io.StringIO(text, newline="")))
        header = parsed[0].keys()
        for column in ("平台用户ID（文本）", "抖音号", "灯牌等级", "灯牌状态", "财富等级",
                       "进场次数", "最近弹幕正文"):
            self.assertIn(column, header)
        self.assertEqual(parsed[0]["平台用户ID（文本）"], "'11")
        self.assertEqual(parsed[0]["抖音号"], "'=1+1")
        self.assertEqual(parsed[0]["灯牌状态"], "已点亮")
        self.assertEqual(parsed[0]["最近弹幕正文"], "'=SUM(A1)")
        self.assertEqual(parsed[1]["灯牌状态"], "未加入")
        self.assertEqual(parsed[1]["财富等级"], "")

    def test_api_endpoints(self):
        def monitor(db):
            key = db.add_streamer(ROOM)
            self.board = EntryBoard(db)
            self.board.configure(key, True)
            self.key = key
            return SimpleNamespace(
                entry_board=self.board,
                profile_board=SimpleNamespace(sync_enabled=lambda choices: None),
                settings_lock=threading.RLock(),
                cache_at=0,
                view=lambda: {"streamers": [], "server_time": time.time()},
                stop=lambda: None,
            )

        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("live_monitor.app.Monitor", side_effect=monitor))
        app = create_app(folder, 18944)
        client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:18944"))
        headers = {"X-App-Token": client.get("/api/bootstrap").json()["token"]}
        base = f"/api/streamers/{self.key}"
        self.assertEqual(client.patch(base + "/entry-enabled", headers=headers,
                                      json={"enabled": False}).json(), {"enabled": False})
        self.assertEqual(client.patch(base + "/entry-enabled", headers=headers,
                                      json={"enabled": True}).json(), {"enabled": True})
        row = self.board.db.streamers()[0]
        self.board.observe(row, "801", 8001, time.time(),
                           native_user(11, "甲", "dy.a", 7, 1, 12))
        data = client.post(base + "/entry-board", headers=headers, json={"room_id": "801"}).json()
        self.assertEqual(data["people"], 1)
        self.assertEqual(data["states"]["lit"], 1)
        r = client.post(base + "/entry-board/export", headers=headers, json={"room_id": "801"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("灯牌等级", r.content.decode("utf-8-sig"))
        bad = client.post(base + "/entry-board", headers=headers,
                          json={"start_day": "2020-01-01", "end_day": "2020-01-02"})
        self.assertEqual(bad.status_code, 400)
