"""Regressions for the November audit; no platform requests or user data."""

import tempfile
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from requests.adapters import BaseAdapter

from live_monitor.collection_control import CollectionControl
from live_monitor.collector import Monitor
from live_monitor.database import Database
from live_monitor.capacity import CollectionCapacity
from live_monitor.sources import SecureDouyinSession, normalize_url, valid_url
from live_monitor.vendor.douyin_proto import (
    Common,
    GiftMessage,
    GiftStruct,
    PayGrade,
    User,
)


class HTTPSBoundaryTests(unittest.TestCase):
    def test_plain_input_upgrades_before_request_and_rejects_credentials_or_ports(self):
        self.assertEqual(
            normalize_url("http://live.douyin.com:80/123456"),
            "https://live.douyin.com/123456",
        )
        for url in [
            "http://live.douyin.com/123456",
            "https://live.douyin.com:80/",
            "https://user:pass@live.douyin.com/",
            "https://douyin.com.evil.invalid/",
            "https://douyin.com:bad/",
            "file:///douyin.com",
        ]:
            self.assertFalse(valid_url(url), url)
        self.assertTrue(valid_url("https://live.douyin.com:443/123456"))

    def test_initial_and_redirect_requests_cannot_send_cookies_to_http_or_external_host(
        self,
    ):
        sent = []

        class FixtureAdapter(BaseAdapter):
            def send(self, request, **kwargs):
                sent.append(request.url)
                response = requests.Response()
                response.request = request
                response.url = request.url
                response.status_code = 302
                response.headers["Location"] = self.target
                response._content = b""
                return response

            def close(self):
                pass

        with SecureDouyinSession() as session:
            adapter = FixtureAdapter()
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            session.headers["Cookie"] = "synthetic-session=not-a-secret"
            with self.assertRaises(ValueError):
                session.get("http://live.douyin.com/123456")
            self.assertEqual(sent, [])
            for target in [
                "http://live.douyin.com/123456",
                "https://external.invalid/",
            ]:
                sent.clear()
                adapter.target = target
                with self.assertRaises(ValueError):
                    session.get("https://v.douyin.com/fixture/")
                self.assertEqual(sent, ["https://v.douyin.com/fixture/"])


class DatabaseFixTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Database(self.directory.name)
        self.room = dict(
            web_rid="100001",
            anchor_id="900",
            nickname="合成主播",
            url="https://live.douyin.com/100001",
        )
        self.identifier = self.db.add_streamer(self.room)
        self.since = self.db.open_session(self.identifier, "800")

    def tearDown(self):
        self.db.close()
        self.directory.cleanup()

    def message(self):
        return GiftMessage(
            common=Common(room_id=800, msg_id=1, create_time=int(time.time()) + 1),
            gift_id=10,
            gift=GiftStruct(id=10, name="合成礼物"),
            user=User(id=1),
            to_user=User(id=900),
            total_count=1,
        )

    def store(self, message):
        return self.db.gift(self.identifier, "800", message, 1, self.since, "900")

    def test_alias_add_reuses_identity_and_preserves_history_scope_group_and_order(
        self,
    ):
        self.store(self.message())
        self.db.set_gift_scope(self.identifier, "room")
        self.db.set_groups([self.identifier], "合成分组")
        before = self.db.streamers()[0]
        salt = self.db.salt
        added = self.db.add_streamer(
            {**self.room, "web_rid": "100002", "url": "https://live.douyin.com/100002"}
        )
        self.assertEqual(added, self.identifier)
        self.assertEqual(len(self.db.streamers()), 1)
        after = self.db.streamers()[0]
        for key in ["id", "sort_order", "gift_scope", "group_name"]:
            self.assertEqual(after[key], before[key])
        self.assertEqual(after["web_rid"], "100002")
        self.assertEqual(after["url"], "https://live.douyin.com/100002")
        self.assertEqual(self.db.gift_totals(self.identifier, "800")["quantity"], 1)
        self.assertEqual(self.db.salt, salt)
        self.db.remove_streamer(self.identifier)
        self.assertEqual(self.db.add_streamer(self.room), self.identifier)

    def test_recycled_web_address_cannot_reassign_another_anchors_history(self):
        with self.assertRaises(ValueError):
            self.db.add_streamer({**self.room, "anchor_id": "901"})
        self.assertEqual(self.db.streamers()[0]["anchor_id"], "900")

    def test_one_thousand_identical_replays_do_not_write_but_metadata_enrichment_does(
        self,
    ):
        gift = self.message()
        self.assertEqual(self.store(gift), 1)
        before = self.db.connection.total_changes
        for _ in range(1000):
            self.assertEqual(self.store(gift), 0)
        self.assertEqual(self.db.connection.total_changes, before)
        gift.user.nick_name = "合成用户"
        gift.user.pay_grade = PayGrade(level=0)
        gift.gift.diamond_count = 0
        gift.to_user.nick_name = "合成收礼人"
        self.assertEqual(self.store(gift), 0)
        stored = dict(self.db.connection.execute("SELECT * FROM gifts").fetchone())
        self.assertEqual(
            (
                stored["sender_name"],
                stored["sender_level"],
                stored["unit_diamonds"],
                stored["recipient_name"],
            ),
            ("合成用户", 0, 0, "合成收礼人"),
        )
        before = self.db.connection.total_changes
        self.store(gift)
        self.assertEqual(self.db.connection.total_changes, before)
        gift.total_count = 4
        self.assertEqual(self.store(gift), 3)
        gift.total_count = 2
        self.assertEqual(self.store(gift), 0)
        self.assertEqual(self.db.gift_totals(self.identifier, "800")["quantity"], 4)


