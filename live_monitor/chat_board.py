"""Opt-in public chat. Count by text and speaker, without a raw message log."""

from collections import OrderedDict, defaultdict
import json
from datetime import date
from struct import Struct
import threading
import time
import unicodedata

from .read_model import RecentPages
from .audience import EVENT_LAG_SECONDS
from .database import retention_cutoff
from .reporting import day_key

PAGE_SIZE = 50
MAX_KEYS = 100_000
MAX_REPLAY = 8192


# Each batch contains counters, not a list of messages. Use compact row ids
# for text/speaker pairs, so repeated words, room ids and names are not copied.
REPLAY_ENTRY = Struct("<QI")

# Speaker-level attributes beyond the original text/uid/nickname whitelist.
# NULL means unknown; it is never the same thing as "no badge".
PROFILE_COLUMNS = ("display_id", "club_level", "club_state", "wealth_level")
PROFILE_MIGRATIONS = (
    ("display_id", "TEXT"),
    ("club_level", "INTEGER"),
    ("club_state", "INTEGER"),
    ("wealth_level", "INTEGER"),
)
EMPTY_PROFILE = (None, None, None, None)


def initialize(c):
    c.executescript("""
        CREATE TABLE IF NOT EXISTS chat_windows(
          id INTEGER PRIMARY KEY,anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,day TEXT NOT NULL,
          first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,UNIQUE(anchor_id,room_id,day));
        CREATE INDEX IF NOT EXISTS chat_retention ON chat_windows(day);
        CREATE TABLE IF NOT EXISTS chat_counts(
          id INTEGER PRIMARY KEY, window_id INTEGER NOT NULL,body TEXT NOT NULL,
          times INTEGER NOT NULL,first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,
          UNIQUE(window_id,body));
        CREATE TABLE IF NOT EXISTS chat_people(
          id INTEGER PRIMARY KEY, window_id INTEGER NOT NULL, speaker_id TEXT NOT NULL,
          nickname TEXT NOT NULL, last_at INTEGER NOT NULL, UNIQUE(window_id,speaker_id));
        CREATE TABLE IF NOT EXISTS chat_speakers(
          body_id INTEGER NOT NULL,person_id INTEGER NOT NULL,times INTEGER NOT NULL,
          first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,
          PRIMARY KEY(body_id,person_id)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS chat_by_person ON chat_speakers(person_id,body_id);
        CREATE TABLE IF NOT EXISTS chat_replay(
          anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,expires INTEGER NOT NULL, recent BLOB NOT NULL,
          PRIMARY KEY(anchor_id,room_id)) WITHOUT ROWID;
    """)
    # Additive only: old rows keep NULL, never backfill or infer a profile.
    columns = {row[1] for row in c.execute("PRAGMA table_info(chat_people)")}
    for field, kind in PROFILE_MIGRATIONS:
        if field not in columns:
            c.execute(f"ALTER TABLE chat_people ADD COLUMN {field} {kind}")


def prune(c, now):
    cutoff = day_key(retention_cutoff(now))
    for (wid,) in c.execute(
        "SELECT id FROM chat_windows WHERE day<?", (cutoff,)
    ).fetchall():
        c.execute(
            "DELETE FROM chat_speakers WHERE body_id IN (SELECT id FROM chat_counts WHERE window_id=?)",
            (wid,),
        )
        c.execute("DELETE FROM chat_counts WHERE window_id=?", (wid,))
        c.execute("DELETE FROM chat_people WHERE window_id=?", (wid,))
        c.execute("DELETE FROM chat_windows WHERE id=?", (wid,))
    c.execute("DELETE FROM chat_replay WHERE expires<?", (now,))


