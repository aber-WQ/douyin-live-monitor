"""Cross-component invariants from the 0.2.32.11 field audit. No network access."""

import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from contextlib import closing
from types import SimpleNamespace as NS

import test_pk_monitor as pk
import test_message_api as messages
from test_pk_monitor import NOW, ROOM, frame, BattleFinish, decode_pk
from live_monitor import backups
from live_monitor.signing import signer
from live_monitor.collector import Monitor
from live_monitor.rank_poll import normalize_rank
from live_monitor.sources import RankSourceError
from live_monitor.database import Database
from live_monitor.fan_club_rank import FanClubSnapshotCapture
from live_monitor.hourly_metrics import fields
from live_monitor.health import monitor_health
from monitor_fixture import ROOM as R, fixture_monitor, confirm
from live_monitor.vendor.douyin_proto import Common, LikeMessage
from live_monitor.reporting import day_key, day_start


class RevisionContracts(unittest.TestCase):
    def fixture(self, kind):
        h = kind()
        h.setUp()
        self.addCleanup(h.tearDown)
        return h

    def test_finish_version_and_late_room(self):
        h = self.fixture(pk.PKMonitorTests)
        h.observe()
        history = []
        for sec, revision, score in [(302, 12, 2314567), (300, 10, 1200000)]:
            pkt = frame("finish", at=NOW + sec, score=score)
            m = BattleFinish().parse(pkt.payload)
            m.scores[0].score_version = revision
            m.scores[0].new_score_open = True
            pkt.payload = bytes(m)
            at = NOW + 310 + len(history)
            x = decode_pk(pkt, ROOM, at)
            accepted = h.monitor.observe(h.streamer, ROOM, x, NOW - 2, at)
            record = h.monitor.storage.get("100", "200", "300")
            summary = h.monitor.storage.session_summary("100", "200")
            history.append(
                dict(
                    sec=sec,
                    incoming_rev=revision,
                    incoming_score=score,
                    accepted=accepted,
                    saved=record["own_score"],
                    total=summary["cumulative_score"],
                    rounds=summary["rounds"],
                )
            )
        self.assertEqual([r["saved"] for r in history], ["2314567", "2314567"])
        self.assertEqual(history[-1]["total"], "2314567")
        second = {**ROOM, "room_id": "201"}
        from live_monitor.pk_protocol import BattleStart

        start = frame("start", battle=301, at=NOW + 315)
        raw = BattleStart().parse(start.payload)
        raw.common.room_id = 201
        raw.settings.start_time_ms = int((NOW + 315) * 1000)
        start.payload = bytes(raw)
        h.monitor.observe(
            h.streamer,
            second,
            decode_pk(start, second, NOW + 315),
            NOW + 312,
            NOW + 315,
        )
        initial = h.monitor.snapshot(h.streamer, "201", detail=True)["current"]["state"]
        dup = h.observe("finish", at=NOW + 300, score=1200000)
        self.assertFalse(dup)
        self.assertEqual(initial, "active")
        self.assertEqual(
            h.monitor.snapshot(h.streamer, "201", detail=True)["current"]["state"],
            initial,
        )

    def test_history_is_side_effect_free_during_new_settlement(self):
        h = self.fixture(pk.PKMonitorTests)
        e = {}
        h.observe()
        h.observe("finish", at=NOW + 300, score=1200000)
        storage = h.monitor.storage
        r = storage.get("100", "200", "300")
        r["result"] = "unknown"
        for p in r["players"]:
            p.pop("result", None)
        storage.save(r)

        def snapshot():
            sr = h.db.connection.execute(
                "SELECT own_score,result,updated_at FROM pk_rounds WHERE battle_id='300'"
            ).fetchone()
            return list(sr)

        e["read_write_interleave"] = {"legacy_unknown": snapshot()}
        repair = storage._repair

        def newer_then_repair(row):
            h.observe("finish", at=NOW + 303, score=2314567)
            e["read_write_interleave"]["observed_new_finish"] = snapshot()
            return repair(row)

        with patch.object(storage, "_repair", side_effect=newer_then_repair):
            storage.history()
        e["read_write_interleave"]["after_history"] = snapshot()
        self.assertEqual(
            e["read_write_interleave"]["observed_new_finish"],
            e["read_write_interleave"]["after_history"],
        )
        self.assertEqual(snapshot()[0], "2314567")

    def test_backup_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as td, closing(Database(td)) as db:
            b = backups.Backups(td)
            db.add_streamer(R)
            info = b.create()
            with patch.object(backups, "MAX_DATABASE", info["database_bytes"] - 1):
                with self.assertRaises(backups.BackupError):
                    b.create()
                self.assertEqual(len(b.list()), 1)
                self.assertTrue(b.list()[0]["oversized"])

    def test_ack_survives_process_loss_and_replay(self):
        h = self.fixture(messages.MessageSocketContracts)
        item = h.payload()
        h.stream._received(h.ws, item)
        self.assertTrue(h.ws.send.called)
        with tempfile.TemporaryDirectory() as directory:
            with closing(sqlite3.connect(Path(directory) / "monitor.db")) as conn:
                h.db.connection.backup(conn)
            with closing(Database(directory)) as cold:
                h.worker.manager.db = cold
                try:
                    h.stream._received(h.ws, item)
                    cold.commit_gift_minutes()
                    cold.commit_gift_minutes()
                    for table, column in [
                        ("gifts", "quantity"),
                        ("daily_gifts", "quantity"),
                        ("audience_minutes", "gift_quantity"),
                        ("audience_sessions", "gift_quantity"),
                    ]:
                        self.assertEqual(
                            cold.connection.execute(
                                f"select sum({column}) from {table}"
                            ).fetchone()[0],
                            2,
                        )
                finally:
                    h.worker.manager.db = h.db

    def test_rank_hole_preserves_native_position(self):
        bad = {"rank": 1, "user": {"id_str": "12", "own_room": None}}
        good = {
            "rank": 2,
            "user": {"id_str": "24", "own_room": {"room_ids_str": ["888"]}},
        }
        normal = normalize_rank({"ranks": [None, bad, good]}, "popularity")
        self.assertEqual(normal["_invalid_rows"], 2)
        self.assertEqual(normal["ranks"][0]["rank"], 2)
        with self.assertRaises(RankSourceError):
            normalize_rank({"ranks": [bad]}, "popularity")

    def test_batch_keeps_removed_aliases_latest_id_and_room(self):
        with tempfile.TemporaryDirectory() as td, closing(Database(td)) as db:
            i = db.add_streamer(R)
            j = db.add_streamer(
                {
                    **R,
                    "anchor_id": "902",
                    "room_id": "802",
                    "web_rid": "100002",
                    "url": "https://live.douyin.com/100002",
                }
            )
            now = time.time() - 2
            with db.connection:
                old = db.add_streamer(
                    {
                        **R,
                        "anchor_id": "903",
                        "room_id": "803",
                        "web_rid": "100003",
                        "url": "https://live.douyin.com/100003",
                    }
                )
                db.connection.execute(
                    "UPDATE streamers SET removed=1,anchor_id=? WHERE id=?",
                    (R["anchor_id"], old),
                )
                for k, v, room in [
                    (old, 4, "801"),
                    (old, 3, "801"),
                    (i, 6, "800"),
                    (j, 0, "802"),
                ]:
                    db.connection.execute(
                        "INSERT INTO snapshots(streamer_id,room_id,at,online,hour_start) VALUES(?,?,?,?,?)",
                        (k, room, now, v, int(now // 3600) * 3600),
                    )
            series = db.trends([j, i])["series"]
            self.assertEqual([r["id"] for r in series], [j, i])
            self.assertEqual(sorted(p["online"] for p in series[1]["points"]), [3, 6])
            self.assertEqual(series[0]["points"][0]["online"], 0)
            with self.assertRaises(ValueError):
                db.trends([i, old])

    def test_analysis_windows_require_real_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp, closing(Database(tmp)) as db:
            st = int((time.time() - 100 * 86400) // 300) * 300
            anchor, room = R["anchor_id"], R["room_id"]
            key = db.add_streamer(R)
            db.note_audience_live(anchor, room, st)
            entries = {
                st + 60 * i: dict(
                    seconds=60,
                    weighted=60 * (200 + 10 * i),
                    at=st + i * 60 + 58,
                    online=200 + 10 * i,
                    peak=200 + 10 * i,
                    source="guest_ws",
                    continuous_from=st,
                )
                for i in range(20)
            }
            db.save_audience([(anchor, room, entries, None, st + 1199)])
            db.end_audience(anchor, room, st + 1200, "room_status")

            def details(start=st, end=st + 1200):
                row = db.analyze_stream(key, room, start, end)
                return dict(
                    grains=list(set(p["grain"] for p in row["online"])),
                    changes=row["summary"]["changes"],
                    requested_end=end - st,
                    points=[p["at"] - st for p in row["online"]],
                    avg=row["summary"]["online_average"],
                )

            before = details()
            db.compact_audience()
            self.assertEqual(before["changes"]["1"]["delta"], 10)
            self.assertNotIn("1", details()["changes"])
            self.assertEqual(details(st, st + 610)["points"], [298, 598])

    def test_approx_supporters_and_gift_failure_independent_of_online(self):
        ts = int(time.time())
        hour = ts // 3600 * 3600
        uid = "900"
        room = "801"
        approx = fields(
            {
                (uid, room, hour, "supporters_approx"): {
                    "at": ts,
                    "source": "global",
                    "provider": "guest",
                    "value": "3.5万人助力",
                }
            },
            uid,
            room,
            hour,
            ts,
        )
        row = {
            **R,
            **approx,
            "id": "sample",
            "enabled": True,
            "stream_status": "live",
            "online_at": ts,
            "gift_status": "reconnecting",
            "gift_error_code": "http_429",
        }
        m = NS(
            view=lambda: dict(streamers=[row], auth={}, collection={}),
            live_status=NS(
                statistics=lambda: dict(
                    status_http_requests=1,
                    checks_failed=0,
                    checks_finished=1,
                    public_access={},
                )
            ),
            public=NS(
                statistics=lambda: dict(guest_connections=1),
                consumers={
                    "sample": NS(
                        ws=NS(closed=False),
                        stop_event=threading.Event(),
                        row=NS(packet_at=ts),
                    )
                },
            ),
            lock=threading.Lock(),
            workers={},
            pk=NS(last_observation=lambda *a: None),
        )
        result = monitor_health(m, NS(view=lambda: {}))["rooms"][0]
        self.assertEqual(result["at"]["supporters"], ts)
        self.assertEqual(result["metrics"]["supporters"]["kind"], "approx")
        self.assertEqual(result["gift_error"], "http_429")
        self.assertEqual(result["state"], "normal")

    def test_daytime_backfill_one_missing_target(self):
        with tempfile.TemporaryDirectory() as tmp, closing(Database(tmp)) as db:
            anchor = "9010900"
            db.add_streamer({**R, "anchor_id": anchor})
            db.add_streamer(
                {
                    **R,
                    "anchor_id": "9010901",
                    "web_rid": "100002",
                    "room_id": "802",
                    "url": "https://live.douyin.com/100002",
                }
            )
            noon = day_start(day_key(time.time())) + 43200
            db.save_fan_club_snapshot(
                anchor,
                {"observed_at": noon - 45000, "lit_members": 10, "total_members": 45},
            )
            m = NS(
                db=db,
                stop_event=threading.Event(),
                auth=NS(status=lambda: {"state": "valid", "generation": 1}),
            )
            c = FanClubSnapshotCapture(m, lambda **kw: [])
            with patch(
                "live_monitor.fan_club_rank.query_fan_club_rank",
                return_value={"retry_seconds": 0},
            ) as query:
                c.capture_one(noon)
                query.assert_called_once()

    def test_late_like_does_not_poison_next_value(self):
        with fixture_monitor(gift=False) as (m, key):
            m.public.sync(m.db.streamers())
            confirm(m, key)
            p = m.public.row(key)
            now = int(time.time())
            wire = object()
            p.break_traffic("801", True, source="guest_ws", connection=wire)
            p.traffic_connection_at = now - 10
            for native, value, receive in [
                (now - 5, 500, now),
                (now - 70, 5000, now + 1),
                (now, 600, now + 2),
            ]:
                payload = bytes(
                    LikeMessage(
                        common=Common(room_id=801, create_time=native), total=value
                    )
                )
                with patch(
                    "live_monitor.public_monitor.time.time", return_value=receive
                ):
                    p.process(
                        NS(method="WebcastLikeMessage", payload=payload),
                        R,
                        now - 10,
                        wire,
                    )
                self.assertEqual(
                    p.state["session_likes"], min(value, 600) if value != 5000 else 500
                )

    def test_disk_wait_releases_all_room_locks(self):
        with fixture_monitor(gift=False) as (m, key):
            r2 = {
                **R,
                "room_id": "802",
                "anchor_id": "901",
                "web_rid": "100002",
                "url": "https://live.douyin.com/100002",
            }
            key2 = m.db.add_streamer(r2)
            m.sync_live_status()
            for i, room in [(key, R), (key2, r2)]:
                confirm(m, i, room)
            a = m.public.row(key)
            b = m.public.row(key2)
            now = time.time() + 180
            samples = [(r, r.view()) for r in (a, b)]
            report = {}
            for r in (a, b):
                r.traffic.add(now - 180, "chat_count", 1)
            entered = threading.Event()
            unfreeze = threading.Event()

            def save(batches):
                report["batches"] = len(batches)
                entered.set()
                unfreeze.wait(2)

            with patch.object(m.db, "save_audience", side_effect=save):
                t = threading.Thread(target=m.public.save_traffic, args=(samples, now))
                t.start()
                if not entered.wait(2):
                    raise AssertionError()
                try:
                    report["during_db"] = []
                    for r in (a, b):
                        ok = r.lock.acquire(timeout=0.04)
                        if ok:
                            r.lock.release()
                        report["during_db"].append(ok)
                finally:
                    unfreeze.set()
                    t.join(4)
            self.assertEqual(report["during_db"], [True, True])

    def test_failed_final_commit_still_closes_services(self):
        m = Monitor.__new__(Monitor)
        m.lock = threading.RLock()
        m.settings_lock = threading.RLock()
        m.stop_event = threading.Event()
        m.workers = {}
        m.tasks = []
        m.auth = Mock()
        m.guests = Mock()
        m.http_data = Mock()
        m.public = Mock()
        m.thread = Mock()
        m.live_status = Mock()
        m.pk = Mock()
        m.db = Mock()
        m.db.streamers.return_value = []
        m.flush_rank_history = Mock()
        m.public.stop.side_effect = sqlite3.OperationalError(
            "artificial final checkpoint failed"
        )
        with patch.object(signer, "close") as close:
            with self.assertRaises(sqlite3.OperationalError):
                m.stop()
            for func in (
                m.thread.join,
                m.http_data.close,
                m.pk.flush,
                m.flush_rank_history,
                close,
            ):
                func.assert_called_once()
            m.db.capture_heartbeat.assert_not_called()

    def test_trend_and_heartbeat_survive_traffic_fault(self):
        with fixture_monitor(gift=False) as (m, key):
            m.public.sync(m.db.streamers())
            confirm(m, key)
            with (
                patch.object(
                    m.public,
                    "save_traffic",
                    side_effect=sqlite3.OperationalError("test"),
                ),
                patch.object(m.db, "capture_heartbeat") as hb,
                patch.object(m.db, "snapshot_many") as trend,
                patch.object(m.public.followers, "schedule") as follow,
                self.assertLogs("live_monitor.operations"),
            ):
                m.sample()
                for task in (hb, trend, follow):
                    task.assert_called_once()
                self.assertTrue(m.operations.snapshot()["traffic"]["error"])
