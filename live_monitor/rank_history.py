"""Local history of the accepted shared hourly board, keyed by platform identity."""

import json
from gzip import compress, decompress
import re
import sqlite3
import threading
import time
import uuid
from math import isfinite

from .hourly_metrics import FRESH_SECONDS
from .read_model import read_query

BUCKET_SECONDS = 10
RETENTION_SECONDS = 24 * 3600
PENDING_SECONDS = 120
ID = re.compile(r"[1-9][0-9]{0,31}")


class RankHistory:
    def __init__(self, db):
        self.db = db
        self.lock = threading.Lock()
        self.run = uuid.uuid4().hex[:12]
        self.barriers = {"full": 0, "hour": 0}
        self.hour = None
        self.last_frame = 0
        self.present = {}
        self.anchors = {}
        self.pending = {}

    def discontinuity(self, lane=None, at=None):
        with self.lock:
            times = self.barriers if lane is None else (lane,)
            for key in times:
                self.barriers[key] = time.time() if at is None else at

    def _reading(self, row, key, hour, observed):
        approximate = row.get(key + "_approx")
        at = row.get(key + ("_approx_at" if approximate else "_at"))
        if (type(at) not in (float, int) or not isfinite(at) or not hour <= at < hour + 3600
                or not 0 <= observed - at <= FRESH_SECONDS):
            return None
        value = approximate or row.get(key)
        if not approximate and (type(value) is not int or not 0 <= value <= 2**53 - 1):
            return None
        source_key = key + ("_approx" if approximate else "")
        source = row.get(source_key + "_source")
        lane = "full" if source == "full" else "hour"
        boundary = self.barriers[lane]
        if at <= boundary:
            return None
        provider = row.get(source_key + "_provider") or ""
        original = row.get(key + "_display") or ""
        result = (at, value, str(original)[:80], f"{self.run}/{boundary}/{source}/{provider}")
        # Older archives have no verified source for approximate readings.
        return (*result, True) if approximate and source and provider else result

    def observe(self, hour, observed, rows):
        if (type(hour) is not int or hour % 3600 or type(observed) not in (int, float)
                or not hour <= observed < hour + 3600):
            return
        with self.lock:
            if observed < self.last_frame:
                return
            self._bound_pending(observed)
            if hour != self.hour:
                self.present.clear()
                self.hour = hour
            self.last_frame = observed
            bucket = int(observed // BUCKET_SECONDS) * BUCKET_SECONDS
            present = {}
            for row in rows:
                anchor = str(row.get("anchor_id") or "")
                room = str(row.get("room_id") or "")
                rank = row.get("rank")
                if (not ID.fullmatch(anchor) or not ID.fullmatch(room) or anchor in present
                        or type(rank) is not int or rank < 1):
                    continue
                metadata = (str(row.get("nickname") or "未知主播")[:100], rank)
                reading = (room, self._reading(row, "value", hour, observed),
                           self._reading(row, "supporters", hour, observed))
                present[anchor] = (metadata, reading)
                if self.present.get(anchor) != present[anchor]:
                    self.pending.setdefault((hour, anchor, bucket), []).append((observed, *reading))
                    self.anchors[hour, anchor] = (*metadata, observed)
            for anchor in self.present.keys() - present.keys():
                self.pending.setdefault((hour, anchor, bucket), []).append((observed, None, None, None))
            self.present = present

    def _bound_pending(self, now):
        # Bounded retry if the disk is unavailable. An unrecorded period
        # stays a gap. The application never generates catch-up readings.
        cutoff = int((now - PENDING_SECONDS) // BUCKET_SECONDS) * BUCKET_SECONDS
        if self.pending and min(key[2] for key in self.pending) < cutoff:
            self.pending = {key: value for key, value in self.pending.items() if key[2] >= cutoff}
            self.anchors = {key: value for key, value in self.anchors.items() if value[2] >= cutoff}

    def flush(self):
        with self.lock:
            if not self.pending:
                return
            pending, anchors = self.pending, self.anchors
            self.pending, self.anchors = {}, {}
        try:
            self.db.write_rank_history(pending, anchors)
        except Exception:
            with self.lock:
                for key, frames in pending.items():
                    self.pending[key] = frames + self.pending.get(key, [])
                self.anchors = {**anchors, **self.anchors}
                self._bound_pending(self.last_frame)
            raise


class RankHistoryStorage:
    def _create_rank_history(self):
        self.connection.executescript("""
        CREATE TABLE IF NOT EXISTS rank_history_anchors (
            hour_start INTEGER NOT NULL, anchor_id TEXT NOT NULL,
            nickname TEXT NOT NULL, rank INTEGER NOT NULL, seen_at REAL NOT NULL,
            PRIMARY KEY(hour_start, anchor_id)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS rank_history_samples (
            hour_start INTEGER NOT NULL, anchor_id TEXT NOT NULL, bucket INTEGER NOT NULL,
            frames BLOB NOT NULL, PRIMARY KEY(hour_start, anchor_id, bucket)
        ) WITHOUT ROWID;
        """)

    def write_rank_history(self, pending, anchors):
        # Each flush is a gzip member of newline-delimited frames. A later
        # flush can extend the same bucket without decoding the old member.
        rows = [(*key, compress(
            ("\n".join(json.dumps(frame, ensure_ascii=False, separators=(",", ":"))
                       for frame in frames) + "\n").encode("utf-8"), compresslevel=1, mtime=0,
        )) for key, frames in pending.items()]
        with self.lock, self.connection:
            self.connection.executemany("""INSERT INTO rank_history_samples VALUES (?,?,?,?)
                ON CONFLICT(hour_start,anchor_id,bucket) DO UPDATE SET
                frames=CAST(rank_history_samples.frames || excluded.frames AS BLOB)""", rows)
            self.connection.executemany("""INSERT INTO rank_history_anchors VALUES (?,?,?,?,?)
                ON CONFLICT(hour_start,anchor_id) DO UPDATE SET nickname=excluded.nickname,
                rank=excluded.rank, seen_at=excluded.seen_at
                WHERE excluded.seen_at >= rank_history_anchors.seen_at""",
                [(*key, *value) for key, value in anchors.items()])

    def prune_rank_history(self, now=None):
        cutoff = int(((time.time() if now is None else now) - RETENTION_SECONDS) // BUCKET_SECONDS) * BUCKET_SECONDS
        oldest_hour = cutoff // 3600 * 3600
        with self.lock, self.connection:
            self.connection.execute("DELETE FROM rank_history_samples WHERE hour_start<?", (oldest_hour,))
            self.connection.execute("DELETE FROM rank_history_samples WHERE hour_start=? AND bucket<?",
                                    (oldest_hour, cutoff))
            self.connection.execute("DELETE FROM rank_history_anchors WHERE hour_start<=? AND seen_at<?",
                                    (oldest_hour, cutoff))

    @read_query
    def rank_trends(self, identifiers=(), hour=None, after=None, now=None):
        now = time.time() if now is None else now
        current = int(now // 3600) * 3600
        hour = current if hour is None else hour
        if (len(identifiers) > 20 or len(set(identifiers)) != len(identifiers)
                or any(not ID.fullmatch(i) for i in identifiers)):
            raise ValueError("请选择不超过 20 位有效主播")
        if hour % 3600 or hour > current or hour + 3600 <= now - RETENTION_SECONDS:
            raise ValueError("小时榜历史仅保留最近 24 小时")
        cutoff = int((now - RETENTION_SECONDS) // BUCKET_SECONDS) * BUCKET_SECONDS
        minimum = max(hour, cutoff, after if after is not None else hour)
        anchors = [dict(row) for row in self.connection.execute(
            """SELECT anchor_id AS id,nickname,rank,seen_at FROM rank_history_anchors
            WHERE hour_start=? AND seen_at>=? AND seen_at<=? ORDER BY rank,anchor_id""", (hour, cutoff, now))]
        series = {key: [] for key in identifiers}
        if series:
            parameters = ",".join("?" for _ in series)
            rows = self.connection.execute(f"""SELECT anchor_id,bucket,frames FROM rank_history_samples
                WHERE hour_start=? AND anchor_id IN ({parameters}) AND bucket>=? AND bucket<=?
                ORDER BY anchor_id,bucket""", (hour, *series, minimum, int(now)))
            for row in rows:
                records = decompress(row["frames"]).strip().replace(b"\n", b",")
                series[row["anchor_id"]].append([row["bucket"], json.loads(b"["+records+b"]")])
        return {"hour_start": hour, "from": hour, "to": min(now, hour + 3600),
                "bucket_seconds": BUCKET_SECONDS, "anchors": anchors,
                "series": [{"id": key, "buckets": buckets} for key, buckets in series.items()]}
