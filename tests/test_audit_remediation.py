"""Independent counterexamples from the v0.2.20 audit; disposable data only."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch, MagicMock
import zipfile

from live_monitor.database import Database
from live_monitor.backups import Backups, apply_pending_restore
from live_monitor.vendor.douyin_proto import Common, GiftMessage, GiftStruct, User


class GiftAuditFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.room = dict(
            web_rid="100001",
            anchor_id="900",
            nickname="合成审计",
            url="https://live.douyin.com/100001",
        )
        self.id = self.db.add_streamer(self.room)
        self.db.set_gift_scope(self.id, "room")

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def message(self, n=3, msg=1, group=77, sender=42, recipient=900, at=None):
        return GiftMessage(
            common=Common(room_id=800, msg_id=msg, create_time=int(at or time.time())),
            gift_id=7,
            gift=GiftStruct(id=7, name="合成礼物", diamond_count=99, type=2),
            user=User(id=sender),
            to_user=User(id=recipient),
            group_id=group,
            repeat_count=n,
        )

    def record(self, **kwargs):
        message = self.message(**kwargs)
        return self.db.gift(
            self.id, "800", message, message.common.msg_id, 0, "900", "room"
        )

    def assert_total(self, n):
        for r in [
            self.db.gift_totals(self.id, "800"),
            self.db.today_totals(self.id),
            self.db.reports()["rows"][0],
        ]:
            self.assertEqual((r["quantity"], r["known_diamonds"]), (n, n * 99))

    def test_missing_group_is_linked_to_later_group_and_future_progress(self):
        self.record(group=0)
        self.assertEqual(self.record(group=77), 0)
        self.assertEqual(self.record(n=5, msg=2), 2)
        self.assert_total(5)
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertEqual(self.record(n=5, msg=2), 0)
        self.assert_total(5)
        self.assertEqual(
            self.db.connection.execute("SELECT COUNT(*) FROM gifts").fetchone()[0], 1
        )

    def test_sender_and_recipient_completion_do_not_double_room_income(self):
        for missing in [{"sender": 0}, {"recipient": 0}]:
            with self.subTest(missing=missing):
                group = 80 if "sender" in missing else 81
                self.record(msg=group, group=group, **missing)
                self.assertEqual(self.record(msg=group, group=group), 0)
        self.assert_total(6)
        self.assertEqual(self.db.gift_totals(self.id, "800")["senders"], 1)

    def test_conflicting_known_identity_is_quarantined_not_merged(self):
        self.record()
        self.assertEqual(self.record(sender=43), 0)
        self.assert_total(3)
        self.assertTrue(self.db.today_totals(self.id)["counts_need_review"])

    def test_legitimate_distinct_groups_remain_separate(self):
        self.record(n=99, msg=1, group=77)
        self.record(n=99, msg=2, group=78)
        self.assert_total(198)

    def test_missing_counters_gift_identity_or_future_time_never_become_exact_income(
        self,
    ):
        for index, changes in enumerate(
            [{"n": 0}, {"at": time.time() + 86400 * 400}], 1
        ):
            self.assertEqual(self.record(msg=index, **changes), 0)
        message = self.message(msg=3)
        message.gift_id = 0
        message.gift.id = 0
        self.assertEqual(self.db.gift(self.id, "800", message, 3, 0, "900", "room"), 0)
        self.assert_total(0)
        self.assertTrue(self.db.today_totals(self.id)["counts_need_review"])
        self.assertTrue(self.db.gift_totals(self.id, "800")["review_reasons"])

    def test_old_identifier_uses_current_scope(self):
        self.record(recipient=901)
        self.db.remove_streamer(self.id)
        current = "synthetic-current"
        with self.db.connection:
            self.db.connection.execute(
                "INSERT INTO streamers(id,web_rid,anchor_id,nickname,url,created_at,gift_scope) VALUES(?,?,?,?,?,?,?)",
                (
                    current,
                    "100002",
                    "900",
                    "合成当前",
                    "https://live.douyin.com/100002",
                    time.time(),
                    "anchor",
                ),
            )
        self.assertEqual(self.db.today_totals(self.id)["quantity"], 0)
        self.assertEqual(self.db.gift_totals(self.id, "800")["quantity"], 0)
        self.db.set_gift_scope(current, "room")
        self.assertEqual(self.db.today_totals(self.id)["quantity"], 3)

    def test_history_explicitly_states_first_observation_date_basis(self):
        self.record()
        self.assertEqual(self.db.gift_records(self.id)["date_basis"], "first_observed")

    def test_existing_v020_message_key_history_is_preserved_and_marked_on_upgrade(self):
        self.record(group=0)
        before = [tuple(r) for r in self.db.connection.execute("SELECT * FROM gifts")]
        with self.db.connection:
            self.db.connection.execute(
                "DELETE FROM schema_migrations WHERE name='gift_identity_links'"
            )
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertEqual(
            [tuple(r) for r in self.db.connection.execute("SELECT * FROM gifts")],
            before,
        )
        self.assertTrue(self.db.today_totals(self.id)["counts_need_review"])
        self.assertTrue(self.db.gift_records(self.id)["items"][0]["counts_need_review"])
        self.db.close()
        self.db = Database(self.temp.name)
        self.assertEqual(self.db.today_totals(self.id)["quantity"], 3)


class BackupAuditFixTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = Database(self.root)
        self.backups = Backups(self.root)

    def tearDown(self):
        if self.db:
            self.db.close()
        self.temp.cleanup()

    def test_failed_zip_removes_only_own_partial(self):
        original = zipfile.ZipFile.write

        def fail(archive, *args, **kwargs):
            original(archive, *args, **kwargs)
            raise OSError("synthetic write failure")

        with patch.object(zipfile.ZipFile, "write", fail), self.assertRaises(OSError):
            self.backups.create()
        self.assertEqual(list(self.backups.home.iterdir()), [])

    def test_malformed_manifest_does_not_hide_valid_backups(self):
        self.backups.create()
        for index, body in enumerate(
            [
                [],
                None,
                {"product": "wrong"},
                {"product": "douyin-monitor-database-backup", "created_at": True},
            ]
        ):
            with zipfile.ZipFile(
                self.backups.home / (f"{index:032x}.zip"), "w"
            ) as archive:
                archive.writestr("backup.json", json.dumps(body))
        self.assertEqual(len(self.backups.list()), 1)

    def test_corrupt_stage_never_replaces_current_database(self):
        self.db.set_setting("audit_sentinel", "backup")
        saved = self.backups.create()
        self.db.set_setting("audit_sentinel", "current")
        job = self.backups.stage(saved["id"])
        self.db.close()
        self.db = None
        (self.root / "restore-staging" / job["job_id"] / "monitor.db").write_bytes(
            b"corrupt stage"
        )
        apply_pending_restore(self.root)
        self.db = Database(self.root)
        self.assertEqual(self.db.setting("audit_sentinel"), "current")
        self.assertFalse(
            json.loads((self.root / "restore-result.json").read_text(encoding="utf-8"))[
                "ok"
            ]
        )

    def test_corrupt_final_copy_never_replaces_current_database(self):
        self.db.set_setting("audit_sentinel", "backup")
        saved = self.backups.create()
        self.db.set_setting("audit_sentinel", "current")
        self.backups.stage(saved["id"])
        self.db.close()
        self.db = None
        from live_monitor.backups import shutil

        original = shutil.copy2

        def corrupt(src, dst, *args, **kwargs):
            result = original(src, dst, *args, **kwargs)
            if Path(dst).name == "monitor.db.restore":
                Path(dst).write_bytes(b"corrupt final copy")
            return result

        with patch("live_monitor.backups.shutil.copy2", side_effect=corrupt):
            apply_pending_restore(self.root)
        with closing(sqlite3.connect(self.root / "monitor.db")) as con:
            self.assertEqual(
                json.loads(
                    con.execute(
                        "SELECT value FROM settings WHERE key='audit_sentinel'"
                    ).fetchone()[0]
                ),
                "current",
            )
        self.assertFalse(
            json.loads((self.root / "restore-result.json").read_text(encoding="utf-8"))[
                "ok"
            ]
        )


class LocalBoundaryFixTests(unittest.TestCase):
    def test_compatibility_check_rejects_loss_of_existing_counter_and_review_metadata(
        self,
    ):
        from live_monitor.updater import check_data_directory, UpdateError
        from datetime import datetime

        for table in [
            "gift_counter_baselines",
            "gift_legacy_days",
            "gift_event_links",
            "gift_review_days",
            "schema_migrations",
        ]:
            with self.subTest(table=table), tempfile.TemporaryDirectory() as directory:
                db = Database(directory)
                identifier = db.add_streamer(
                    dict(
                        web_rid="100001",
                        anchor_id="9",
                        nickname="合成元数据",
                        url="https://live.douyin.com/100001",
                    )
                )
                message = GiftMessage(
                    common=Common(room_id=800, msg_id=1, create_time=int(time.time())),
                    gift_id=7,
                    gift=GiftStruct(id=7, diamond_count=100),
                    user=User(id=42),
                    to_user=User(id=9),
                    repeat_count=3,
                )
                db.gift(identifier, "800", message, 1, 0, "9")
                with db.connection:
                    db.connection.execute(
                        "INSERT INTO gift_counter_baselines(event_key,quantity,at) VALUES(?,?,?)",
                        ("synthetic-baseline", 10, time.time()),
                    )
                    db.connection.execute(
                        "INSERT INTO gift_legacy_days VALUES(?,?)",
                        (identifier, datetime.now().date().isoformat()),
                    )
                db.close()
                original = Database

                def damaged(path):
                    result = original(path)
                    with result.connection:
                        result.connection.execute("DELETE FROM " + table)
                    return result

                with (
                    patch("live_monitor.database.Database", side_effect=damaged),
                    self.assertRaises(UpdateError),
                ):
                    check_data_directory(directory)

    def test_page_cannot_be_framed_and_json_body_is_bounded_including_chunked(self):
        from fastapi.testclient import TestClient
        from live_monitor.app import create_app

        with (
            tempfile.TemporaryDirectory() as directory,
            patch("live_monitor.app.Monitor") as monitor,
        ):
            monitor.return_value.view.return_value = {}
            with TestClient(
                create_app(Path(directory)), base_url="http://127.0.0.1"
            ) as client:
                response = client.get("/api/health")
                self.assertEqual(response.headers["x-frame-options"], "DENY")
                self.assertIn(
                    "frame-ancestors 'none'",
                    response.headers["content-security-policy"],
                )
                token = client.get("/api/bootstrap").json()["token"]
                for content in [b"x" * 70000, iter([b"x" * 40000, b"x" * 40000])]:
                    response = client.put(
                        "/api/valuation",
                        headers={
                            "X-App-Token": token,
                            "Content-Type": "application/json",
                        },
                        content=content,
                    )
                    self.assertEqual(response.status_code, 413)

    def test_disk_inventory_distinguishes_database_from_synthetic_profile_and_backup(
        self,
    ):
        from live_monitor.system_status import ResourceSampler

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root)
            (root / "manual-backups").mkdir()
            (root / "manual-backups/example.zip").write_bytes(b"x" * 125)
            (root / "auth/browser").mkdir(parents=True)
            (root / "auth/browser/synthetic-cache").write_bytes(b"x" * 225)
            stats = ResourceSampler(root).view()
            self.assertEqual(
                (
                    stats["storage"]["manual_backup_bytes"],
                    stats["storage"]["browser_profile_bytes"],
                ),
                (125, 225),
            )
            self.assertTrue(stats["storage"]["scan_complete"])
            self.assertIsInstance(stats["storage"]["reusable_database_bytes"], int)
            db.close()

    def test_paused_monitor_exposes_last_sample_without_using_it_as_realtime(self):
        from live_monitor.collector import Monitor
        import threading

        with tempfile.TemporaryDirectory() as directory:
            db = Database(directory)
            identifier = db.add_streamer(
                dict(
                    web_rid="100001",
                    anchor_id="9",
                    nickname="合成",
                    url="https://live.douyin.com/100001",
                )
            )
            db.set_enabled(identifier, False)
            db.snapshot(
                dict(
                    id=identifier,
                    online=101,
                    popularity=1000,
                    supporters=100,
                    room_id="800",
                )
            )
            m = Monitor.__new__(Monitor)
            m.db = db
            m.lock = threading.RLock()
            m.cache = None
            m.cache_at = 0
            m.workers = {}
            m.boards = {}
            m.last_cleanup = None
            m.auth = MagicMock()
            m.auth.status.return_value = {}
            m._collection_control = MagicMock();m._collection_control.gift_status.return_value=('paused','普通监控已暂停')
            m._collection_control.missing_status.return_value = {"status": "paused"}
            m._collection_control.snapshot.return_value = {}
            row = m.view()["streamers"][0]
            self.assertIsNone(row["online"])
            self.assertIsNone(row["popularity"])
            self.assertEqual(row["last_sample"]["online"], 101)
            db.close()