def save_counts(c, batch, windows, counts, people):
    window_keys = {
        scope: c.execute(
            """
        INSERT INTO chat_windows(anchor_id,room_id,day,first_at,last_at) VALUES(?,?,?,?,?)
        ON CONFLICT(anchor_id,room_id,day) DO UPDATE SET
          first_at=MIN(first_at,excluded.first_at),last_at=MAX(last_at,excluded.last_at)
        RETURNING id""",
            (*scope, lo, hi),
        ).fetchone()[0]
        for scope, (_, lo, hi) in windows.items()
    }
    body_keys = {
        key: c.execute(
            """
        INSERT INTO chat_counts(window_id,body,times,first_at,last_at) VALUES(?,?,?,?,?)
        ON CONFLICT(window_id,body) DO UPDATE SET
          times=times+excluded.times,first_at=MIN(first_at,excluded.first_at),last_at=MAX(last_at,excluded.last_at)
        RETURNING id""",
            (window_keys[key[:3]], key[3], *values),
        ).fetchone()[0]
        for key, values in counts.items()
    }
    people_keys = {
        key: c.execute(
            """
        INSERT INTO chat_people(window_id,speaker_id,nickname,last_at,
                                display_id,club_level,club_state,wealth_level)
        VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(window_id,speaker_id) DO UPDATE SET
          nickname=CASE WHEN excluded.nickname<>'' AND (excluded.last_at>=last_at OR nickname='')
                        THEN excluded.nickname ELSE nickname END,
          last_at=MAX(last_at,excluded.last_at),
          display_id=CASE WHEN excluded.last_at>=last_at AND excluded.display_id IS NOT NULL
                          THEN excluded.display_id ELSE display_id END,
          club_level=CASE WHEN excluded.last_at>=last_at AND excluded.club_state IS NOT NULL
                          THEN excluded.club_level ELSE club_level END,
          club_state=CASE WHEN excluded.last_at>=last_at AND excluded.club_state IS NOT NULL
                          THEN excluded.club_state ELSE club_state END,
          wealth_level=CASE WHEN excluded.last_at>=last_at AND excluded.wealth_level IS NOT NULL
                            THEN excluded.wealth_level ELSE wealth_level END
        RETURNING id""",
            (window_keys[key[:3]], key[3], nickname, last, *profile),
        ).fetchone()[0]
        for key, (_, _, last, nickname, profile) in people.items()
    }
    c.executemany(
        """
        INSERT INTO chat_speakers VALUES(?,?,?,?,?)
        ON CONFLICT(body_id,person_id) DO UPDATE SET
          times=times+excluded.times,first_at=MIN(first_at,excluded.first_at),last_at=MAX(last_at,excluded.last_at)""",
        (
            (body_keys[key[:4]], people_keys[key[:3] + (key[4],)], n, lo, hi)
            for key, (n, lo, hi, _, _) in batch.items()
        ),
    )


def normalized(text):
    # Preserve punctuation, case, emoji and internal spaces. No fuzzy matching.
    return unicodedata.normalize("NFC", text.strip())


def combine(rows, key, n, first, last):
    if key in rows:
        count, lo, hi = rows[key]
        rows[key] = (count + n, min(lo, first), max(hi, last))
    else:
        rows[key] = (n, first, last)


def speaker_identity(user):
    if not user:
        return "", ""
    numeric = str(user.id) if user.id else ""
    text = user.id_str
    uid = numeric or text
    if (numeric and text and numeric != text) or not (
        uid and len(uid) <= 20 and uid.isascii() and uid.isdecimal() and uid[0] != "0"
    ):
        return "", ""
    return uid, user.nick_name.strip().replace("\x00", "")[:128]


def speaker_profile(user, anchor):
    """Native user attributes for level analysis. Never infer a missing badge."""
    if not user:
        return EMPTY_PROFILE
    text = (getattr(user, "display_id", "") or "").strip().replace("\x00", "")[:64] or None
    # betterproto messages are falsy when empty; use "is not None", never truthiness.
    grade = getattr(user, "pay_grade", None)
    wealth = int(getattr(grade, "level", 0) or 0) if grade is not None else 0
    wealth_level = wealth if wealth > 0 else None
    club = getattr(user, "fans_club", None)
    data = getattr(club, "data", None) if club is not None else None
    level = int(getattr(data, "level", 0) or 0) if data else 0
    status = int(getattr(data, "user_fans_club_status", 0) or 0) if data else 0
    owner = int(getattr(data, "anchor_id", 0) or 0) if data else 0
    # A badge belonging to another anchor is not evidence for this room.
    if owner and anchor and str(owner) != str(anchor):
        return (text, None, None, wealth_level)
    if status in (1, 2) and level > 0:
        return (text, level, status, wealth_level)
    if data and status == 0 and level == 0:
        return (text, None, 0, wealth_level)
    return (text, None, None, wealth_level)


def merge_profile(previous, incoming, incoming_newer=True):
    """Latest observation wins; club_level and club_state move as one unit."""
    if not incoming_newer:
        return previous
    state = incoming[2]
    club = (incoming[1], state) if state is not None else (previous[1], previous[2])
    return (
        incoming[0] or previous[0],
        club[0],
        club[1],
        incoming[3] if incoming[3] is not None else previous[3],
    )


