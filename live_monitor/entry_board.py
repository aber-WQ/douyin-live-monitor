"""Opt-in entry-user level board. Count observed member messages by platform uid.

One independent board, not part of chat_speakers (message-to-speaker association).
People are de-duplicated by native platform user id inside a (anchor, room, Beijing
day) window; a range query de-duplicates again across windows by taking the latest
observed profile for each uid. Distribution is always over people, never messages.
"""

from collections import OrderedDict, defaultdict
from datetime import date
import json
import sqlite3
import threading
import time

from .read_model import RecentPages
from .audience import EVENT_LAG_SECONDS
from .chat_board import (
    MAX_KEYS,
    MAX_REPLAY,
    PAGE_SIZE,
    PROFILE_MIGRATIONS,
    REPLAY_ENTRY,
    add_speaker,
    combine,
    speaker_identity,
    speaker_profile,
)
from .database import retention_cutoff
from .reporting import day_key

WEALTH_BUCKETS = (
    ("≤30", 0, 30),
    ("31-40", 31, 40),
    ("41-50", 41, 50),
    ("51-60", 51, 60),
    ("61-70", 61, 70),
    ("71-75", 71, 75),
)


def initialize(c):
    c.executescript("""
        CREATE TABLE IF NOT EXISTS entry_windows(
          id INTEGER PRIMARY KEY,anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,day TEXT NOT NULL,
          first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,UNIQUE(anchor_id,room_id,day));
        CREATE INDEX IF NOT EXISTS entry_retention ON entry_windows(day);
        CREATE TABLE IF NOT EXISTS entry_people(
          id INTEGER PRIMARY KEY, window_id INTEGER NOT NULL, speaker_id TEXT NOT NULL,
          nickname TEXT NOT NULL, display_id TEXT NULL,
          club_level INTEGER NULL, club_state INTEGER NULL, wealth_level INTEGER NULL,
          times INTEGER NOT NULL, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
          UNIQUE(window_id,speaker_id));
        CREATE TABLE IF NOT EXISTS entry_replay(
          anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,expires INTEGER NOT NULL, recent BLOB NOT NULL,
          PRIMARY KEY(anchor_id,room_id)) WITHOUT ROWID;
    """)
    # Additive only, mirroring chat_people: old rows keep NULL, never backfill.
    columns = {row[1] for row in c.execute("PRAGMA table_info(entry_people)")}
    for field, kind in PROFILE_MIGRATIONS:
        if field not in columns:
            c.execute(f"ALTER TABLE entry_people ADD COLUMN {field} {kind}")


def prune(c, now):
    cutoff = day_key(retention_cutoff(now))
    for (wid,) in c.execute(
        "SELECT id FROM entry_windows WHERE day<?", (cutoff,)
    ).fetchall():
        c.execute("DELETE FROM entry_people WHERE window_id=?", (wid,))
        c.execute("DELETE FROM entry_windows WHERE id=?", (wid,))
    c.execute("DELETE FROM entry_replay WHERE expires<?", (now,))


def save_counts(c, windows, people, checkpoints):
    window_keys = {
        scope: c.execute(
            """
        INSERT INTO entry_windows(anchor_id,room_id,day,first_at,last_at) VALUES(?,?,?,?,?)
        ON CONFLICT(anchor_id,room_id,day) DO UPDATE SET
          first_at=MIN(first_at,excluded.first_at),last_at=MAX(last_at,excluded.last_at)
        RETURNING id""",
            (*scope, lo, hi),
        ).fetchone()[0]
        for scope, (_, lo, hi) in windows.items()
    }
    for key, (n, lo, hi, nickname, profile) in people.items():
        c.execute(
            """
        INSERT INTO entry_people(window_id,speaker_id,nickname,display_id,
                                 club_level,club_state,wealth_level,times,first_at,last_at)
        VALUES(?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(window_id,speaker_id) DO UPDATE SET
          nickname=CASE WHEN excluded.nickname<>'' AND (excluded.last_at>=last_at OR nickname='')
                        THEN excluded.nickname ELSE nickname END,
          display_id=CASE WHEN excluded.last_at>=last_at AND excluded.display_id IS NOT NULL
                          THEN excluded.display_id ELSE display_id END,
          club_level=CASE WHEN excluded.last_at>=last_at AND excluded.club_state IS NOT NULL
                          THEN excluded.club_level ELSE club_level END,
          club_state=CASE WHEN excluded.last_at>=last_at AND excluded.club_state IS NOT NULL
                          THEN excluded.club_state ELSE club_state END,
          wealth_level=CASE WHEN excluded.last_at>=last_at AND excluded.wealth_level IS NOT NULL
                            THEN excluded.wealth_level ELSE wealth_level END,
          times=times+excluded.times,
          first_at=MIN(first_at,excluded.first_at),last_at=MAX(last_at,excluded.last_at)""",
            (window_keys[key[:3]], key[3], nickname, *profile, n, lo, hi),
        )
    c.executemany("INSERT OR REPLACE INTO entry_replay VALUES(?,?,?,?)", checkpoints)


