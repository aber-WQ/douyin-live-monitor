"""An optional page cross-check must not erase a validated offline API result."""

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


class OfflineEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.client = DouyinClient("sessionid=synthetic-private", "fixture")
        self.signer = patch(
            "live_monitor.sources.signed_params", side_effect=lambda p, ua: p
        )
        self.signer.start()

    def tearDown(self):
        self.signer.stop()
        self.client.close()

    def test_offline_api_and_empty_page_remain_offline(self):
        self.client.session.get = Mock(
            side_effect=[response(enter(status=4)), response("")]
        )
        room = self.client.detect_live_status(target())
        self.assertEqual(room["status"], 4)
        self.assertEqual(self.client.resolution["source"], "room_enter_offline")
        trace = safe_trace(self.client.resolution)
        self.assertEqual(trace["primary_room_status"], 4)
        self.assertEqual(trace["room_status"], 4)
        self.assertEqual(trace["secondary_reason"], "room_metadata_unavailable")
        self.assertEqual(trace["requests"][1]["parse"], "metadata_missing")
        self.assertNotIn("synthetic-private", json.dumps(trace))
        self.assertEqual(self.client.session.get.call_count, 2)

    def test_page_timeout_does_not_erase_offline_api(self):
        self.client.session.get = Mock(
            side_effect=[
                response(enter(status=4)),
                requests.ReadTimeout("synthetic-private"),
            ]
        )
        self.assertEqual(self.client.detect_live_status(target())["status"], 4)
        self.assertEqual(
            safe_trace(self.client.resolution)["secondary_error"], "ReadTimeout"
        )
        self.assertNotIn(
            "synthetic-private", json.dumps(safe_trace(self.client.resolution))
        )

    def test_current_live_page_still_overrides_old_offline_api(self):
        self.client.session.get = Mock(
            side_effect=[response(enter("800", 4)), response(html_room("802", 2))]
        )
        room = self.client.detect_live_status(target())
        self.assertEqual((room["status"], room["room_id"]), (2, "802"))
        self.assertEqual(self.client.resolution["source"], "room_page")
        self.assertEqual(safe_trace(self.client.resolution)["primary_room_status"], 4)
        self.assertEqual(safe_trace(self.client.resolution)["room_status"], 2)

    def test_empty_or_invalid_primary_can_use_valid_offline_page(self):
        for primary in ["", {"status_code": 0, "data": {}}, enter(status=0)]:
            with self.subTest(primary=primary):
                self.client.session.get = Mock(
                    side_effect=[response(primary), response(html_room(status=4))]
                )
                self.assertEqual(self.client.detect_live_status(target())["status"], 4)
                self.assertEqual(self.client.resolution["source"], "room_page_offline")

    def test_identity_conflicts_never_degrade_to_offline(self):
        for responses in [
            [response(enter(status=4, anchor="901"))],
            [response(enter(status=4)), response(html_room(status=4, anchor="901"))],
        ]:
            self.client.session.get = Mock(side_effect=responses)
            with self.assertRaises(RoomResolutionError) as error:
                self.client.detect_live_status(target())
            self.assertEqual(error.exception.code, "room_identity_mismatch")

    def test_rate_limit_and_permission_failure_are_not_hidden(self):
        for code in [401, 403, 429]:
            self.client.session.get = Mock(
                side_effect=[
                    response(enter(status=4)),
                    response("", code, {"Retry-After": "180"}),
                ]
            )
            with self.assertRaises(requests.HTTPError):
                self.client.detect_live_status(target())
            self.assertEqual(self.client.session.get.call_count, 2)

    def test_single_offline_api_and_verification_page_retain_verification_request(self):
        self.client.session.get = Mock(
            side_effect=[
                response(enter(status=4)),
                response("<title>验证码中间页</title>"),
            ]
        )
        with self.assertRaises(RoomResolutionError) as error:
            self.client.detect_live_status(target())
        self.assertEqual(error.exception.code, "room_verification_required")

    def test_scheduler_recovers_from_error_without_two_minute_offline_backoff(self):
        auth = SimpleNamespace(
            status=lambda: {"state": "valid", "generation": 1},
            credentials=lambda: ("synthetic-private", "fixture"),
        )
        watcher = LiveStatusWatcher(Mock(), lambda identifier: None, spacing=0)
        watcher.sync([target()])
        try:
            self.client.session.get = Mock(side_effect=[response(""), response("")])
            with patch(
                "live_monitor.live_status.GuestDouyinClient", return_value=self.client
            ):
                watcher.check(watcher.take())
            self.assertEqual(watcher.snapshot("a")["stream_status"], "unknown")
            watcher.entries["a"]["due"] = 0
            self.client.session.get = Mock(
                side_effect=[response(enter(status=4)), response("")]
            )
            with patch(
                "live_monitor.live_status.GuestDouyinClient", return_value=self.client
            ):
                watcher.check(watcher.take())
            snap = watcher.snapshot("a")
            self.assertEqual(snap["stream_status"], "offline")
            self.assertIsNone(snap["status_check"]["error_code"])
            self.assertEqual(snap["status_check"]["source"], "room_enter_offline")
            self.assertLessEqual(watcher.entries["a"]["due"] - time.monotonic(), 15)
            self.assertEqual(watcher.entries["a"]["failures"], 0)
            self.assertEqual(watcher.checks_failed, 1)
        finally:
            watcher.stop()

    def test_missing_page_then_new_live_api_is_detected_on_next_check(self):
        self.client.session.get = Mock(
            side_effect=[
                response(enter(status=4)),
                response(""),
                response(enter("802", 2)),
            ]
        )
        self.assertEqual(self.client.detect_live_status(target())["status"], 4)
        live = self.client.detect_live_status(target())
        self.assertEqual((live["status"], live["room_id"]), (2, "802"))
        self.assertNotIn("secondary_reason", self.client.resolution)
        self.assertEqual(self.client.session.get.call_count, 3)
