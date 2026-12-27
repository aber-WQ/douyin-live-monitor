"""Speaker-level badge/wealth attributes: migration, native fields and export scope."""
import csv
import io
import sqlite3
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from live_monitor.app import create_app
from live_monitor.chat_board import (
    ChatBoard, EMPTY_PROFILE, PROFILE_COLUMNS, initialize, speaker_profile,
)
from live_monitor.database import retention_cutoff
from live_monitor.public_monitor import ObservedChat
from live_monitor.vendor.douyin_proto import FansClub, FansClubData, PayGrade, User
from monitor_fixture import ROOM, fixture_monitor

ANCHOR = int(ROOM["anchor_id"])


def native_user(uid, name, display, club_level=0, status=0, wealth=0, owner=ANCHOR):
    club = FansClub(data=FansClubData(
        level=club_level, user_fans_club_status=status, anchor_id=owner,
    ))
    return User(
        id=uid, nick_name=name, display_id=display, fans_club=club,
        pay_grade=PayGrade(level=wealth),
    )


class ProfileFieldTests(unittest.TestCase):
    def test_native_states_and_anchor_soft_check(self):
        self.assertEqual(
            speaker_profile(native_user(1, "a", "dy001"), ANCHOR),
            ("dy001", None, 0, None),
        )
        self.assertEqual(
            speaker_profile(native_user(2, "b", "dy002", 7, 1, 12), ANCHOR),
            ("dy002", 7, 1, 12),
        )
        self.assertEqual(
            speaker_profile(native_user(3, "c", "dy003", 4, 2, 30), ANCHOR),
            ("dy003", 4, 2, 30),
        )
        # A badge for another anchor is unknown, but the douyin id and wealth remain.
        self.assertEqual(
            speaker_profile(native_user(4, "d", "dy004", 5, 1, 9, 999), ANCHOR),
            ("dy004", None, None, 9),
        )
        self.assertEqual(speaker_profile(None, ANCHOR), EMPTY_PROFILE)
        lit = speaker_profile(native_user(5, "e", "dy005", 3, 1, 0), ANCHOR)
        self.assertIsNone(lit[3])

    def test_lightweight_parser_reads_same_field_numbers(self):
        from pathlib import Path
        base = Path(__file__).resolve().parents[1] / "research" / "douyin-live-proto" / "sampled_payload"
        path = base / "EmojiChatMessage.bin"
        if not path.exists():
            self.skipTest("研究样本未随工作区提供")
        user = ObservedChat().parse(path.read_bytes()).user
        self.assertEqual(
            (user.fans_club.data.level, user.fans_club.data.user_fans_club_status),
            (16, 1),
        )
        self.assertTrue(user.display_id)

    def test_additive_migration_keeps_old_rows_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            connection = sqlite3.connect(folder + "/old.db")
            connection.executescript("""
                CREATE TABLE chat_windows(id INTEGER PRIMARY KEY,anchor_id TEXT NOT NULL,
                  room_id TEXT NOT NULL,day TEXT NOT NULL,first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,
                  UNIQUE(anchor_id,room_id,day));
                CREATE TABLE chat_people(id INTEGER PRIMARY KEY,window_id INTEGER NOT NULL,
                  speaker_id TEXT NOT NULL,nickname TEXT NOT NULL,last_at INTEGER NOT NULL,
                  UNIQUE(window_id,speaker_id));
                INSERT INTO chat_people VALUES(1,1,'777','旧昵称',100);
            """)
            initialize(connection)
            columns = {row[1]: row for row in connection.execute("PRAGMA table_info(chat_people)")}
            for field in PROFILE_COLUMNS:
                self.assertIn(field, columns)
                self.assertEqual(columns[field][3], 0)  # nullable
            row = connection.execute("SELECT * FROM chat_people").fetchone()
            self.assertEqual(row[3:], ("旧昵称", 100, None, None, None, None))
            initialize(connection)  # idempotent
            connection.close()


