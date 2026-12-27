"""Extended native attributes (.24): additive schema, parsing, events and export."""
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
from live_monitor.entry_board import EntryBoard
from live_monitor.profile_board import (
    ATTRIBUTE_COLUMNS, KINDS, KIND_LABELS, ProfileBoard, attributes,
    initialize, prune, rich_pieces,
)
from live_monitor.profile_export import write_rows
from live_monitor.public_monitor import (
    ChatSpeaker, ObservedChat, ObservedClub, ObservedEntry, ObservedSocial,
    TextBrief, TextPieceBrief, profile_events,
)
from live_monitor.vendor.douyin_proto import (
    FansClub, FansClubData, FollowInfo, Image, PayGrade, User,
)
from monitor_fixture import ROOM, fixture_monitor

ANCHOR = int(ROOM["anchor_id"])


def native_user(uid, name, display="dy.a", club_level=7, status=1, wealth=42, owner=ANCHOR):
    return User(
        id=uid, nick_name=name, display_id=display, sec_uid="MS4wLjABAAAA" + str(uid),
        city="上海", gender=2, level=9, experience=1200, verified=True,
        avatar_thumb=Image(url_list_list=["https://example.com/a.png"]),
        follow_info=FollowInfo(following_count=33, follower_count=456),
        pay_grade=PayGrade(level=wealth, name="财富" + str(wealth), now_diamond=8800,
                           total_diamond_count=12000, this_grade_min_diamond=8000,
                           this_grade_max_diamond=9999, upgrade_need_consume=1200, score=77),
        fans_club=FansClub(data=FansClubData(level=club_level, user_fans_club_status=status,
                                            anchor_id=owner, club_name="测试团")),
    )


def enabled_board(m, key):
    entry = EntryBoard(m.db)
    entry.configure(key, True)
    board = ProfileBoard(m.db)
    board.sync_enabled(entry.enabled)
    return board


class ProfileSchemaTests(unittest.TestCase):
    def test_additive_migration_keeps_old_rows_unknown(self):
        with tempfile.TemporaryDirectory() as folder:
            c = sqlite3.connect(folder + "/old.db")
            c.executescript("""
                CREATE TABLE profile_windows(id INTEGER PRIMARY KEY,anchor_id TEXT NOT NULL,
                  room_id TEXT NOT NULL,day TEXT NOT NULL,first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,
                  UNIQUE(anchor_id,room_id,day));
                CREATE TABLE profile_people(id INTEGER PRIMARY KEY,window_id INTEGER NOT NULL,
                  speaker_id TEXT NOT NULL,nickname TEXT NOT NULL,times INTEGER NOT NULL,
                  first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,UNIQUE(window_id,speaker_id));
                INSERT INTO profile_people VALUES(1,1,'777','旧昵称',3,100,200);
                CREATE TABLE profile_events(id INTEGER PRIMARY KEY,window_id INTEGER NOT NULL,
                  speaker_id TEXT NOT NULL,nickname TEXT NOT NULL,kind TEXT NOT NULL,detail TEXT NOT NULL,
                  times INTEGER NOT NULL,first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,
                  UNIQUE(window_id,speaker_id,kind,detail));
                CREATE TABLE profile_replay(anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,
                  expires INTEGER NOT NULL,recent BLOB NOT NULL,PRIMARY KEY(anchor_id,room_id)) WITHOUT ROWID;
            """)
            initialize(c)
            columns = {row[1] for row in c.execute("PRAGMA table_info(profile_people)")}
            for field in ATTRIBUTE_COLUMNS:
                self.assertIn(field, columns)
            old = c.execute("SELECT * FROM profile_people").fetchone()
            self.assertEqual(old[:7], (1, 1, "777", "旧昵称", 3, 100, 200))
            self.assertTrue(all(value is None for value in old[7:]))
            initialize(c)  # idempotent
            c.close()

    def test_prune_removes_old_windows(self):
        with fixture_monitor(gift=False) as (m, key):
            b = enabled_board(m, key)
            s = m.db.streamers()[0]
            t = retention_cutoff() + 86400
            b.observe(s, "801", 1, t, native_user(11, "甲"), kind="follow")
            b.flush()
            self.assertEqual(m.db.connection.execute("SELECT count(*) FROM profile_people").fetchone()[0], 1)
            prune(m.db.connection, time.time() + 9 * 86400)
            self.assertEqual(m.db.connection.execute("SELECT count(*) FROM profile_people").fetchone()[0], 0)
            self.assertEqual(m.db.connection.execute("SELECT count(*) FROM profile_events").fetchone()[0], 0)


