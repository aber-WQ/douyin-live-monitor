"""Display assumptions persist separately; current-hour curves exclude stale totals."""

import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from live_monitor.database import Database
from live_monitor.collector import Monitor
from live_monitor.valuation import (
    DEFAULT_VALUATION,
    normalize_valuation,
    valuation_settings,
)


class DisplayDataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.identifier = self.db.add_streamer(
            {
                "web_rid": "100001",
                "anchor_id": "900",
                "nickname": "合成主播",
                "url": "https://live.douyin.com/100001",
            }
        )

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_valuation_persists_without_changing_streamer_or_salt_and_unknown_tax_is_not_zero(
        self,
    ):
        before = self.db.streamers()
        salt = self.db.salt
        m = Monitor.__new__(Monitor)
        m.db = self.db
        m.cache_at = 100
        result = m.configure_valuation(
            {
                "diamonds_per_yuan": "10.0000",
                "platform_fee_percent": "50",
                "effective_tax_percent": None,
            }
        )
        self.assertEqual(result, DEFAULT_VALUATION)
        self.assertEqual(m.cache_at, 0)
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertIsNone(valuation_settings(self.db)["effective_tax_percent"])
        m.db = self.db
        m.configure_valuation({**result, "effective_tax_percent": "0"})
        self.assertEqual(valuation_settings(self.db)["effective_tax_percent"], "0")
        self.assertEqual(self.db.streamers(), before)
        self.assertEqual(self.db.salt, salt)

    def test_invalid_nonfinite_negative_and_out_of_range_assumptions_do_not_write(self):
        for key, values in {
            "diamonds_per_yuan": [
                "0",
                "-1",
                "NaN",
                "Infinity",
                "1e2",
                "1000001",
                "1.00001",
                10,
            ],
            "platform_fee_percent": ["101", "-1", True],
            "effective_tax_percent": ["101", "NaN", ""],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    normalize_valuation({**DEFAULT_VALUATION, key: value})
        self.assertEqual(self.db.setting("valuation", {}), {})
        self.db.set_setting("valuation", {"effective_tax_percent": "NaN"})
        self.assertEqual(valuation_settings(self.db), DEFAULT_VALUATION)

    def test_current_hour_drops_previous_hour_and_future_samples_and_masks_stale_hourly_values(
        self,
    ):
        hour = int(time.time() // 3600) * 3600
        rows = [
            (hour - 10, hour - 3600, 10000000, 80000, 10),
            (hour + 1, hour - 3600, 10000000, 80000, 11),
            (hour + 15, hour, 100, 2, 12),
            (hour + 60, hour, 99999999, 99999, 13),
        ]
        with self.db.connection:
            self.db.connection.executemany(
                "INSERT INTO snapshots(streamer_id,room_id,at,hour_start,popularity,supporters,online) VALUES (?,?,?,?,?,?,?)",
                [(self.identifier, "r", *row) for row in rows],
            )
        with patch("time.time", return_value=hour + 30):
            result = self.db.trends([self.identifier], 1, "current_hour")
            legacy = self.db.trends([self.identifier], 1)
        self.assertEqual(result["from"], hour)
        self.assertEqual(result["to"], hour + 30)
        points = result["series"][0]["points"]
        self.assertEqual([p["popularity"] for p in points], [None, 100])
        self.assertEqual([p["supporters"] for p in points], [None, 2])
        self.assertEqual([p["online"] for p in points], [11, 12])
        self.assertTrue(
            any(p["popularity"] == 10000000 for p in legacy["series"][0]["points"])
        )
        self.assertEqual(
            self.db.connection.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0],
            4,
        )

    def test_new_hour_range_recomputes_without_deleting_previous_samples(self):
        hour = int(time.time() // 3600) * 3600
        with patch("time.time", return_value=hour + 3599):
            old = self.db.trends([self.identifier], 1, "current_hour")
        with patch("time.time", return_value=hour + 3601):
            new = self.db.trends([self.identifier], 1, "current_hour")
        self.assertEqual(new["from"] - old["from"], 3600)
        with patch("time.time", return_value=hour + 3601):
            short = self.db.trends([self.identifier], 1, "15m")
        self.assertEqual(short["to"] - short["from"], 900)

    def test_valuation_mutation_api_requires_token_and_valid_input(self):
        from fastapi.testclient import TestClient
        from live_monitor.app import create_app

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("live_monitor.app.Monitor") as m,
        ):
            m.return_value.view.return_value = {"streamers": []}
            m.return_value.configure_valuation.side_effect = normalize_valuation
            with TestClient(create_app(directory, 18846)) as client:
                host = {"Host": "127.0.0.1"}
                token = client.get("/api/bootstrap", headers=host).json()["token"]
                self.assertEqual(
                    client.put(
                        "/api/valuation", headers=host, json=DEFAULT_VALUATION
                    ).status_code,
                    403,
                )
                headers = {**host, "X-App-Token": token}
                self.assertEqual(
                    client.put(
                        "/api/valuation", headers=headers, json=DEFAULT_VALUATION
                    ).json(),
                    DEFAULT_VALUATION,
                )
                self.assertEqual(
                    client.put(
                        "/api/valuation",
                        headers=headers,
                        json={**DEFAULT_VALUATION, "effective_tax_percent": "101"},
                    ).status_code,
                    400,
                )


if __name__ == "__main__":
    unittest.main()