def speaker_profiles(c, anchor, room, cutoff, end, labels, pending_rows):
    """Combine saved columns and not-yet-committed batches, per platform uid."""
    entries = defaultdict(list)
    clause = "" if labels is None else " AND p.speaker_id IN (SELECT value FROM json_each(?))"
    params = (anchor, room, room, cutoff, end)
    if labels is not None:
        params += (json.dumps(sorted(labels)),)
    for uid, text, level, state, wealth, at in c.execute(
        """SELECT p.speaker_id,p.display_id,p.club_level,p.club_state,p.wealth_level,p.last_at
             FROM chat_windows w JOIN chat_people p ON p.window_id=w.id
             WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?"""
        + clause + " ORDER BY p.last_at",
        params,
    ):
        if uid:
            entries[uid].append((at, (text, level, state, wealth)))
    for uid, at, profile in pending_rows:
        if uid and (labels is None or uid in labels):
            entries[uid].append((at, tuple(profile)))
    result = {}
    for uid, rows in entries.items():
        rows.sort(key=lambda item: item[0])
        merged = EMPTY_PROFILE
        for _, profile in rows:
            merged = merge_profile(merged, profile)
        result[uid] = merged
    return result


def add_speaker(rows, key, n, first, last, nickname, profile=EMPTY_PROFILE):
    if key in rows:
        count, lo, hi, prior, prior_profile = rows[key]
        if prior and (last < hi or not nickname):
            nickname = prior
        profile = merge_profile(prior_profile, profile, last >= hi)
        n, first, last = n + count, min(lo, first), max(hi, last)
    rows[key] = (n, first, last, nickname, profile)


def speaker_page(c, anchor, room, cutoff, end, text, delta, page, export=None):
    # The unnamed bucket counts messages only. Never identify users by nickname.
    matching = [
        (uid, values)
        for (rid, body, uid, *values) in delta
        if (room is None or rid == room) and body == text
    ]
    pending = [[uid, *values[:4]] for uid, values in matching]
    pending_profiles = [
        (uid, values[2], values[4]) for uid, values in matching if len(values) > 4
    ]
    result = c.execute(
        """
        WITH raw AS (
            SELECT p.speaker_id,s.times,s.first_at,s.last_at,p.nickname FROM chat_windows w
              CROSS JOIN chat_counts b ON b.window_id=w.id CROSS JOIN chat_speakers s ON s.body_id=b.id
              CROSS JOIN chat_people p ON s.person_id=p.id AND p.window_id=w.id
              WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND b.body=? AND w.day BETWEEN ? AND ?
            UNION ALL
            SELECT value->>0,value->>1,value->>2,value->>3,value->>4 FROM json_each(?)
        ), speakers AS (
            SELECT speaker_id, SUM(times) AS n, MIN(first_at) AS first_at, MAX(last_at) AS last_at,
                   MAX(CASE WHEN rn=1 THEN nickname END) AS nickname
            FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY speaker_id ORDER BY nickname<>'' DESC,last_at DESC) AS rn FROM raw)
            GROUP BY speaker_id
        ), stats AS (
            SELECT COALESCE(SUM(n),0) AS total, COUNT(*) FILTER (WHERE speaker_id<>'') AS matches,
                   COALESCE(SUM(n) FILTER (WHERE speaker_id=''),0) AS unidentified FROM speakers
        ), ranked AS (
            SELECT * FROM speakers WHERE speaker_id<>'' ORDER BY n DESC,first_at,speaker_id LIMIT ? OFFSET ?
        )
        SELECT * FROM stats LEFT JOIN ranked ON 1 ORDER BY n DESC,first_at,speaker_id
    """,
        (
            anchor,
            room,
            room,
            text,
            cutoff,
            end,
            json.dumps(pending, ensure_ascii=False),
            -1 if export else PAGE_SIZE,
            0 if export else (page - 1) * PAGE_SIZE,
        ),
    )
    if export:
        profiles = speaker_profiles(c, anchor, room, cutoff, end, None, pending_profiles)
        return export("detail", result, None, profiles)
    result = result.fetchall()
    labels = {x["speaker_id"] for x in result if x["speaker_id"]}
    profiles = speaker_profiles(c, anchor, room, cutoff, end, labels, pending_profiles)
    return dict(
        room_id=room,
        text=text,
        total=result[0]["total"],
        matches=result[0]["matches"],
        unidentified=result[0]["unidentified"],
        page=page,
        page_size=PAGE_SIZE,
        items=[
            dict(
                id=x["speaker_id"],
                nickname=x["nickname"],
                count=x["n"],
                first_at=x["first_at"],
                last_at=x["last_at"],
                **dict(zip(PROFILE_COLUMNS, profiles.get(x["speaker_id"], EMPTY_PROFILE))),
            )
            for x in result
            if x["speaker_id"]
        ],
    )


