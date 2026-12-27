"""Fresh identity-matched page evidence must work when the JSON API is empty."""

import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from live_monitor.diagnostic_history import safe_trace
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.sources import DouyinClient, RoomResolutionError
from test_live_status import target
from test_room_resolution import enter, html_room, response


class PageOfflineTests(unittest.TestCase):
    def setUp(self):
        self.client = DouyinClient("sessionid=synthetic-private", "fixture")
        self.sign = patch(
            "live_monitor.sources.signed_params", side_effect=lambda p, ua: p
        )
        self.sign.start()

    def tearDown(self):
        self.sign.stop()
        self.client.close()

    def test_empty_api_valid_offline_page_is_fresh_offline_evidence(self):
        self.client.session.get = Mock(
            side_effect=[response(""), response(html_room(status=4))]
        )
        room = self.client.detect_live_status(target())
        self.assertEqual(room["status"], 4)
        trace = safe_trace(self.client.resolution)
        self.assertEqual(trace["source"], "room_page_offline")
        self.assertEqual(trace["room_status"], 4)
        self.assertNotIn("primary_room_status", trace)
        self.assertEqual(trace["primary_error"], "JSONDecodeError")
        self.assertEqual([r["parse"] for r in trace["requests"]], ["empty_body", "ok"])
        self.assertNotIn("synthetic-private", json.dumps(trace))
        self.assertEqual(self.client.session.get.call_count, 2)

    def test_alternating_sources_remain_offline_without_sticky_previous_state(self):
        auth = SimpleNamespace(
            status=lambda: {"state": "valid", "generation": 1},
            credentials=lambda: ("synthetic-private", "fixture"),
        )
        watcher = LiveStatusWatcher(Mock(), lambda _: None, spacing=0)
        watcher.sync([target()])
        sources = []
        try:
            for i in range(16):
                watcher.entries["a"]["due"] = 0
                pair = (
                    [response(enter(status=4)), response(html_room(status=4))]
                    if i % 2 == 0
                    else [response(""), response(html_room(status=4))]
                )
                self.client.session.get = Mock(side_effect=pair)
                with patch(
                    "live_monitor.live_status.GuestDouyinClient",
                    return_value=self.client,
                ):
                    watcher.check(watcher.take())
                snap = watcher.snapshot("a")
                self.assertEqual(snap["stream_status"], "offline")
                self.assertIsNone(snap["status_check"]["error_code"])
                self.assertLessEqual(watcher.entries["a"]["due"] - time.monotonic(), 15)
                sources.append(snap["status_check"]["source"])
            self.assertEqual(sources[0], "confirmed_offline")
            self.assertEqual(sources[1::2], ["room_page_offline"] * 8)
            self.assertEqual(sources[2::2], ["room_enter_offline"] * 7)
            self.assertEqual(watcher.checks_failed, 0)
            # This fix adopts new valid page evidence, never invents a result
            # from a previous offline check after both sources become empty.
            watcher.entries["a"]["due"] = 0
            self.client.session.get = Mock(side_effect=[response(""), response("")])
            with patch(
                "live_monitor.live_status.GuestDouyinClient", return_value=self.client
            ):
                watcher.check(watcher.take())
            snap = watcher.snapshot("a")
            self.assertEqual(snap["stream_status"], "offline")
            self.assertTrue(snap["status_check"]["using_last_confirmation"])
            watcher.entries["a"]["stream_status_at"] = time.time() - 61
            self.assertEqual(watcher.snapshot("a")["stream_status"], "unknown")
        finally:
            watcher.stop()

    def test_malformed_or_unknown_page_is_never_offline(self):
        for page in ["", "<html>synthetic-private</html>", html_room(status=0)]:
            self.client.session.get = Mock(side_effect=[response(""), response(page)])
            with self.assertRaises(RoomResolutionError):
                self.client.detect_live_status(target())

    def test_wrong_anchor_or_verification_page_is_never_offline(self):
        for page, code in [
            (html_room(status=4, anchor="901"), "room_identity_mismatch"),
            ("<title>验证码中间页</title>", "room_verification_required"),
        ]:
            self.client.session.get = Mock(side_effect=[response(""), response(page)])
            with self.assertRaises(RoomResolutionError) as result:
                self.client.detect_live_status(target())
            self.assertEqual(result.exception.code, code)

    def test_restricted_api_does_not_use_page_to_hide_limit(self):
        for status in [401, 403, 429]:
            self.client.session.get = Mock(return_value=response("", status))
            with self.assertRaises(requests.HTTPError):
                self.client.detect_live_status(target())
            self.assertEqual(self.client.session.get.call_count, 1)

    def test_page_confirmed_offline_can_be_followed_by_current_live(self):
        self.client.session.get = Mock(
            side_effect=[
                response(""),
                response(html_room("801", 4)),
                response(""),
                response(html_room("802", 2)),
            ]
        )
        self.assertEqual(self.client.detect_live_status(target())["status"], 4)
        room = self.client.detect_live_status(target())
        self.assertEqual((room["status"], room["room_id"]), (2, "802"))
        self.assertEqual(self.client.resolution["source"], "room_page")
