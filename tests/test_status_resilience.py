"""Transient metadata outages must preserve bounded evidence, not manufacture it."""

import json
import tempfile
import threading
import time
import unittest
from http.client import HTTPMessage
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from requests.adapters import BaseAdapter

from live_monitor.diagnostic_history import DiagnosticHistory, safe_trace
from live_monitor.collector import Monitor, RoomWorker
from live_monitor.database import Database
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.message_api import MessageAPI
from live_monitor.sources import DouyinClient, RoomResolutionError
from test_live_status import live_room, target
from test_room_resolution import html_room, response


def empty_trace():
    return {
        "stage": "status_page",
        "http_requests": 2,
        "requests": [
            {
                "http_status": 200,
                "body_bytes": 0,
                "body_kind": "empty",
                "parse": "empty_body",
            },
            {
                "http_status": 200,
                "body_bytes": 0,
                "body_kind": "empty",
                "parse": "metadata_missing",
            },
        ],
    }


class StatusResilienceTests(unittest.TestCase):
    def setUp(self):
        self.clock = 3000.0
        self.generation = 1
        self.auth = SimpleNamespace(
            status=lambda: {"state": "valid", "generation": self.generation},
            credentials=lambda: ("synthetic-private", "fixture"),
        )
        self.events = []
        self.w = LiveStatusWatcher(
            Mock(),
            Mock(return_value=None),
            spacing=0,
            event_sink=lambda **event: self.events.append(event),
        )
        self.w.sync([target()])
        self.timer = patch(
            "live_monitor.live_status.time.time", side_effect=lambda: self.clock
        )
        self.timer.start()

    def tearDown(self):
        self.timer.stop()
        self.w.stop()

    def check(self, room=None, error=None, trace=None):
        self.w.entries["a"]["due"] = 0
        source = Mock(resolution=trace or {"source": "room_enter"})
        source.detect_live_status = Mock(return_value=room, side_effect=error)
        self.w.local.client = source
        with patch("live_monitor.live_status.GuestDouyinClient", return_value=source):
            self.w.check(self.w.take())
        return self.w.snapshot("a", include_trace=True)

    def empty(self):
        return self.check(
            error=RoomResolutionError("room_response_empty"), trace=empty_trace()
        )

    def test_recent_offline_confirmation_survives_one_empty_check_without_new_timestamp(
        self,
    ):
        self.check(room=live_room(status=4))
        self.clock += 44
        snap = self.empty()
        self.assertEqual(snap["stream_status"], "offline")
        self.assertEqual(snap["stream_status_at"], 3000)
        self.assertEqual(snap["status_check"]["checked_at"], 3000)
        self.assertTrue(snap["status_check"]["using_last_confirmation"])
        self.assertEqual(snap["status_check"]["last_confirmed_status"], "offline")
        self.assertEqual(snap["status_check"]["error_code"], "room_response_empty")
        self.assertTrue(snap["last_failure"]["active"])
        self.assertIsNone(self.w.live_room("a"))

    def test_confirmation_expires_after_sixty_seconds_even_without_another_request(
        self,
    ):
        self.check(room=live_room(status=4))
        self.clock += 20
        self.empty()
        self.clock = 3061
        snap = self.w.snapshot("a")
        self.assertEqual(snap["stream_status"], "unknown")
        self.assertFalse(snap["status_check"]["using_last_confirmation"])
        self.assertEqual(snap["status_check"]["last_confirmed_status"], "offline")
        self.assertEqual(snap["status_check"]["checked_at"], 3000)

    def test_empty_responses_do_not_extend_interval_to_two_minutes(self):
        for _ in range(8):
            snap = self.empty()
            self.assertEqual(snap["stream_status"], "unknown")
            self.assertLessEqual(self.w.entries["a"]["due"] - time.monotonic(), 15)
            self.clock += 15
        self.assertEqual(self.w.checks_failed, 8)

    def test_recovery_marks_history_resolved_without_losing_original_trace(self):
        self.empty()
        self.clock += 15
        snap = self.check(room=live_room())
        self.assertEqual(snap["stream_status"], "live")
        self.assertIsNone(snap["status_check"]["error_code"])
        self.assertFalse(snap["last_failure"]["active"])
        self.assertEqual(snap["last_failure"]["recovered_at"], self.clock)
        self.assertEqual(snap["last_failure"]["trace"]["requests"][0]["body_bytes"], 0)

    def test_restricted_or_conflicting_result_never_reuses_cached_offline(self):
        for code in [
            "room_identity_mismatch",
            "room_verification_required",
            "login_required",
        ]:
            self.check(room=live_room(status=4))
            snap = self.check(error=RoomResolutionError(code))
            self.assertEqual(snap["stream_status"], "unknown")
            self.assertFalse(snap["status_check"]["using_last_confirmation"])

    def test_rate_limit_keeps_server_delay_and_invalidates_cached_status(self):
        self.check(room=live_room(status=4))
        error = requests.HTTPError(response=response("", 429, {"Retry-After": "180"}))
        snap = self.check(error=error)
        self.assertEqual(snap["stream_status"], "unknown")
        self.assertEqual(snap["status_check"]["error_code"], "http_rate_limited")
        self.assertGreaterEqual(self.w.entries["a"]["due"] - time.monotonic(), 179)
        self.assertGreaterEqual(self.w.request("a")["retry_after"], 179)

    def test_cached_live_evidence_is_display_only_not_a_new_connection_target(self):
        self.check(room=live_room())
        self.clock += 15
        snap = self.empty()
        self.assertEqual(snap["stream_status"], "live")
        self.assertTrue(snap["status_check"]["using_last_confirmation"])
        self.assertIsNone(self.w.live_room("a"))

    def test_account_change_cannot_clear_guest_confirmation_or_failure_history(self):
        self.check(room=live_room(status=4))
        self.empty()
        before = self.w.snapshot("a", include_trace=True)
        self.generation += 1
        snap = self.w.snapshot("a", include_trace=True)
        self.assertEqual(snap, before)
        self.assertTrue(snap["last_failure"]["active"])

    def test_live_message_recovery_does_not_report_http_error_as_current(self):
        self.w.evidence = Mock(side_effect=[None, live_room()])
        snap = self.check(error=requests.ReadTimeout("synthetic-private"))
        self.assertEqual(snap["stream_status"], "live")
        self.assertIsNone(snap["status_check"]["error_code"])
        self.assertIsNone(self.events[-1]["error_type"])