class ChatBoard:
    def __init__(self, db):
        self.db = db
        self.pages = RecentPages()
        self.flush_epoch = 0
        self.lock = threading.Lock()
        self.writer = threading.Lock()
        self.enabled = db.setting("chat_board_enabled", {})
        self.pending = {}
        self.revisions = {}
        self.skipped = {}
        self.signals = None
        self.seen = {}
        now = time.time()
        with db.readers.snapshot() as c:
            for anchor, room, _, recent in c.execute(
                "SELECT * FROM chat_replay WHERE expires>=?", (now,)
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
                self.db.set_setting("chat_board_enabled", choices)
                with self.lock:
                    self.enabled = choices

    def flags(self, row):
        anchor = str(row["anchor_id"])
        with self.lock:
            return {
                "chat_enabled": self.enabled.get(row["id"]) == anchor,
                "chat_revision": self.revisions.get(anchor, 0),
            }

    def observe(self, streamer, room, content, message_id, now, user=None):
        anchor = str(streamer["anchor_id"])
        if (
            not isinstance(message_id, int)
            or not 0 < message_id < 2**64
            or self.enabled.get(streamer["id"]) != anchor
        ):
            return
        now = int(now)
        body = normalized(content)
        if not body:
            return
        room = str(room)
        uid, nickname = speaker_identity(user)
        profile = speaker_profile(user, anchor)
        key = (anchor, room, day_key(now), body, uid)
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
            if (
                len(body) > 4096
                or "\x00" in body
                or (len(self.pending) >= MAX_KEYS and key not in self.pending)
            ):
                self.skipped[key[:3]] = self.skipped.get(key[:3], 0) + 1
                return
            add_speaker(self.pending, key, 1, now, now, nickname, profile)
            if self.signals:
                self.signals.message(streamer["id"], room, body, now)

    def flush(self):
        # During disk I/O the feed writes into a fresh batch. A reader sees
        # either the committed batch or the pending batch, never both.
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
                counts = {}
                people = {}
                for (anchor, room, day, body, uid), (
                    n,
                    first,
                    last,
                    nickname,
                    profile,
                ) in batch.items():
                    combine(counts, (anchor, room, day, body), n, first, last)
                    combine(windows, (anchor, room, day), 1, first, last)
                    add_speaker(
                        people, (anchor, room, day, uid), n, first, last, nickname, profile
                    )
                active_rooms = {key[:2] for key in windows}
                checkpoints = [
                    (
                        *key,
                        rows[-1][1],
                        b"".join(REPLAY_ENTRY.pack(*pair) for pair in rows),
                    )
                    for key, rows in replay.items()
                    if key in active_rooms
                ]
                with self.db.lock, self.db.connection as c:
                    save_counts(c, batch, windows, counts, people)
                    c.executemany(
                        "INSERT OR REPLACE INTO chat_replay VALUES(?,?,?,?)",
                        checkpoints,
                    )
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
        speakers_for=None,
        *,
        start_day=None,
        end_day=None,
        view="classic",
        speaker_id=None,
        export=None,
    ):
        if (speaker_id is not None and view != "lookup") or (view == "lookup" and speakers_for is not None):
            raise ValueError("发言记录与单条弹幕查询不能同时使用")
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
                    page_key = None if export or speakers_for is not None or view == "classic" else (
                        identifier, anchor, version, self.flush_epoch, enabled, cutoff, end, by_date,
                        room_id, query, page, view, speaker_id,
                    )
                    cached = self.pages.get(page_key)
                    if cached is not None:
                        return cached
                    delta = [
                        (room, body, speaker, *values)
                        for (
                            uid,
                            room,
                            day,
                            body,
                            speaker,
                        ), values in self.pending.items()
                        if uid == anchor
                        and cutoff <= day <= end
                        and (speakers_for is None or speakers_for == body)
                    ]
                    skipped = dict(self.skipped)
            if speakers_for is not None:
                if not room_id and not by_date:
                    raise ValueError("请选择弹幕场次")
                return speaker_page(
                    c, anchor, room_id, cutoff, end, speakers_for, delta, page, export
                )
            windows = {}
            for rid, lo, hi in c.execute(
                """SELECT room_id,MIN(first_at),MAX(last_at) FROM chat_windows
                                    WHERE anchor_id=? AND day BETWEEN ? AND ? GROUP BY room_id""",
                (anchor, cutoff, end),
            ):
                combine(windows, rid, 1, lo, hi)
            for rid, _, _, _, lo, hi, _, _ in delta:
                combine(windows, rid, 1, lo, hi)
            sessions = sorted(
                [
                    dict(room_id=rid, first_at=a, last_at=b)
                    for rid, (_, a, b) in windows.items()
                ],
                key=lambda s: s["last_at"],
                reverse=True,
            )
            room = (
                None
                if by_date
                else room_id or (sessions[0]["room_id"] if sessions else None)
            )
            if view != "classic":
                result = chat_analysis(
                    c,
                    anchor,
                    room,
                    cutoff,
                    end,
                    query,
                    page,
                    view,
                    delta,
                    export=export,
                    speaker_id=speaker_id,
                    streamer_id=identifier,
                    enabled=enabled,
                    revision=version,
                    sessions=sessions,
                    skipped=sum(
                        n
                        for (uid, rid, d), n in skipped.items()
                        if uid == anchor
                        and (room is None or room == rid)
                        and cutoff <= d <= end
                    ),
                )
                return self.pages.keep(page_key, result)
            pending = [
                [body, count, lo, hi]
                for rid, body, _, count, lo, hi, _, _ in delta
                if room is None or rid == room
            ]
            # Merge room/day buckets only after applying the requested scope.
            # A metadata row survives empty filters / pages.
            results = c.execute(
                """
                WITH counts AS (
                    SELECT body,SUM(times) AS n,MIN(first_at) AS first_at,MAX(last_at) AS last_at FROM (
                        SELECT b.body,b.times,b.first_at,b.last_at FROM chat_windows w
                         JOIN chat_counts b ON b.window_id=w.id
                         WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
                        UNION ALL
                        SELECT value->>0,value->>1,value->>2,value->>3 FROM json_each(?)
                    ) GROUP BY body
                ), stats AS (
                    SELECT COALESCE(SUM(n),0) total, COUNT(*) distinct_count,
                        MAX(last_at) updated_at, COUNT(*) FILTER (WHERE instr(body,?)>0) matches FROM counts
                ), ranked AS (
                    SELECT * FROM counts WHERE instr(body,?)>0
                    ORDER BY n DESC,first_at,body LIMIT ? OFFSET ?
                )
                SELECT * FROM stats LEFT JOIN ranked ON 1
                ORDER BY n DESC,first_at,body""",
                (
                    anchor,
                    room,
                    room,
                    cutoff,
                    end,
                    json.dumps(pending, ensure_ascii=False),
                    query,
                    query,
                    -1 if export else PAGE_SIZE,
                    0 if export else (page - 1) * PAGE_SIZE,
                ),
            )
            if export:
                return export(view, results)
            results = results.fetchall()
            stats = results[0]
            return dict(
                streamer_id=identifier,
                room_id=room,
                enabled=enabled,
                revision=version,
                sessions=sessions,
                total=stats["total"],
                distinct_count=stats["distinct_count"],
                updated_at=stats["updated_at"],
                matches=stats["matches"],
                page=page,
                page_size=PAGE_SIZE,
                skipped=sum(
                    n
                    for (uid, rid, day), n in skipped.items()
                    if uid == anchor
                    and (room is None or room == rid)
                    and cutoff <= day <= end
                ),
                items=[
                    dict(
                        text=x["body"],
                        count=x["n"],
                        first_at=x["first_at"],
                        last_at=x["last_at"],
                    )
                    for x in results
                    if x["body"] is not None
                ],
            )


