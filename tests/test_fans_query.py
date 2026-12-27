"""Guest reference-card correctness, failure semantics and bounded operations."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from live_monitor.fans_query import (
    FansClient,
    FansQueries,
    FansQueryError,
    GuestSession,
    allowed_url,
    card_result,
    numeric_id,
)

TARGET = {"uid": "123450", "sec_uid": "MS4wLjABabcdefghijk"}
ANCHOR = {"anchor_id": "234560", "nickname": "合成参照主播"}


def card(level=16, owner="234560", uid="123450"):
    return {
        "status_code": 0,
        "data": {
            "user_data": {"id": uid, "sec_uid": TARGET["sec_uid"]},
            "user_profile": {
                "base_info": {"id": uid, "sec_uid": TARGET["sec_uid"]},
                "fans_club": {
                    "data": {
                        "anchor_id": owner,
                        "level": level,
                        "club_name": "合成灯牌",
                        "user_fans_club_status": 1,
                    }
                },
                "subscribe_info": {"is_member": True},
            },
        },
    }


class CardTests(unittest.TestCase):
    def test_both_identities_required_for_level(self):
        row = card_result(card(), TARGET, ANCHOR)
        self.assertEqual((row["state"], row["level"]), ("found", 16))

    def test_wrong_target_and_conflicting_base_are_rejected(self):
        for body in [card(uid="999990"), card()]:
            body["data"]["user_data"]["id"] = "999990"
            with self.assertRaises(FansQueryError) as raised:
                card_result(body, TARGET, ANCHOR)
            self.assertEqual(raised.exception.code, "target_mismatch")

    def test_wrong_anchor_missing_default_and_non_integer_are_unknown(self):
        bodies = [
            card(owner="999990"),
            card(level=0),
            card(level="16"),
            card(level=True),
        ]
        missing = card()
        missing["data"]["user_profile"]["fans_club"] = {}
        bodies.append(missing)
        for body in bodies:
            row = card_result(body, TARGET, ANCHOR)
            self.assertEqual(row["state"], "unknown")
            self.assertIsNone(row["level"])

    def test_membership_and_money_not_inferred_from_other_fields(self):
        row = card_result(card(), TARGET, ANCHOR)
        self.assertIs(row["membership"], True)
        for key in ["membership_period", "star_guard", "contribution"]:
            self.assertIsNone(row[key])

    def test_only_verified_contextual_membership_boolean_is_used(self):
        b = card()
        b["data"]["user_profile"]["subscribe_info"]["is_member"] = False
        b["data"]["user_data"]["subscribe"] = {"is_member": True}
        self.assertIs(card_result(b, TARGET, ANCHOR)["membership"], False)
        for value in ["true", 1, None]:
            b["data"]["user_profile"]["subscribe_info"]["is_member"] = value
            self.assertIsNone(card_result(b, TARGET, ANCHOR)["membership"])
        b = card(owner="999990")
        self.assertIsNone(card_result(b, TARGET, ANCHOR)["membership"])

    def test_platform_success_requires_integer_zero(self):
        for code in [False, "0", None, 10011]:
            body = card()
            body["status_code"] = code
            with self.assertRaises(FansQueryError):
                card_result(body, TARGET, ANCHOR)


class Response:
    def __init__(self, body, status=200, location=None):
        self.body = body if isinstance(body, str) else json.dumps(body)
        self.status_code = status
        self.is_redirect = bool(location)
        self.headers = {"Location": location} if location else {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, size):
        yield self.body.encode()


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.sign = patch(
            "live_monitor.fans_query.signed_params", side_effect=lambda p, a: p
        )
        self.sign.start()

    def tearDown(self):
        self.sign.stop()

    def client(self, responses):
        session = Session(responses)
        c = FansClient(session=session)
        # Tests use no wall-clock pacing; production retains the interval.
        original = c.get

        def fast(*args, **kwargs):
            c.last_request = float("-inf")
            return original(*args, **kwargs)

        c.get = fast
        return c, session

    def test_complete_guest_query_has_three_requests_and_no_auth(self):
        identity = {
            "status_code": 0,
            "data": {**TARGET, "id": TARGET["uid"], "pay_grade": {"level": 40}},
        }
        c, s = self.client(
            [Response("<html></html>"), Response(identity), Response(card())]
        )
        result = c.query("https://www.douyin.com/user/" + TARGET["sec_uid"], [ANCHOR])
        self.assertEqual(result["request_count"], 3)
        self.assertFalse(result["used_login_session"])
        self.assertEqual(result["results"][0]["level"], 16)
        self.assertEqual(result["person"]["wealth_level"], 40)
        self.assertTrue(all(x[1]["allow_redirects"] is False for x in s.calls))

    def test_douyin_handle_is_not_numeric_uid_or_nickname(self):
        c, _ = self.client(
            [
                Response(
                    {
                        "status_code": 0,
                        "user_info": {
                            "uid": "999990",
                            "nickname": "123450",
                            "unique_id": "other",
                        },
                    }
                )
            ]
        )
        with self.assertRaises(FansQueryError) as error:
            c.resolve_person("123450")
        self.assertEqual(error.exception.code, "handle_unresolved")

    def test_handle_exact_match_can_resolve_sec_without_guessing_uid(self):
        c, _ = self.client(
            [
                Response(
                    {
                        "status_code": 0,
                        "user_info": {
                            "sec_uid": TARGET["sec_uid"],
                            "unique_id": "test_name",
                        },
                    }
                )
            ]
        )
        self.assertEqual(c.resolve_person("test_name")["sec_uid"], TARGET["sec_uid"])

    def test_shortlink_refuses_external_or_private_host_redirect(self):
        for url in [
            "https://evil.example/user/123450",
            "http://127.0.0.1/",
            "https://douyin.com.evil.example/",
        ]:
            c, s = self.client([Response("", 302, url)])
            with self.assertRaises(FansQueryError):
                c.resolve_person("https://v.douyin.com/test/")
            self.assertEqual(len(s.calls), 1)

    def test_challenge_rate_limit_and_bad_json_stay_failures(self):
        for response, code in [
            (Response("验证码中间页"), "verification_required"),
            (Response("", 429), "platform_restricted"),
            (Response(""), "invalid_response"),
        ]:
            c, _ = self.client([response])
            with self.assertRaises(FansQueryError) as error:
                c.json("https://live.douyin.com/webcast/user/")
            self.assertEqual(error.exception.code, code)

    def test_missing_anchor_cancel_request_and_byte_limits(self):
        c, s = self.client([])
        with self.assertRaises(FansQueryError):
            c.query("123450", [])
        self.assertEqual(len(s.calls), 0)
        c.cancelled = lambda: True
        with self.assertRaises(FansQueryError):
            c.get("https://live.douyin.com/")
        c.cancelled = lambda: False
        c.requests = c.MAX_REQUESTS
        with self.assertRaises(FansQueryError):
            c.get("https://live.douyin.com/")
        c, s = self.client([Response("0123456789")])
        c.MAX_BYTES = 5
        with self.assertRaises(FansQueryError):
            c.get("https://live.douyin.com/")

    def test_initial_guest_session_has_no_login_or_environment_proxy(self):
        s = GuestSession()
        try:
            self.assertFalse(s.trust_env)
            self.assertFalse(s.cookies)
            self.assertNotIn("Cookie", s.headers)
        finally:
            s.close()

    def test_url_and_id_boundaries(self):
        for url in [
            "http://live.douyin.com/",
            "https://a@live.douyin.com/",
            "https://localhost/",
            "https://live.douyin.com:444/",
        ]:
            self.assertFalse(allowed_url(url))
        self.assertTrue(allowed_url("https://www.iesdouyin.com/share/user/123450"))
        for value in [0, True, "111111", "123", "1e10"]:
            self.assertFalse(numeric_id(value))


class ServiceTests(unittest.TestCase):
    def test_unknown_anchor_concurrency_cooldown_and_cleanup(self):
        db = MagicMock()
        db.streamers.return_value = [{"id": "known", **ANCHOR}]
        service = FansQueries(db)
        with patch("live_monitor.fans_query.FansClient") as factory:
            with self.assertRaises(FansQueryError):
                service.query("123450", ["missing"])
            factory.assert_not_called()
            factory.return_value.query.return_value = {"coverage": "selected_anchors"}
            service.query("123450", ["known"])
            factory.return_value.close.assert_called_once()
            with self.assertRaises(FansQueryError) as error:
                service.query("123450", ["known"])
            self.assertEqual(error.exception.code, "query_cooldown")
            service.last_started = float("-inf")
            service.lock.acquire()
            try:
                with self.assertRaises(FansQueryError):
                    service.query("123450", ["known"])
            finally:
                service.lock.release()

    def test_api_guard_validation_and_structured_failure(self):
        from fastapi.testclient import TestClient
        from live_monitor.app import create_app

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("live_monitor.app.Monitor") as monitor,
        ):
            monitor.return_value.view.return_value = {}
            app = create_app(Path(directory))
            with TestClient(app, base_url="http://127.0.0.1") as client:
                payload = {"target": "123450", "anchor_ids": []}
                self.assertEqual(
                    client.post("/api/fans/query", json=payload).status_code, 403
                )
                token = client.get("/api/bootstrap").json()["token"]
                headers = {"X-App-Token": token}
                response = client.post("/api/fans/query", json=payload, headers=headers)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["detail"]["code"], "anchor_required")
                self.assertEqual(
                    client.post(
                        "/api/fans/query",
                        json={**payload, "anchor_ids": ["a"] * 6},
                        headers=headers,
                    ).status_code,
                    422,
                )
                with patch.object(
                    app.state.fans_queries,
                    "query",
                    return_value={"results": [], "used_login_session": False},
                ):
                    self.assertFalse(
                        client.post(
                            "/api/fans/query", json=payload, headers=headers
                        ).json()["used_login_session"]
                    )


if __name__ == "__main__":
    unittest.main()