class CookieRefreshAdapter(BaseAdapter):
    def __init__(self):
        self.requests = []

    def send(self, request, **kwargs):
        self.requests.append(request)
        result = response("")
        result.request, result.url = request, request.url
        headers = HTTPMessage()
        if len(self.requests) == 1:
            for name, value in [
                ("ttwid", "synthetic-refreshed"),
                ("__ac_nonce", "synthetic-nonce"),
            ]:
                headers.add_header(
                    "Set-Cookie", f"{name}={value}; Domain=.douyin.com; Path=/; Secure"
                )
                result.cookies.set(name, value, domain=".douyin.com", path="/")
        elif "ttwid=synthetic-refreshed" in request.headers.get(
            "Cookie", ""
        ) and "__ac_nonce=synthetic-nonce" in request.headers.get("Cookie", ""):
            result._content = html_room(status=4).encode()
        result.raw = SimpleNamespace(_original_response=SimpleNamespace(msg=headers))
        return result

    def close(self):
        pass


class MetadataCookieTests(unittest.TestCase):
    def test_real_session_applies_response_cookies_to_page_fallback(self):
        client = DouyinClient(
            "sessionid=synthetic-private; ttwid=synthetic-older", "fixture"
        )
        adapter = CookieRefreshAdapter()
        client.session.mount("https://", adapter)
        try:
            with patch(
                "live_monitor.sources.signed_params", side_effect=lambda p, ua: p
            ):
                room = client.detect_live_status(target())
            self.assertEqual(room["status"], 4)
            self.assertNotIn("Cookie", client.session.headers)
            self.assertEqual(len(adapter.requests), 2)
            trace = safe_trace(client.resolution)
            self.assertEqual(trace["requests"][0]["cookie_updates"], 2)
            self.assertTrue(trace["requests"][0]["challenge_cookie_received"])
            self.assertNotIn("synthetic-", json.dumps(trace))
            api = MessageAPI(client, room, viewer_id="123456789")
            cookie = api.websocket_cookie(
                "wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/"
            )
            self.assertTrue(
                cookie.startswith(
                    "sessionid=synthetic-private; ttwid=synthetic-refreshed"
                )
            )
            self.assertIn("__ac_nonce=synthetic-nonce", cookie)
        finally:
            client.close()

    def test_session_cookie_scope_does_not_leak_to_other_share_domains(self):
        client = DouyinClient("sessionid=synthetic-private", "fixture")
        try:
            request = client.session.prepare_request(
                requests.Request("GET", "https://webcast.amemv.com/")
            )
            self.assertNotIn("Cookie", request.headers)
        finally:
            client.close()


class DiagnosticTimingTests(unittest.TestCase):
    def test_merged_events_keep_latest_latency_with_latest_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            history = DiagnosticHistory(directory)
            history.logger = Mock()
            with patch("live_monitor.diagnostic_history.time.time", return_value=5000):
                history.record(
                    phase="status_check",
                    outcome="unknown",
                    reason_code="room_metadata_unavailable",
                    elapsed_ms=421,
                    retry_seconds=30,
                    trace={"total_elapsed_ms": 421},
                )
            with patch("live_monitor.diagnostic_history.time.time", return_value=5010):
                history.record(
                    phase="status_check",
                    outcome="unknown",
                    reason_code="room_metadata_unavailable",
                    elapsed_ms=250,
                    retry_seconds=60,
                    trace={"total_elapsed_ms": 250},
                )
            event = history.recent()[0]
            self.assertEqual(event["repeat_count"], 2)
            self.assertEqual(event["at"], 5000)
            self.assertEqual(event["last_at"], 5010)
            self.assertEqual(event["elapsed_ms"], event["trace"]["total_elapsed_ms"])
            self.assertEqual(event["retry_seconds"], 60)

    def test_cached_display_does_not_hide_gift_gap_and_recovery_closes_it(self):
        from monitor_fixture import fixture_monitor, confirm

        with fixture_monitor() as (m, key):
            confirm(m, key)
            worker = RoomWorker(m, m.db.streamers()[0])
            m.workers[key] = worker
            worker.update(
                status="reconnecting",
                last_error="UnknownLiveStatus",
                last_error_code="room_response_empty",
            )
            self.assertEqual(m.public.row(key).view()["stream_status"], "live")
            self.assertEqual(
                m.db.interruptions()["items"][0]["kind"], "connection_error"
            )
            worker.update(status="live", last_error=None, last_error_code=None)
            self.assertIsNotNone(m.db.interruptions()["items"][0]["end_at"])