def frequency_page(c, scope, pending, query, page, **meta):
    """Rank saved text counts first. Load speaker pairs only for this page.

    chat_people has exactly one row per (window, uid), including the unnamed
    bucket. For a filtered result the matched pairs define the population.
    """
    room = scope[1]
    windows = [
        row[0] for row in c.execute(
            """SELECT id FROM chat_windows WHERE anchor_id=? AND (? IS NULL OR room_id=?)
               AND day BETWEEN ? AND ?""", scope
        )
    ]
    delta = [p for p in pending if query in p[2]]
    recent = json.dumps(delta, ensure_ascii=False)
    # A single sealed bucket already has exactly one row per text.
    if len(windows) == 1 and not delta:
        counts = """SELECT body,times n,first_at,last_at FROM chat_counts
                    WHERE window_id=? AND instr(body,?)>0"""
        args = (windows[0], query)
    else:
        counts = """SELECT body,SUM(n) n,MIN(lo) first_at,MAX(hi) last_at FROM (
            SELECT b.body,b.times n,b.first_at lo,b.last_at hi
            FROM chat_counts b WHERE b.window_id IN (SELECT value FROM json_each(?))
              AND instr(b.body,?)>0
            UNION ALL SELECT value->>2,value->>4,value->>5,value->>6 FROM json_each(?)
        ) GROUP BY body"""
        args = (json.dumps(windows), query, recent)
    sql = f"""WITH counts AS ({counts}),
        stats AS (SELECT COALESCE(SUM(n),0) total, COUNT(*) matches,MAX(last_at) updated_at FROM counts),
        ranked AS (SELECT * FROM counts ORDER BY n DESC,first_at,body LIMIT ? OFFSET ?)
        SELECT stats.*,ranked.* FROM stats LEFT JOIN ranked ON 1 ORDER BY n DESC,first_at,body"""
    rows = c.execute(sql, (*args, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
    if page > 1 and rows[0]["body"] is None:
        rows = c.execute(sql, (*args, PAGE_SIZE, 0)).fetchall()
        page = 1
    summary = rows[0]
    labels = [r["body"] for r in rows if r["body"] is not None]
    # Each body and person can occur in several rooms/days. Combine their
    # counters by platform ID before counting people or taking the maximum.
    by_body = {}
    participants = returning = rooms = unidentified = 0
    if labels:
        by_body = {label: (people, top) for label, people, top in c.execute(
            """WITH pairs AS (
              SELECT b.body,p.speaker_id uid,s.times n
              FROM chat_windows w CROSS JOIN chat_counts b ON b.window_id=w.id
              CROSS JOIN chat_speakers s ON s.body_id=b.id
              CROSS JOIN chat_people p ON p.id=s.person_id AND p.window_id=w.id
              WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
                AND b.body IN (SELECT value FROM json_each(?6)) AND p.speaker_id<>''
              UNION ALL SELECT value->>2,value->>3,value->>4 FROM json_each(?7)
                WHERE value->>3<>'' AND value->>2 IN (SELECT value FROM json_each(?6))
            )
            SELECT body,COUNT(*),MAX(n) FROM (
              SELECT body,uid,SUM(n) n FROM pairs GROUP BY body,uid
            ) GROUP BY body""", (*scope, json.dumps(labels, ensure_ascii=False), recent)
        )}
        if query:
            users = """SELECT w.room_id rid,p.speaker_id uid,s.times n
              FROM chat_windows w CROSS JOIN chat_counts b ON b.window_id=w.id
              CROSS JOIN chat_speakers s ON s.body_id=b.id
              CROSS JOIN chat_people p ON p.id=s.person_id AND p.window_id=w.id
              WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
                AND instr(b.body,?)>0"""
            user_args = (*scope, query, recent)
        else:
            users = """SELECT w.room_id rid,p.speaker_id uid,
              CASE WHEN p.speaker_id='' THEN
                (SELECT SUM(times) FROM chat_speakers WHERE person_id=p.id) END n
              FROM chat_windows w JOIN chat_people p ON p.window_id=w.id
              WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?"""
            user_args = (*scope, recent)
        participants, returning, rooms, unidentified = c.execute(
            f"""WITH represented AS ({users}
                UNION ALL SELECT value->>0,value->>3,value->>4 FROM json_each(?)
            ), users AS (
                SELECT uid,COUNT(DISTINCT rid) rooms,SUM(n) n FROM represented GROUP BY uid
            )
            SELECT COUNT(*) FILTER(WHERE uid<>''),COUNT(*) FILTER(WHERE uid<>'' AND rooms>1),
              (SELECT COUNT(DISTINCT rid) FROM represented),
              COALESCE(SUM(n) FILTER(WHERE uid=''),0) FROM users""", user_args
        ).fetchone()
    return dict(
        **meta, room_id=room, page=page, page_size=PAGE_SIZE,
        matches=summary["matches"], distinct_count=summary["matches"],
        total=summary["total"], updated_at=summary["updated_at"],
        participants=participants, returning=returning, rooms=rooms, unidentified=unidentified,
        items=[dict(text=r["body"], count=r["n"],
                    people=by_body.get(r["body"], (0, None))[0],
                    top_count=by_body.get(r["body"], (0, None))[1],
                    first_at=r["first_at"], last_at=r["last_at"])
               for r in rows if r["body"] is not None],
    )


def chat_analysis(
    c, anchor, room, start, end, query, page, view, delta, export=None, speaker_id=None, **meta
):
    """One snapshot, including not-yet-flushed counters. No event history reconstruction."""
    matching = [
        (rid, body, uid, n, lo, hi, name, profile)
        for rid, body, uid, n, lo, hi, name, profile in delta
        if (room is None or room == rid) and (speaker_id is None or speaker_id == uid)
    ]
    pending = [
        [rid, day_key(lo), body, uid, n, lo, hi, name]
        for rid, body, uid, n, lo, hi, name, _ in matching
    ]
    scoped = (anchor, room, room, start, end)
    if view == "frequency" and not export:
        return frequency_page(c, scoped, pending, query, page, **meta)
    pending_profiles = [(uid, hi, profile) for _, _, uid, _, _, hi, _, profile in matching]
    # Resolve all matching identities in this scope before grouping their messages.
    lookup = view == "lookup" and not speaker_id
    if lookup:
        view = "speakers"
    elif speaker_id:
        view = "messages"
    if lookup and query:
        q = query.casefold()
        ids = {uid for uid, name, display in c.execute(
            """SELECT p.speaker_id,p.nickname,p.display_id FROM chat_windows w
               JOIN chat_people p ON p.window_id=w.id
               WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?""",
            scoped) if uid and any(q in (v or "").casefold() for v in (uid, name, display))}
        ids.update(uid for _, _, uid, _, _, _, name, profile in matching
                   if uid and any(q in (v or "").casefold() for v in (uid, name, profile[0])))
        pending = [p for p in pending if p[3] in ids]
        condition, param = "p.speaker_id IN (SELECT value FROM json_each(?))", json.dumps(sorted(ids))
        query = ""
    elif speaker_id:
        condition, param = "p.speaker_id=?", speaker_id
    else:
        condition, param = "instr(b.body,?)>0", query
    # Apply search to texts before speaker grouping. Unknown IDs count as messages only.
    group = {"frequency": "body", "people": "body", "speakers": "uid", "daily": "day", "messages": "body"}[
        view
    ]
    ordering = {
        "people": "people DESC,n DESC,first_at,label",
        "daily": "label DESC",
        "messages": "last_at DESC,first_at DESC,label",
    }.get(view, "n DESC,first_at,label")
    topic = (
        """ , topics AS (
        SELECT day,body,SUM(n) hits,ROW_NUMBER() OVER(PARTITION BY day ORDER BY SUM(n) DESC,MIN(lo),body) pos
        FROM raw GROUP BY day,body
    )"""
        if view == "daily"
        else ""
    )
    if view == "speakers":
        ranking = """ranked AS (
          SELECT uid label,hits n,first_at,last_at,1 people,hits top_count,
            COUNT(*) OVER() matches FROM users ORDER BY hits DESC,first_at,uid LIMIT ? OFFSET ?
        )"""
        speaker_stats = """,(SELECT COUNT(*) FROM users WHERE hits>=2) repeat_speakers,
            (SELECT COALESCE(SUM(hits),0) FROM (
               SELECT hits FROM users ORDER BY hits DESC LIMIT 10)) top_ten_messages"""
    else:
        ranking = f"""grouped AS (
            SELECT {group} label,uid,SUM(n) n,MIN(lo) first_at,MAX(hi) last_at
            FROM raw GROUP BY {group},uid
        ), ranked AS (
            SELECT label,SUM(n) n,MIN(first_at) first_at,MAX(last_at) last_at,
                   COUNT(*) FILTER(WHERE uid<>'') people,MAX(n) FILTER(WHERE uid<>'') top_count,
                   COUNT(*) OVER() matches
            FROM grouped GROUP BY label ORDER BY {ordering} LIMIT ? OFFSET ?
        )"""
        speaker_stats = ""
    # Explicitly follow the bridge table. Without statistics SQLite can choose
    # window -> every person x every text -> pair, doing billions of probes.
    pairs = (
        """chat_windows w CROSS JOIN chat_people p ON p.window_id=w.id
           CROSS JOIN chat_speakers s ON s.person_id=p.id
           CROSS JOIN chat_counts b ON b.id=s.body_id AND b.window_id=w.id"""
        if speaker_id or (lookup and param)
        else """chat_windows w CROSS JOIN chat_counts b ON b.window_id=w.id
           CROSS JOIN chat_speakers s ON s.body_id=b.id
           CROSS JOIN chat_people p ON p.id=s.person_id AND p.window_id=w.id"""
    )
    sql = f"""
    WITH raw(rid,day,body,uid,n,lo,hi) AS MATERIALIZED (
        SELECT w.room_id,w.day,b.body,p.speaker_id,s.times,s.first_at,s.last_at
        FROM {pairs}
        WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
        AND {condition} {"AND instr(b.body,?)>0" if speaker_id else ""}
        UNION ALL
        SELECT value->>0,value->>1,value->>2,value->>3,value->>4,value->>5,value->>6
        FROM json_each(?) WHERE instr(value->>2,?)>0
    ), users AS (
        SELECT uid,COUNT(DISTINCT rid) rooms,SUM(n) hits,MIN(lo) first_at,MAX(hi) last_at
          FROM raw WHERE uid<>'' GROUP BY uid
    ), stats AS (
        SELECT COALESCE(SUM(n),0) total, COUNT(DISTINCT body) distinct_count,
           COALESCE(SUM(n) FILTER(WHERE uid=''),0) unidentified,MAX(hi) updated_at,
           (SELECT COUNT(*) FROM users) participants,
           (SELECT COUNT(*) FROM users WHERE rooms>=2) "returning",
           COUNT(DISTINCT rid) rooms {speaker_stats} FROM raw
    ), {ranking}
    {topic}
    SELECT stats.*,ranked.* {",topics.body topic,topics.hits topic_count" if topic else ""}
    FROM stats LEFT JOIN ranked ON 1 {"LEFT JOIN topics ON topics.day=ranked.label AND topics.pos=1" if topic else ""}
    ORDER BY {ordering}"""
    args = (
        anchor,
        room,
        room,
        start,
        end,
        param,
        *((query,) if speaker_id else ()),
        json.dumps(pending, ensure_ascii=False),
        query,
    )

    # Export the same sorted query in one snapshot. Never fetch a page at a
    # time from changing live counters, or retain a second list of all texts.
    if export:
        rows = c.execute(sql, (*args, -1, 0))
        labels = None
    else:
        rows = c.execute(sql, (*args, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
        if page > 1 and rows[0]["matches"] is None:
            rows = c.execute(sql, (*args, PAGE_SIZE, 0)).fetchall()
            page = 1
        labels = {row["label"] for row in rows if row["label"] is not None}
    profiles = (
        speaker_profiles(c, anchor, room, start, end,
                         labels if view == "speakers" else None, pending_profiles)
        if view in ("speakers", "detail")
        else {}
    )
    names = {}
    if view == "speakers" and (labels or export):
        clause = (
            "" if export else " AND p.speaker_id IN (SELECT value FROM json_each(?))"
        )
        for uid, name, at in c.execute(
            """SELECT p.speaker_id,p.nickname,p.last_at FROM chat_windows w
                  JOIN chat_people p ON p.window_id=w.id WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?)
                  AND w.day BETWEEN ? AND ?"""
            + clause,
            args[:5] if export else (*args[:5], json.dumps(list(labels))),
        ):
            if name and at >= names.get(uid, (0, ""))[0]:
                names[uid] = (at, name)
        for _, _, _, uid, _, _, at, name in pending:
            if (export or uid in labels) and name and at >= names.get(uid, (0, ""))[0]:
                names[uid] = (at, name)
    if export:
        return export(view, rows, names, profiles)
    summary = rows[0]
    return dict(
        **meta,
        room_id=room,
        page=page,
        page_size=PAGE_SIZE,
        matches=summary["matches"] or 0,
        **({key: summary[key] for key in ("repeat_speakers","top_ten_messages")}
           if view == "speakers" else {}),
        **{
            k: summary[k]
            for k in (
                "total",
                "distinct_count",
                "unidentified",
                "updated_at",
                "participants",
                "returning",
                "rooms",
            )
        },
        items=[
            dict(
                text=r["label"],
                count=r["n"],
                people=r["people"],
                top_count=r["top_count"],
                first_at=r["first_at"],
                last_at=r["last_at"],
                **(
                    dict(topic=r["topic"], topic_count=r["topic_count"])
                    if topic
                    else {}
                ),
                **(
                    dict(id=r["label"], nickname=names.get(r["label"], (0, ""))[1])
                    if view == "speakers"
                    else {}
                ),
                **(
                    dict(zip(PROFILE_COLUMNS, profiles.get(r["label"], EMPTY_PROFILE)))
                    if view == "speakers"
                    else {}
                ),
            )
            for r in rows
            if r["label"] is not None
        ],
    )