def dedup_rows(c, anchor, room, cutoff, end, pending):
    """One snapshot: saved rows + uncommitted batch, de-duplicated by uid.

    The latest observation wins for the whole profile, matching save_counts and
    merge_profile. times is summed across windows; people are never double counted.
    """
    grouped = {}
    for uid, nickname, display, level, state, wealth, times, lo, hi in c.execute(
        """SELECT p.speaker_id,p.nickname,p.display_id,p.club_level,p.club_state,
                  p.wealth_level,p.times,p.first_at,p.last_at FROM entry_windows w
             JOIN entry_people p ON p.window_id=w.id
             WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
             ORDER BY p.last_at,p.id""", (anchor, room, room, cutoff, end)):
        add_speaker(grouped, uid, times, lo, hi, nickname, (display,level,state,wealth))
    for _, _, uid, name, display, level, state, wealth, n, lo, hi, _ in sorted(pending,key=lambda p:p[10]):
        add_speaker(grouped, uid, n, lo, hi, name, (display,level,state,wealth))
    return [dict(uid=uid, nickname=name, display_id=attrs[0], club_level=attrs[1],
                 club_state=attrs[2], wealth_level=attrs[3], times=n, first_at=lo, last_at=hi)
            for uid,(n,lo,hi,name,attrs) in grouped.items()]


def distribution(rows):
    """Distribution over de-duplicated people. Never over message counts."""
    club = defaultdict(lambda: {"n": 0, "lit": 0, "unlit": 0})
    states = {"lit": 0, "unlit": 0, "none": 0, "unknown": 0}
    wealth = [{"label": label, "n": 0} for label, _, _ in WEALTH_BUCKETS]
    wealth_unknown = wealth_over = 0
    for r in rows:
        state = r["club_state"]
        key = {1: "lit", 2: "unlit", 0: "none"}.get(state, "unknown")
        states[key] += 1
        if state in (1, 2) and (r["club_level"] or 0) > 0:
            slot = club[int(r["club_level"])]
            slot["n"] += 1
            slot["lit"] += state == 1
            slot["unlit"] += state == 2
        level = r["wealth_level"]
        if level is None:
            wealth_unknown += 1
        elif level > 75:
            wealth_over += 1
        else:
            for slot, (_, lo, hi) in zip(wealth, WEALTH_BUCKETS):
                if lo <= level <= hi:
                    slot["n"] += 1
                    break
    return {
        "club": [dict(level=k, **v) for k, v in sorted(club.items())],
        "states": states,
        "wealth": wealth,
        "wealth_unknown": wealth_unknown,
        "wealth_over": wealth_over,
    }


def recent_bodies(c, anchor, room, cutoff, end, uids):
    """Latest chat text per uid, reusing the existing .22 speaker association."""
    if not uids:
        return {}
    try:
        return {
            uid: body
            for uid, body in c.execute(
                """SELECT speaker_id,body FROM (
                    SELECT p.speaker_id,b.body,ROW_NUMBER() OVER (
                        PARTITION BY p.speaker_id ORDER BY s.last_at DESC, b.id DESC
                    ) AS pos FROM chat_windows w
                     JOIN chat_people p ON p.window_id=w.id
                     JOIN chat_speakers s ON s.person_id=p.id
                     JOIN chat_counts b ON b.id=s.body_id
                    WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?)
                      AND w.day BETWEEN ? AND ?
                      AND p.speaker_id IN (SELECT value FROM json_each(?))
                    ) WHERE pos=1""",
                (anchor, room, room, cutoff, end, json.dumps(sorted(uids))),
            )
        }
    except sqlite3.OperationalError:
        # An older local database without the .22 chat tables has no text to join.
        return {}


