"""Isolated local board reconciliation. No network or real accounts."""
import time
import unittest

from live_monitor.chat_board import ChatBoard, speaker_profile
from live_monitor.entry_board import EntryBoard
from live_monitor.gift_wire import AccountingGiftMessage, GiftUser, gift_profile_events
from live_monitor.profile_board import ProfileBoard, attributes
from live_monitor.public_monitor import ChatSpeaker, ObservedChat, profile_events
from live_monitor.reporting import day_key
from monitor_fixture import fixture_monitor
from test_profile_board import native_user


class BoardAccuracy(unittest.TestCase):
    def setUp(self):
        monitor, self.key = self.enterContext(fixture_monitor(gift=False))
        self.row = monitor.db.streamers()[0]
        self.chat = ChatBoard(monitor.db)
        self.entry = EntryBoard(monitor.db)
        self.profile = ProfileBoard(monitor.db)
        self.chat.configure(self.key, True)
        self.entry.configure(self.key, True)
        self.profile.sync_enabled(self.entry.enabled)
        self.t = int(time.time()) - 30

    def test_same_room_intersections_replays_and_csv(self):
        import csv
        import io
        from live_monitor.profile_export import write_rows

        a = native_user(1234567890123456789, "同名", "dy.100")
        b = native_user(9, "同名", "dy.101")
        c = native_user(10, "路人")
        a.city = "上海"
        b.city = "北京"
        c.city = "广州"
        observe = self.profile.observe
        observe(self.row, "801", 1, self.t-86400, a, kind="entry")
        observe(self.row, "801", 2, self.t-86400, b, kind="entry")
        observe(self.row, "801", 3, self.t-86400, b, kind="chat")
        observe(self.row, "801", 4, self.t-86400, c, kind="gift_sender")
        self.profile.flush()
        observe(self.row, "801", 5, self.t, a, kind="entry")
        observe(self.row, "801", 6, self.t, a, kind="share")
        observe(self.row, "801", 6, self.t, a, kind="share")
        observe(self.row, "802", 7, self.t, b, kind="share")
        observe(self.row, "802", 8, self.t, a, kind="entry")
        observe(self.row, "802", 9, self.t, a, kind="gift_sender")
        observe(self.row, "802", 10, self.t, kind="entry")
        observe(self.row, "802", 11, self.t, b, kind="gift_receiver")
        for _ in range(2):
            def read(**opts):
                return self.profile.read(self.key, view="engagement", **opts)
            data = read()
            self.assertEqual((data["matches"], data["total"]), (2, 4))
            self.assertEqual([data["summary"][k] for k in
                              ("entry","repeat_rooms","share","chat","gift_sender","like")], [2,1,1,1,1,0])
            self.assertEqual(data["items"][0]["share"], 1)
            self.assertNotIn("share", data["items"][1])
            self.assertEqual(read(room_id="801")["summary"]["repeat_rooms"], 0)
            self.assertEqual(read(room_id="802")["matches"], 1)
            self.assertEqual(read(kind="chat")["items"][0]["uid"], "9")
            self.assertEqual(read(query="DY.100")["matches"], 1)
            self.assertEqual(read(start_day=day_key(self.t), end_day=day_key(self.t))["summary"]["chat"], 0)
            self.assertEqual(read(kind="repeat_rooms")["matches"], 1)
            out = io.StringIO()
            read(kind="share", export=lambda rows, view: write_rows(csv.writer(out), rows, view))
            text = out.getvalue()
            self.assertIn("'1234567890123456789", text)
            self.assertNotIn("dy.101", text)
            self.assertEqual(len(text.splitlines()), 2)
            people = self.profile.read(self.key, query="上海")
            self.assertEqual(dict(people["cities"]), {"上海":1})
            self.assertEqual(people["items"][0]["actions"]["entry"], 3)
            self.assertNotIn("chat", [k["kind"] for k in people["kinds"]])
            self.profile.flush()
        with self.assertRaises(ValueError):
            read(kind="mention")

    def test_hourly_readings_keep_last_peak_and_missing_separate(self):
        from live_monitor.audience import OnlineTraffic

        db = self.profile.db
        anchor = self.row["anchor_id"]
        hour = self.t//3600*3600-3600
        traffic = OnlineTraffic()
        for offset, score, fans, rank in [(1, 300, 0, 6), (11, 270, 12, 9), (3602, 0, None, None)]:
            at = hour+offset
            row = dict(hour_start=at//3600*3600, popularity=score, popularity_value_at=at,
                       supporters=fans, supporters_at=at, rank=rank, rank_at=at)
            traffic.observe_fast_rank(row, at)
            traffic.observe_rank(row, at)
        db.save_audience([(anchor,"801",traffic.minutes,None,hour)])
        detail = db.audience_detail(self.key,"801",now=hour+3700)
        last, old = detail["hours"]
        self.assertEqual((old["popularity"], old["observed_popularity_peak"], old["best_rank"]), (270,300,6))
        self.assertEqual((last["popularity"], last["supporters"], last["best_rank"]), (0,None,None))
        self.assertEqual(detail["room"]["rank_seconds"], 10)
        self.assertEqual(detail["room"]["observed_supporters_peak"], 12)
        self.assertIsNone(detail["room"]["gift_monitor_seconds"])

    def test_same_name_multi_day_and_pending(self):
        uid = 7701209876543210987
        a = native_user(uid, "同名", "DY.001")
        b = native_user(12, "同名", "DY.002")
        self.chat.observe(self.row, "801", "首日", 11, self.t-86400, a)
        self.chat.observe(self.row, "801", "别人的", 12, self.t-86400, b)
        self.chat.flush()
        for mid, body in enumerate(["首日", "新发言", "新发言"], 13):
            self.chat.observe(self.row, "802", body, mid, self.t+mid, a)
        self.chat.observe(self.row, "802", "匿名", 16, self.t+16)
        opts = dict(start_day=day_key(self.t-86400), end_day=day_key(self.t+16), view="lookup")
        for _ in range(2):
            result = self.chat.read(self.key, query="同名", **opts)
            self.assertEqual(result["matches"], 2)
            users = self.chat.read(self.key, query="dy.001", **opts)["items"]
            self.assertEqual([(u["id"], u["count"]) for u in users], [(str(uid), 4)])
            records = self.chat.read(self.key, speaker_id=str(uid), **opts)
            self.assertEqual([(u["text"], u["count"]) for u in records["items"]],
                             [("新发言", 2), ("首日", 2)])
            self.assertEqual(self.chat.read(self.key, speaker_id=str(uid), query="新", **opts)["total"], 2)
            self.assertEqual(self.chat.read(self.key, "801", view="lookup", speaker_id=str(uid))["total"], 1)
            self.chat.flush()

    def test_latest_chat_and_sparse_entry(self):
        u = native_user(11, "观众")
        self.entry.observe(self.row, "801", 1, self.t, u)
        self.entry.flush()
        self.chat.observe(self.row, "801", "旧", 2, self.t, u)
        self.chat.observe(self.row, "801", "新", 3, self.t+3, u)
        self.chat.flush()
        self.entry.observe(self.row, "801", 4, self.t+5, ChatSpeaker(id=11))
        before = self.entry.read(self.key)
        self.entry.flush()
        after = self.entry.read(self.key)
        self.assertEqual(before["items"], after["items"])
        item = after["items"][0]
        self.assertEqual((item["body"], item["club_level"], item["times"]), ("新", 7, 2))

    def test_entry_filters_keep_distribution_and_export_in_sync(self):
        self.entry.observe(self.row, "801", 1, self.t, native_user(11, "甲"))
        self.entry.observe(self.row, "801", 2, self.t, native_user(12, "乙",status=2))
        self.entry.observe(self.row, "801", 3, self.t, ChatSpeaker(id=13))
        opts=dict(club_level=7,club_state="lit",wealth="41-50")
        result=self.entry.read(self.key,**opts)
        self.assertEqual((result["people"],result["matches"]),(3,1))
        self.entry.flush()
        self.assertEqual(self.entry.read(self.key,export=lambda rows:rows,**opts),result["items"])
        self.assertEqual(self.entry.read(self.key,wealth="unknown")["matches"],1)

    def test_missing_is_not_zero(self):
        u = ChatSpeaker().parse(bytes(ChatSpeaker(id=11)))
        self.assertIsNone(speaker_profile(u, "900")[2])
        self.assertIsNone(attributes(u, "900")["verified"])
        self.assertEqual(profile_events(ObservedChat(sender_only=True), "chat_count"), [])

    def test_profile_identity_and_multiple_rooms(self):
        u = native_user(11, "旧昵称")
        self.profile.observe(self.row, "801", 1, self.t, u, events=[("chat",""),("emoji","表情")])
        self.profile.flush()
        self.profile.observe(self.row, "802", 2, self.t+2, ChatSpeaker(id=11,nick_name="新昵称"),kind="chat")
        self.profile.observe(self.row, "802", 3, self.t+1, ChatSpeaker(id=11,nick_name="迟到"),kind="chat")
        for _ in range(2):
            people = self.profile.read(self.key)
            self.assertEqual((people["total"], people["people"], people["event_rows"]), (3,1,2))
            self.assertEqual(people["items"][0]["club_level"], 7)
            events = self.profile.read(self.key, view="events", kind="chat")
            self.assertEqual((events["matches"],events["items"][0]["nickname"]), (1,"新昵称"))
            self.assertEqual(self.profile.read(self.key,"801")["total"],1)
            self.profile.flush()
        self.profile.observe(self.row,"802",4,self.t+4,native_user(11,"新昵称",club_level=0,status=0),kind="like")
        self.profile.flush()
        person = self.profile.read(self.key)["items"][0]
        self.assertEqual((person["club_state"], person["club_level"]), (0,None))

    def test_recipients_distinct_and_packed_bytes_safe(self):
        gift = AccountingGiftMessage(user=GiftUser(id=12),to_user=GiftUser(id=13),
                                     to_user_ids=[b"13",b"14",b"14",bytes([255,128,1])])
        parsed=AccountingGiftMessage().parse(bytes(gift))
        self.profile.observe(self.row,"801",1,self.t,events=gift_profile_events(parsed))
        result=self.profile.read(self.key,view="events")
        self.assertEqual({(r["uid"],r["kind"]) for r in result["items"]},
                         {("12","gift_sender"),("13","gift_receiver"),("14","gift_receiver")})