class ProfileParsingTests(unittest.TestCase):
    def test_compact_classes_share_native_field_numbers(self):
        full = native_user(11, "甲")
        parsed = ChatSpeaker().parse(bytes(full))
        self.assertEqual(parsed.id, 11)
        self.assertEqual(parsed.nick_name, "甲")
        self.assertIn("MS4wLjABAAAA11", parsed.sec_uid)
        self.assertEqual(parsed.city, "上海")
        self.assertEqual(parsed.gender, 2)
        self.assertEqual(parsed.follow_info.follower_count, 456)
        self.assertEqual(parsed.pay_grade.now_diamond, 8800)
        self.assertEqual(parsed.pay_grade.name, "财富42")
        self.assertEqual(parsed.fans_club.data.club_name, "测试团")
        self.assertEqual(parsed.fans_club.data.level, 7)
        self.assertEqual(parsed.avatar_thumb.url_list_list, ["https://example.com/a.png"])

    def test_attributes_keeps_extended_values_and_rejects_other_anchor_badge(self):
        parsed = ChatSpeaker().parse(bytes(native_user(11, "甲")))
        a = attributes(parsed, str(ANCHOR))
        self.assertEqual(a["sec_uid"], "MS4wLjABAAAA11")
        self.assertEqual(a["city"], "上海")
        self.assertEqual(a["gender"], 2)
        self.assertEqual(a["verified"], 1)
        self.assertEqual(a["following_count"], 33)
        self.assertEqual(a["follower_count"], 456)
        self.assertEqual(a["wealth_now_diamond"], 8800)
        self.assertEqual(a["wealth_upgrade_need"], 1200)
        self.assertEqual(a["club_name"], "测试团")
        self.assertEqual(a["club_level"], 7)
        self.assertEqual(a["club_state"], 1)
        self.assertEqual(a["avatar_thumb"], "https://example.com/a.png")
        other = attributes(parsed, str(ANCHOR + 1))
        self.assertIsNone(other["club_name"])
        self.assertIsNone(other["club_level"])
        self.assertIsNone(other["club_state"])

    def test_rich_pieces_and_chat_meta(self):
        text = TextBrief(key="emoji_key", default_patter="")
        piece = TextPieceBrief(string_value="大家晚上好")
        text.pieces_list.append(piece)
        message = ObservedChat()
        message.rtf_content = text
        message.event_time = 1700000000
        message.priority_level = 3
        message.chat_by = "web"
        pairs = profile_events(message, "chat_count")
        self.assertIn(("chat", ""), pairs)
        self.assertIn(("rich_text", "大家晚上好"), pairs)
        self.assertIn(("emoji", "emoji_key"), pairs)
        self.assertTrue(any(k == "chat_meta" and "平台事件时间=1700000000" in d for k, d in pairs))
        self.assertEqual(rich_pieces(TextBrief()), [])

    def test_entry_social_club_events(self):
        entry = ObservedEntry(enter_type=9, member_count=300, is_top_user=True,
                              user_open_id="open-1", action_description="进来了")
        pairs = profile_events(entry, "entry_count")
        self.assertEqual(len(pairs), 1)
        self.assertIn("进场类型=9", pairs[0][1])
        self.assertIn("房间成员数=300", pairs[0][1])
        self.assertIn("是否顶级用户", pairs[0][1])
        social = ObservedSocial(share_target="微信", share_type=2)
        self.assertEqual(profile_events(social, "share_events"), [("share", "微信 · 数值=2")])
        club = ObservedClub(content="加入粉丝团")
        self.assertEqual(profile_events(club, "club_joins"), [("club_join", "加入粉丝团")])
        self.assertTrue(set(KINDS) == set(KIND_LABELS))


class ProfileBoardTests(unittest.TestCase):
    def test_pending_and_committed_are_identical(self):
        with fixture_monitor(gift=False) as (m, key):
            b = enabled_board(m, key)
            s = m.db.streamers()[0]
            now = time.time()
            b.observe(s, "801", 9001, now, native_user(11, "甲"),
                      events=[("chat", ""), ("follow", "微信"), ("rich_text", "你好")])
            before = b.read(key, "801", view="people")
            events_before = b.read(key, "801", view="events")
            self.assertEqual(before["people"], 1)
            self.assertEqual(events_before["event_rows"], 3)
            b.flush()
            after = b.read(key, "801", view="people")
            self.assertEqual(after["people"], 1)
            self.assertEqual(before["total"], after["total"])
            self.assertEqual(before["items"][0]["sec_uid"], after["items"][0]["sec_uid"])
            self.assertEqual(b.read(key, "801", view="events")["event_rows"], 3)

    def test_latest_observation_covers_whole_profile(self):
        with fixture_monitor(gift=False) as (m, key):
            b = enabled_board(m, key)
            s = m.db.streamers()[0]
            old = native_user(11, "甲")
            newer = native_user(11, "甲", wealth=43, club_level=16, status=2)
            newer.city = "北京"
            t0 = time.time()
            b.observe(s, "801", 1, t0, old, kind="follow")
            b.flush()
            b.observe(s, "801", 2, t0 + 1, newer, kind="share")
            b.flush()
            row = b.read(key, "801")["items"][0]
            self.assertEqual(row["city"], "北京")
            self.assertEqual(row["wealth_level"], 43)
            self.assertEqual(row["club_level"], 16)
            self.assertEqual(row["club_state"], 2)
            self.assertEqual(row["times"], 2)

    def test_replay_guard_and_kind_totals(self):
        with fixture_monitor(gift=False) as (m, key):
            b = enabled_board(m, key)
            s = m.db.streamers()[0]
            t0 = time.time()
            b.observe(s, "801", 77, t0, native_user(11, "甲"),
                      events=[("follow", ""), ("like", "")])
            b.observe(s, "801", 77, t0, native_user(11, "甲"), kind="share")
            b.flush()
            data = b.read(key, "801", view="events")
            self.assertEqual(data["event_rows"], 2)
            self.assertEqual({k["kind"]: k["times"] for k in data["kinds"]},
                             {"follow": 1, "like": 1})

    def test_multiple_users_in_one_message(self):
        with fixture_monitor(gift=False) as (m, key):
            b = enabled_board(m, key)
            s = m.db.streamers()[0]
            b.observe(s, "801", 55, time.time(), events=[
                ("contributor", "名次=1/分数=200", native_user(11, "甲")),
                ("contributor", "名次=2/分数=100", native_user(12, "乙")),
            ])
            b.flush()
            data = b.read(key, "801")
            self.assertEqual(data["people"], 2)
            self.assertEqual(b.read(key, "801", view="events")["event_rows"], 2)

    def test_disabled_board_drops_everything(self):
        with fixture_monitor(gift=False) as (m, key):
            b = ProfileBoard(m.db)
            s = m.db.streamers()[0]
            b.observe(s, "801", 1, time.time(), native_user(11, "甲"), kind="follow")
            b.flush()
            self.assertEqual(m.db.connection.execute("SELECT count(*) FROM profile_events").fetchone()[0], 0)