class SettingsRecoveryTests(DatabaseFixTests):
    def setUp(self):
        super().setUp()
        self.db.set_setting("collection", {"transport": "message_ws", "max_rooms": 2})
        self.created = []
        self.db.set_gift_enabled(self.identifier, True)

        def factory(manager, streamer):
            worker = SimpleNamespace(
                streamer=streamer,
                close=Mock(),
                thread=Mock(),
                update=Mock(),
                ws=None,
                state={"status": "connecting"},
                retry_at=0,
            )
            worker.thread.is_alive.return_value = False

            def start(owner):
                worker.owner = owner
                worker.thread.is_alive.return_value = True
                worker.ws = object()
                worker.state["status"] = "live"

            worker.start = Mock(side_effect=start)

            def close():
                worker.thread.is_alive.return_value = False
                worker.ws = None
                manager.capacity.release(streamer["id"], worker.owner)

            worker.close.side_effect = close
            self.created.append(worker)
            return worker

        self.monitor = SimpleNamespace(
            db=self.db,
            lock=threading.RLock(),
            settings_lock=threading.RLock(),
            stop_event=threading.Event(),
            workers={},
            retiring=[],
            capacity=CollectionCapacity(2),
            auth=SimpleNamespace(status=lambda: {"state": "valid", "generation": 1}),
            live_status=SimpleNamespace(
                bind_public_client=Mock(),
                live_room=lambda key: {"room_id": "800", "status": 2},
                snapshot=lambda key: {"stream_status": "live", "status_check": {}},
                confirm_discovery=Mock(),
            ),
            record_diagnostic=Mock(),
            sync_live_status=Mock(),
            cache_at=0,
        )
        self.control = CollectionControl(self.monitor, factory)
        self.control.start_enabled()

    def test_same_settings_and_capacity_increase_preserve_existing_connection(self):
        worker = self.created[0]
        self.control.configure(2)
        self.control.configure(3)
        self.assertEqual(len(self.created), 1)
        worker.close.assert_not_called()
        self.assertEqual(self.control.snapshot()["max_rooms"], 3)

    def test_pause_while_connection_exits_does_not_restart_disabled_record(self):
        old = self.created[0]
        old.close.side_effect = None
        self.control.set_enabled(self.identifier, False)
        old.thread.is_alive.return_value = False
        self.monitor.capacity.release(self.identifier, old.owner)
        self.control.reconcile()
        self.assertEqual(self.monitor.workers, {})
        self.assertEqual(len(self.created), 1)
        self.assertEqual(
            self.control.missing_status(self.db.streamers()[0])["status"], "paused"
        )

    def test_legacy_duplicate_keeps_both_histories_but_only_one_collector(self):
        with self.db.connection:
            self.db.connection.execute(
                "INSERT INTO streamers(id,web_rid,anchor_id,nickname,url,created_at) VALUES ('legacy','100002','900','合成旧别名','https://live.douyin.com/100002',?)",
                (time.time() + 1,),
            )
        self.control.refresh_aliases()
        self.control.start_enabled()
        self.assertEqual(len(self.db.streamers()), 2)
        self.assertEqual(len(self.created), 1)
        status = self.control.missing_status(
            next(s for s in self.db.streamers() if s["id"] == "legacy")
        )
        self.assertEqual(status["status"], "duplicate")
        self.assertEqual(status["duplicate_of"], self.identifier)

    def test_readding_verified_alias_updates_live_worker_without_replacing_connection(
        self,
    ):
        worker = self.created[0]
        worker.update = Mock()
        self.monitor.control = self.control
        self.monitor.auth = SimpleNamespace(
            credentials=lambda: ("synthetic", "fixture"),
            status=lambda: {"state": "valid", "generation": 1},
        )
        room = {
            **self.room,
            "web_rid": "100002",
            "url": "https://live.douyin.com/100002",
        }
        with patch("live_monitor.collector.GuestDouyinClient") as client:
            client.return_value.public_room.return_value = room
            self.monitor.guest_client = Mock(return_value=client.return_value)
            identifier = Monitor.add(self.monitor, room["url"])
        self.assertEqual(identifier, self.identifier)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(worker.streamer["web_rid"], "100002")
        worker.update.assert_any_call(
            web_rid="100002", url=room["url"], nickname=room["nickname"], avatar=""
        )
        worker.close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
