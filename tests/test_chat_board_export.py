import csv
import io
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from live_monitor.app import create_app
from live_monitor.chat_board import ChatBoard
from live_monitor.database import retention_cutoff
from live_monitor.reporting import day_key
from live_monitor.vendor.douyin_proto import User
from monitor_fixture import ROOM


class ChatExportTests(unittest.TestCase):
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
        app = create_app(folder, 18941)
        self.client = self.enterContext(
            TestClient(app, base_url="http://127.0.0.1:18941")
        )
        self.headers = {
            "X-App-Token": self.client.get("/api/bootstrap").json()["token"]
        }

    def download(self, **scope):
        r = self.client.post(self.url, headers=self.headers, json=scope)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(self.board.db.readers.statistics()["active"], 0)
        return list(
            csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"), newline=""))
        )

    def test_all_matching_pages_include_live_counts_and_keep_text_only(self):
        self.assertEqual(self.client.post(self.url, json={}).status_code, 403)
        now = int(time.time())
        user = User(id=7891234567890123456, nick_name="私密昵称")
        for i in range(1, 56):
            self.board.observe(self.row, "801", f"弹幕{i}", i, now, user)
        self.board.flush()
        text = '=1+1弹幕,"你好"\n换行'
        for i in (56, 57):
            self.board.observe(self.row, "801", text, i, now, user)
        self.board.observe(self.row, "802", "弹幕错场", 58, now, user)
        self.board.observe(self.row, "801", "无关消息", 59, now, user)
        for view in ("frequency", "people", "classic"):
            rows = self.download(room_id="801", query="弹幕", view=view, page=2)
            self.assertEqual(len(rows), 56)
            self.assertEqual(rows[0]["弹幕内容"], "'" + text)
            self.assertEqual(rows[0]["次数"], "2")
            self.assertNotIn("私密昵称", str(rows))
            self.assertNotIn(str(user.id), str(rows))
            self.assertFalse(self.download(room_id="801", query="未命中", view=view))

    def test_multi_day_speakers_detail_and_daily(self):
        t = retention_cutoff() + 4 * 86400
        dates = dict(start_day=day_key(t - 1), end_day=day_key(t))
        uid = 7891234567890123456
        for i in range(55):
            self.board.observe(
                self.row, "801", "你好", i + 1, t - 1, User(id=uid + i, nick_name="甲")
            )
        self.board.flush()
        self.board.observe(
            self.row, "802", "你好", 90, t, User(id=uid, nick_name="@危险")
        )
        self.board.observe(self.row, "802", "你好", 91, t)
        self.board.observe(self.row, "802", "排除", 92, t, User(id=uid + 99))
        for scope in (dict(view="speakers", query="好"), dict(speakers_for="你好")):
            rows = self.download(**dates, **scope, page=2)
            self.assertEqual(len(rows), 55)
            self.assertEqual(rows[0]["平台用户ID（文本）"], "'" + str(uid))
            self.assertEqual(rows[0]["发言人昵称"], "'@危险")
            self.assertEqual(rows[0]["次数"], "2")
        rows = self.download(**dates, view="daily", query="好")
        self.assertEqual([r["次数"] for r in rows], ["2", "55"])
        self.assertEqual(rows[0]["已识别发言人数"], "1")
        self.assertEqual(rows[0]["当日热词"], "你好")
        self.assertEqual(
            rows[0]["首次收到（北京时间）"], dates["end_day"] + " 00:00:00"
        )
        self.assertEqual(
            self.client.post(
                self.url, headers=self.headers, json={"room_id": "802", **dates}
            ).status_code,
            400,
        )