class ProfileExportTests(unittest.TestCase):
    def test_columns_and_formula_guard(self):
        rows = [dict(uid="11", nickname="=cmd", display_id="=1+1", club_level=7,
                     club_state=1, wealth_level=42, sec_uid="MS4w", city="上海",
                     times=3, first_at=100, last_at=200)]
        out = io.StringIO()
        write_rows(csv.writer(out, quoting=csv.QUOTE_ALL), rows, "people")
        parsed = list(csv.DictReader(io.StringIO(out.getvalue(), newline="")))
        for column in ("平台用户ID（文本）", "开放编号", "当前钻石数", "粉丝数", "城市",
                       "粉丝团名称", "观测次数"):
            self.assertIn(column, parsed[0].keys())
        self.assertEqual(parsed[0]["平台用户ID（文本）"], "'11")
        self.assertEqual(parsed[0]["抖音号"], "'=1+1")
        self.assertEqual(parsed[0]["灯牌状态"], "已点亮")
        events = [dict(uid="11", nickname="甲", kind="follow", detail="=SUM(A1)",
                       times=1, first_at=100, last_at=200)]
        out = io.StringIO()
        write_rows(csv.writer(out, quoting=csv.QUOTE_ALL), events, "events")
        parsed = list(csv.DictReader(io.StringIO(out.getvalue(), newline="")))
        self.assertEqual(parsed[0]["事件类型"], "关注")
        self.assertEqual(parsed[0]["事件明细"], "'=SUM(A1)")

    def test_api_endpoints(self):
        def monitor(db):
            key = db.add_streamer(ROOM)
            self.entry = EntryBoard(db)
            self.entry.configure(key, True)
            self.board = ProfileBoard(db)
            self.board.sync_enabled(self.entry.enabled)
            self.key = key
            return SimpleNamespace(
                entry_board=self.entry,
                profile_board=self.board,
                settings_lock=threading.RLock(),
                cache_at=0,
                view=lambda: {"streamers": [], "server_time": time.time()},
                stop=lambda: None,
            )

        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("live_monitor.app.Monitor", side_effect=monitor))
        app = create_app(folder, 18955)
        client = self.enterContext(TestClient(app, base_url="http://127.0.0.1:18955"))
        headers = {"X-App-Token": client.get("/api/bootstrap").json()["token"]}
        base = f"/api/streamers/{self.key}"
        row = self.board.db.streamers()[0]
        self.board.observe(row, "801", 8001, time.time(), native_user(11, "甲"),
                           events=[("chat", ""), ("follow", "")])
        data = client.post(base + "/profile-board", headers=headers, json={"room_id": "801"}).json()
        self.assertEqual(data["people"], 1)
        self.assertEqual(data["items"][0]["sec_uid"], "MS4wLjABAAAA11")
        events = client.post(base + "/profile-board", headers=headers,
                             json={"room_id": "801", "view": "events"}).json()
        self.assertEqual(events["event_rows"], 2)
        r = client.post(base + "/profile-board/export", headers=headers, json={"room_id": "801"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("开放编号", r.content.decode("utf-8-sig"))
        bad = client.post(base + "/profile-board", headers=headers, json={"view": "bad"})
        self.assertEqual(bad.status_code, 422)
        bad = client.post(base + "/profile-board", headers=headers,
                          json={"start_day": "2020-01-01", "end_day": "2020-01-02"})
        self.assertEqual(bad.status_code, 400)


if __name__ == "__main__":
    unittest.main()