class ProfileBoardTests(unittest.TestCase):
    def test_pending_and_committed_profiles_are_identical(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            users = [
                native_user(11, "点亮", "dy.lit", 7, 1, 12),
                native_user(22, "未点亮", "dy.dim", 4, 2, 30),
                native_user(33, "未加入", "dy.none"),
                native_user(44, "错主播", "dy.other", 5, 1, 9, 999),
            ]
            for i, u in enumerate(users, 1):
                b.observe(s, "801", "同文", i, t, u)
            b.observe(s, "801", "同文", 9, t)  # unnamed bucket

            def snapshot(reader):
                detail = reader.read(key, "801", speakers_for="同文")
                board = reader.read(key, "801", view="speakers", query="同文")
                return detail, board

            pending_detail, pending_board = snapshot(b)
            b.flush()
            saved = ChatBoard(m.db)
            saved_detail, saved_board = snapshot(saved)
            self.assertEqual(pending_detail, saved_detail)
            # skipped is in-memory only and resets with a new board instance.
            self.assertEqual(pending_detail["items"], saved_detail["items"])
            self.assertEqual(pending_board["items"], saved_board["items"])

            by_id = {x["id"]: x for x in saved_detail["items"]}
            self.assertEqual(
                tuple(by_id["11"][k] for k in PROFILE_COLUMNS), ("dy.lit", 7, 1, 12)
            )
            self.assertEqual(
                tuple(by_id["22"][k] for k in PROFILE_COLUMNS), ("dy.dim", 4, 2, 30)
            )
            self.assertEqual(
                tuple(by_id["33"][k] for k in PROFILE_COLUMNS), ("dy.none", None, 0, None)
            )
            self.assertEqual(by_id["44"]["club_state"], None)
            self.assertEqual(by_id["44"]["wealth_level"], 9)
            self.assertEqual(saved_detail["unidentified"], 1)
            rows = m.db.connection.execute(
                "SELECT speaker_id,display_id,club_level,club_state,wealth_level FROM chat_people"
            ).fetchall()
            self.assertEqual(len(rows), 5)
            self.assertTrue(all(not r[0] or r[1] for r in rows))
            self.assertEqual(
                [r for r in rows if r[0] == ""][0][1:], (None, None, None, None)
            )

    def test_latest_observation_updates_the_whole_club_pair(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ChatBoard(m.db)
            b.configure(key, True)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            b.observe(s, "801", "好", 1, t, native_user(11, "甲", "dy.a", 7, 1, 12))
            b.flush()
            b.observe(s, "801", "好", 2, t + 1, native_user(11, "甲", "dy.a2", 0, 0, 15))
            b.flush()
            row = m.db.connection.execute(
                "SELECT display_id,club_level,club_state,wealth_level FROM chat_people"
            ).fetchone()
            self.assertEqual(tuple(row), ("dy.a2", None, 0, 15))


class ProfileExportTests(unittest.TestCase):
    def setUp(self):
        def monitor(db):
            key = db.add_streamer(ROOM)
            self.board = ChatBoard(db)
            self.board.configure(key, True)
            self.row = db.streamers()[0]
            self.url = f"/api/streamers/{key}/chat-board/export"
            return SimpleNamespace(
                chat_board=self.board,
                view=lambda: {"streamers": [], "server_time": time.time()},
                stop=lambda: None,
            )

        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("live_monitor.app.Monitor", side_effect=monitor))
        app = create_app(folder, 18943)
        self.client = self.enterContext(
            TestClient(app, base_url="http://127.0.0.1:18943")
        )
        self.headers = {
            "X-App-Token": self.client.get("/api/bootstrap").json()["token"]
        }

    def download(self, **scope):
        r = self.client.post(self.url, headers=self.headers, json=scope)
        self.assertEqual(r.status_code, 200)
        return list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"), newline="")))

    def test_speakers_and_detail_include_four_columns_only_where_allowed(self):
        t = retention_cutoff() + 86400
        for i, u in enumerate([
            native_user(11, "点亮", "dy.lit", 7, 1, 12),
            native_user(22, "未点亮", "dy.dim", 4, 2, 30),
        ], 1):
            self.board.observe(self.row, "801", "你好", i, t, u)
        self.board.flush()
        self.board.observe(self.row, "801", "你好", 3, t, native_user(33, "未加入", "dy.none"))
        headers = ["抖音号", "灯牌等级", "灯牌状态", "财富等级"]
        for scope in (dict(view="speakers", query="好"), dict(speakers_for="你好")):
            rows = self.download(room_id="801", **scope)
            self.assertEqual(len(rows), 3)
            for header in headers:
                self.assertIn(header, rows[0])
            by_id = {r["平台用户ID（文本）"]: r for r in rows}
            self.assertEqual(
                [by_id["'11"][h] for h in headers], ["'dy.lit", "7", "已点亮", "12"]
            )
            self.assertEqual(
                [by_id["'22"][h] for h in headers], ["'dy.dim", "4", "已加入未点亮", "30"]
            )
            self.assertEqual(
                [by_id["'33"][h] for h in headers], ["'dy.none", "", "未加入", ""]
            )
        for view in ("frequency", "people", "classic", "daily"):
            rows = self.download(room_id="801", view=view)
            for row in rows:
                for header in headers:
                    self.assertNotIn(header, row)
                self.assertNotIn("dy.lit", str(row))