class EntryBoard:
    def __init__(self, db):
        self.db = db
        self.pages = RecentPages()
        self.flush_epoch = 0
        self.lock = threading.Lock()
        self.writer = threading.Lock()
        self.enabled = db.setting("entry_board_enabled", {})
        self.pending = {}
        self.revisions = {}
        self.skipped = {}
        self.signals = None
        self.seen = {}
        now = time.time()
        with db.readers.snapshot() as c:
            for anchor, room, _, recent in c.execute(
                "SELECT * FROM entry_replay WHERE expires>=?", (now,)
            ):
                self.seen[anchor, room] = OrderedDict(REPLAY_ENTRY.iter_unpack(recent))

    def configure(self, identifier, enabled):
        if not enabled and self.signals:
            self.signals.forget(identifier)
        with self.writer:
            with self.db.lock:
                row = self.db.connection.execute(
                    "SELECT anchor_id FROM streamers WHERE id=? AND removed=0",
                    (identifier,),
                ).fetchone()
                if not row or not row[0]:
                    raise ValueError("主播已移出监控或身份未确认")
                choices = dict(self.enabled)
                if enabled:
                    choices[identifier] = row[0]
                else:
                    choices.pop(identifier, None)
                self.db.set_setting("entry_board_enabled", choices)
                with self.lock:
                    self.enabled = choices

    def flags(self, row):
        anchor = str(row["anchor_id"])
        with self.lock:
            return {
                "entry_enabled": self.enabled.get(row["id"]) == anchor,
                "entry_revision": self.revisions.get(anchor, 0),
            }

    def observe(self, streamer, room, message_id, now, user=None):
        anchor = str(streamer["anchor_id"])
        if (
            not isinstance(message_id, int)
            or not 0 < message_id < 2**64
            or self.enabled.get(streamer["id"]) != anchor
        ):
            return
        now = int(now)
        room = str(room)
        uid, nickname = speaker_identity(user)
        if not uid:
            return
        profile = speaker_profile(user, anchor)
        key = (anchor, room, day_key(now), uid)
        with self.lock:
            if self.enabled.get(streamer["id"]) != anchor:
                return
            scope = (anchor, room)
            recent = self.seen.setdefault(scope, OrderedDict())
            if recent.get(message_id, 0) >= now:
                return
            recent[message_id] = now + EVENT_LAG_SECONDS
            recent.move_to_end(message_id)
            if len(recent) > MAX_REPLAY:
                recent.popitem(last=False)
            self.revisions[anchor] = self.revisions.get(anchor, 0) + 1
            if len(self.pending) >= MAX_KEYS and key not in self.pending:
                self.skipped[key[:3]] = self.skipped.get(key[:3], 0) + 1
                return
            add_speaker(self.pending, key, 1, now, now, nickname, profile)

    def flush(self):
        with self.writer:
            now = time.time()
            with self.lock:
                for scope, recent in list(self.seen.items()):
                    while recent and next(iter(recent.values())) < now:
                        recent.popitem(last=False)
                    if not recent:
                        del self.seen[scope]
                if not self.pending:
                    return
                self.flush_epoch += 1
                batch, self.pending = self.pending, {}
                replay = {scope: list(ids.items()) for scope, ids in self.seen.items()}
            try:
                windows = {}
                people = {}
                for (anchor, room, day, uid), (n, first, last, nickname, profile) in batch.items():
                    combine(windows, (anchor, room, day), 1, first, last)
                    add_speaker(people, (anchor, room, day, uid), n, first, last, nickname, profile)
                active_rooms = {key[:2] for key in windows}
                checkpoints = [
                    (*key, rows[-1][1], b"".join(REPLAY_ENTRY.pack(*pair) for pair in rows))
                    for key, rows in replay.items()
                    if key in active_rooms
                ]
                with self.db.lock, self.db.connection as c:
                    save_counts(c, windows, people, checkpoints)
            except Exception:
                with self.lock:
                    for key, values in batch.items():
                        add_speaker(self.pending, key, *values)
                raise

    def read(
        self,
        identifier,
        room_id=None,
        query="",
        page=1,
        *,
        start_day=None,
        end_day=None,
        club_state=None, club_level=None, wealth=None, include_bodies=True,
        export=None,
    ):
        now = time.time()
        cutoff, end = day_key(retention_cutoff(now)), day_key(now)
        by_date = start_day is not None or end_day is not None
        if by_date:
            if room_id is not None or not start_day or not end_day:
                raise ValueError("按日期查询需指定起止日期，不能同时限定场次")
            if (
                date.fromisoformat(start_day).isoformat() != start_day
                or date.fromisoformat(end_day).isoformat() != end_day
                or not cutoff <= start_day <= end_day <= end
            ):
                raise ValueError("请选择最近 7 天内的有效日期范围")
            cutoff, end = start_day, end_day
        with self.db.readers.snapshot() as c:
            with self.writer:
                row = c.execute(
                    "SELECT anchor_id FROM streamers WHERE id=? AND removed=0",
                    (identifier,),
                ).fetchone()
                if not row:
                    raise ValueError("主播已移出监控")
                anchor = row[0]
                with self.lock:
                    enabled = self.enabled.get(identifier) == anchor
                    version = self.revisions.get(anchor, 0)
                    page_key = None if export or include_bodies else (
                        identifier, anchor, version, self.flush_epoch, enabled, cutoff, end, by_date,
                        room_id, query, page, club_level, club_state, wealth,
                    )
                    cached = self.pages.get(page_key)
                    if cached is not None:
                        return cached
                    # Uncommitted rows sort after saved rows at the same timestamp.
                    pending_all = [
                        [room, day, uid, nickname, *profile, n, lo, hi, 2**62]
                        for (uid_, room, day, uid), (n, lo, hi, nickname, profile)
                        in self.pending.items()
                        if uid_ == anchor and cutoff <= day <= end
                    ]
                    skipped = dict(self.skipped)
            windows = {}
            for rid, lo, hi in c.execute(
                """SELECT room_id,MIN(first_at),MAX(last_at) FROM entry_windows
                                    WHERE anchor_id=? AND day BETWEEN ? AND ? GROUP BY room_id""",
                (anchor, cutoff, end),
            ):
                combine(windows, rid, 1, lo, hi)
            for rid, _, _, _, _, _, _, _, _, lo, hi, _ in pending_all:
                combine(windows, rid, 1, lo, hi)
            sessions = sorted(
                [dict(room_id=rid, first_at=a, last_at=b) for rid, (_, a, b) in windows.items()],
                key=lambda s: s["last_at"],
                reverse=True,
            )
            room = None if by_date else room_id or (sessions[0]["room_id"] if sessions else None)
            pending = [p for p in pending_all if room is None or p[0] == room]
            rows = dedup_rows(c, anchor, room, cutoff, end, pending)
            q = (query or "").strip()
            matched = [
                r for r in rows
                if not q or q.casefold() in (r["nickname"] or "").casefold() or q.casefold() in (r["display_id"] or "").casefold()
                or q in (r["uid"] or "")
            ]
            if club_level is not None:
                matched = [r for r in matched if r["club_level"] == club_level]
            if club_state:
                value = {"lit":1, "unlit":2, "none":0, "unknown":None}[club_state]
                matched = [r for r in matched if r["club_state"] == value]
            if wealth:
                ranges = {label:(lo,hi) for label,lo,hi in WEALTH_BUCKETS}
                if wealth == "unknown":
                    matched = [r for r in matched if r["wealth_level"] is None]
                elif wealth == "over":
                    matched = [r for r in matched if (r["wealth_level"] or 0)>75]
                elif wealth in ranges:
                    low,high = ranges[wealth]
                    matched = [r for r in matched if r["wealth_level"] is not None and low<=r["wealth_level"]<=high]
                else:
                    raise ValueError("财富等级范围无效")
            matched.sort(key=lambda r: (-r["times"], r["first_at"], r["uid"]))
            total = sum(r["times"] for r in rows)
            stats = distribution(rows)
            page_rows = matched if export else matched[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
            bodies = recent_bodies(c, anchor, room, cutoff, end,
                                    {r["uid"] for r in page_rows}) if include_bodies or export else {}
            items = [
                dict(
                    id=r["uid"], nickname=r["nickname"],
                    display_id=r["display_id"], club_level=r["club_level"],
                    club_state=r["club_state"], wealth_level=r["wealth_level"],
                    times=r["times"], first_at=r["first_at"], last_at=r["last_at"],
                    body=bodies.get(r["uid"]),
                )
                for r in page_rows
            ]
            if export:
                return export(items)
            result = dict(
                streamer_id=identifier,
                room_id=room,
                enabled=enabled,
                revision=version,
                sessions=sessions,
                total=total,
                people=len(rows),
                updated_at=max((r["last_at"] for r in rows), default=None),
                matches=len(matched),
                page=page,
                page_size=PAGE_SIZE,
                items=items,
                **stats,
                skipped=sum(
                    n for (uid, rid, day), n in skipped.items()
                    if uid == anchor and (room is None or room == rid) and cutoff <= day <= end
                ),
            )
            return self.pages.keep(page_key, result)
