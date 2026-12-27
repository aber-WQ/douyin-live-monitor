"""Opt-in extended user attributes and interaction identities.

Independent of chat_speakers and entry_people. Everything here comes from the
same already-subscribed websocket frames: the .24 parsing classes simply expose
native fields that the earlier compact classes dropped. No new connection,
message type, platform request or HTTP budget is introduced.

Two read-side shapes:
  * profile_people  - one row per (anchor, room, Beijing day, platform uid),
                      latest observation wins for the whole attribute set.
  * profile_events  - one row per (window, uid, kind, detail), where kind
                      identifies a native event (follow/share/like/club/entry/
                      contributor/seat/gift/rich text/room title).

Both follow the same 10-second transaction and 7-day retention as the .22/.23
boards. Old rows keep NULL for additive columns; nothing is backfilled.
"""

from collections import Counter, OrderedDict, defaultdict
import json
import threading
import time

from .read_model import RecentPages
from .audience import EVENT_LAG_SECONDS
from .chat_board import MAX_KEYS, MAX_REPLAY, PAGE_SIZE, REPLAY_ENTRY, speaker_identity, speaker_profile
from .database import retention_cutoff
from .entry_board import WEALTH_BUCKETS, distribution
from .reporting import day_key

# Native event kinds. Display labels live in the frontend and the exporter.
KINDS = (
    "chat", "entry", "follow", "share", "like",
    "club_join", "club_upgrade", "contributor", "seat",
    "gift_sender", "gift_receiver", "room_title", "chat_meta",
    "rich_text", "emoji", "image", "mention",
)
KIND_LABELS = {
    "chat": "弹幕", "entry": "进场", "follow": "关注", "share": "分享", "like": "点赞",
    "club_join": "加入粉丝团", "club_upgrade": "粉丝团升级",
    "contributor": "贡献榜", "seat": "席位", "gift_sender": "送礼人",
    "gift_receiver": "收礼人", "room_title": "直播标题", "chat_meta": "弹幕属性",
    "rich_text": "富文本", "emoji": "表情", "image": "图片", "mention": "艾特的人",
}

# Additive attribute columns on profile_people, mirroring chat_people names
# where the meaning is identical. NULL means unknown, never "no badge".
ATTRIBUTE_COLUMNS = (
    "display_id", "club_level", "club_state", "wealth_level",
    "sec_uid", "short_id", "gender", "signature", "user_level", "experience",
    "city", "verified", "following_count", "follower_count",
    "fan_ticket_count", "age_range", "avatar_thumb", "club_name", "club_badge",
    "prefer_club", "wealth_name", "wealth_total_diamond", "wealth_now_diamond",
    "wealth_min_diamond", "wealth_max_diamond", "wealth_upgrade_need",
    "wealth_score", "open_id",
)
ATTRIBUTE_MIGRATIONS = (
    ("display_id", "TEXT"), ("club_level", "INTEGER"), ("club_state", "INTEGER"),
    ("wealth_level", "INTEGER"), ("sec_uid", "TEXT"), ("short_id", "TEXT"),
    ("gender", "INTEGER"), ("signature", "TEXT"), ("user_level", "INTEGER"),
    ("experience", "INTEGER"), ("city", "TEXT"), ("verified", "INTEGER"),
    ("following_count", "INTEGER"), ("follower_count", "INTEGER"),
    ("fan_ticket_count", "INTEGER"), ("age_range", "INTEGER"),
    ("avatar_thumb", "TEXT"), ("club_name", "TEXT"), ("club_badge", "TEXT"),
    ("prefer_club", "TEXT"), ("wealth_name", "TEXT"),
    ("wealth_total_diamond", "INTEGER"), ("wealth_now_diamond", "INTEGER"),
    ("wealth_min_diamond", "INTEGER"), ("wealth_max_diamond", "INTEGER"),
    ("wealth_upgrade_need", "INTEGER"), ("wealth_score", "INTEGER"),
    ("open_id", "TEXT"),
)

MAX_DETAIL = 512

# Only native events attributed to their actor. A seat, mention or gift recipient
# cannot establish participation. Counts refer to observed messages, not units.
ACTIONS = ("chat", "like", "follow", "share", "club_join", "club_upgrade", "gift_sender")
COHORT_FILTERS = ("entry", "repeat_rooms", *ACTIONS)


def _text(value, limit=MAX_DETAIL):
    return (str(value or "").strip().replace("\x00", "")[:limit]) or None


def _number(value):
    try:
        value = int(value or 0)
    except (TypeError, ValueError):
        return None
    return value if 0 < value < 2**63 else None


def _flag(value):
    return 1 if value else (0 if value is not None and not value else None)


def attributes(user, anchor, open_id=""):
    """Extract the .24 native attributes without inferring anything."""
    base = speaker_profile(user, anchor)
    out = {name: None for name in ATTRIBUTE_COLUMNS}
    out["display_id"], out["club_level"], out["club_state"], out["wealth_level"] = base
    if not user:
        out["open_id"] = _text(open_id, 128)
        return out

    def get(name, default=None):
        return getattr(user, name, default)

    out["sec_uid"] = _text(get("sec_uid"), 128)
    out["short_id"] = str(get("short_id") or "") or None
    out["gender"] = _number(get("gender"))
    out["signature"] = _text(get("signature"), 256)
    out["user_level"] = _number(get("level"))
    out["experience"] = _number(get("experience"))
    out["city"] = _text(get("city"), 128)
    if not hasattr(user, "is_set") or ("verified" in getattr(user, "__dataclass_fields__", {}) and user.is_set("verified")):
        out["verified"] = _flag(get("verified"))
    out["age_range"] = _number(get("age_range"))
    out["fan_ticket_count"] = _number(get("fan_ticket_count"))
    out["open_id"] = _text(open_id, 128)

    follow = get("follow_info")
    if follow is not None:
        out["following_count"] = _number(getattr(follow, "following_count", 0))
        out["follower_count"] = _number(getattr(follow, "follower_count", 0))

    avatar = get("avatar_thumb")
    if avatar is not None:
        urls = getattr(avatar, "url_list_list", None) or []
        out["avatar_thumb"] = _text(urls[0], 512) if urls else None

    grade = get("pay_grade")
    if grade is not None:
        out["wealth_name"] = _text(getattr(grade, "name", ""), 128)
        for key, native in (
            ("wealth_total_diamond", "total_diamond_count"),
            ("wealth_now_diamond", "now_diamond"),
            ("wealth_min_diamond", "this_grade_min_diamond"),
            ("wealth_max_diamond", "this_grade_max_diamond"),
            ("wealth_upgrade_need", "upgrade_need_consume"),
            ("wealth_score", "score"),
        ):
            out[key] = _number(getattr(grade, native, 0))

    club = get("fans_club")
    data = getattr(club, "data", None) if club is not None else None
    owner = int(getattr(data, "anchor_id", 0) or 0) if data is not None else 0
    # A badge belonging to another anchor is not evidence for this room.
    if not owner or not anchor or str(owner) == str(anchor):
        if data is not None:
            out["club_name"] = _text(getattr(data, "club_name", ""), 128)
            badge = getattr(data, "badge", None)
            out["club_badge"] = _text(getattr(badge, "title", "") if badge is not None else "", 128)
        prefer = getattr(club, "prefer_data", None) if club is not None else None
        if prefer:
            out["prefer_club"] = _text(
                json.dumps(
                    {str(k): int(getattr(v, "level", 0) or 0) for k, v in sorted(prefer.items())},
                    ensure_ascii=False,
                ),
                MAX_DETAIL,
            )
    return out


def rich_pieces(text):
    """Return (kind, detail) pairs for a native Text message."""
    if text is None:
        return []
    pieces = getattr(text, "pieces_list", None) or []
    result = []
    for piece in pieces:
        value = _text(getattr(piece, "string_value", ""))
        if value:
            result.append(("rich_text", value))
        mentioned = getattr(piece, "user_value", None)
        user = getattr(mentioned, "user", None) if mentioned is not None else None
        if user is not None:
            uid, name = speaker_identity(user)
            if uid or name:
                result.append(("mention", _text(name or uid, 128)))
        image = getattr(piece, "image_value", None)
        holder = getattr(image, "image", None) if image is not None else None
        urls = getattr(holder, "url_list_list", None) or [] if holder is not None else []
        if urls:
            result.append(("image", _text(urls[0], 512)))
    key = _text(getattr(text, "key", ""), 128)
    if key:
        result.append(("emoji", key))
    return result


def initialize(c):
    c.executescript("""
        CREATE TABLE IF NOT EXISTS profile_windows(
          id INTEGER PRIMARY KEY,anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,day TEXT NOT NULL,
          first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,UNIQUE(anchor_id,room_id,day));
        CREATE INDEX IF NOT EXISTS profile_retention ON profile_windows(day);
        CREATE TABLE IF NOT EXISTS profile_people(
          id INTEGER PRIMARY KEY, window_id INTEGER NOT NULL, speaker_id TEXT NOT NULL,
          nickname TEXT NOT NULL,
          times INTEGER NOT NULL, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
          UNIQUE(window_id,speaker_id));
        CREATE TABLE IF NOT EXISTS profile_events(
          id INTEGER PRIMARY KEY, window_id INTEGER NOT NULL, speaker_id TEXT NOT NULL,
          nickname TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL,
          times INTEGER NOT NULL, first_at INTEGER NOT NULL, last_at INTEGER NOT NULL,
          UNIQUE(window_id,speaker_id,kind,detail));
        CREATE TABLE IF NOT EXISTS profile_replay(
          anchor_id TEXT NOT NULL,room_id TEXT NOT NULL,expires INTEGER NOT NULL, recent BLOB NOT NULL,
          PRIMARY KEY(anchor_id,room_id)) WITHOUT ROWID;
    """)
    columns = {row[1] for row in c.execute("PRAGMA table_info(profile_people)")}
    for field, kind in ATTRIBUTE_MIGRATIONS:
        if field not in columns:
            c.execute(f"ALTER TABLE profile_people ADD COLUMN {field} {kind}")


def prune(c, now):
    cutoff = day_key(retention_cutoff(now))
    for (wid,) in c.execute(
        "SELECT id FROM profile_windows WHERE day<?", (cutoff,)
    ).fetchall():
        c.execute("DELETE FROM profile_people WHERE window_id=?", (wid,))
        c.execute("DELETE FROM profile_events WHERE window_id=?", (wid,))
        c.execute("DELETE FROM profile_windows WHERE id=?", (wid,))
    c.execute("DELETE FROM profile_replay WHERE expires<?", (now,))


def _upsert(c, table, columns, values, key_columns):
    """Insert-or-update with latest-observation-wins semantics."""
    names = ", ".join(columns)
    marks = ", ".join("?" for _ in columns)
    conflict = ", ".join(key_columns)
    updates = ["times=times+excluded.times",
               "first_at=MIN(first_at,excluded.first_at)",
               "last_at=MAX(last_at,excluded.last_at)"]
    for col in columns:
        if col in ("times", "first_at", "last_at") or col in key_columns:
            continue
        if col == "nickname":
            updates.append(
                "nickname=CASE WHEN excluded.nickname<>'' AND "
                "(excluded.last_at>=last_at OR nickname='') THEN excluded.nickname ELSE nickname END"
            )
        elif col in ("club_level", "club_state", "club_name", "club_badge"):
            updates.append(f"{col}=CASE WHEN excluded.last_at>=last_at AND excluded.club_state IS NOT NULL "
                           f"THEN excluded.{col} ELSE {col} END")
        else:
            updates.append(
                f"{col}=CASE WHEN excluded.last_at>=last_at AND excluded.{col} IS NOT NULL "
                f"THEN excluded.{col} ELSE {col} END"
            )
    sql = (f"INSERT INTO {table}({names}) VALUES({marks}) "
           f"ON CONFLICT({conflict}) DO UPDATE SET " + ", ".join(updates))
    c.execute(sql, values)


def save_counts(c, windows, people, events, checkpoints):
    window_keys = {
        scope: c.execute(
            """
        INSERT INTO profile_windows(anchor_id,room_id,day,first_at,last_at) VALUES(?,?,?,?,?)
        ON CONFLICT(anchor_id,room_id,day) DO UPDATE SET
          first_at=MIN(first_at,excluded.first_at),last_at=MAX(last_at,excluded.last_at)
        RETURNING id""",
            (*scope, lo, hi),
        ).fetchone()[0]
        for scope, (_, lo, hi) in windows.items()
    }
    cols = ("window_id", "speaker_id", "nickname", *ATTRIBUTE_COLUMNS,
            "times", "first_at", "last_at")
    for key, (n, lo, hi, nickname, attrs) in people.items():
        _upsert(c, "profile_people", cols,
                (window_keys[key[:3]], key[3], nickname,
                 *(attrs.get(name) for name in ATTRIBUTE_COLUMNS), n, lo, hi),
                ("window_id", "speaker_id"))
    for key, (n, lo, hi, nickname) in events.items():
        _upsert(c, "profile_events",
                ("window_id", "speaker_id", "nickname", "kind", "detail",
                 "times", "first_at", "last_at"),
                (window_keys[key[:3]], key[3], nickname, key[4], key[5], n, lo, hi),
                ("window_id", "speaker_id", "kind", "detail"))
    c.executemany("INSERT OR REPLACE INTO profile_replay VALUES(?,?,?,?)", checkpoints)


def _merge_attributes(prior, new):
    merged = prior.copy()
    for k, v in new.items():
        if k in ("club_state", "club_level", "club_name", "club_badge"):
            if new.get("club_state") is None:
                continue
        elif v is None:
            continue
        merged[k] = v
    return merged


def _combine(rows, key, n, first, last, *payload):
    if key in rows:
        old_n, old_lo, old_hi, *old = rows[key]
        if payload:
            older, newer = (old, payload) if last >= old_hi else (payload, old)
            payload = [newer[0] or older[0]]
            if len(newer) > 1:
                payload.append(_merge_attributes(older[1], newer[1]))
        n, first, last = old_n+n, min(old_lo,first), max(old_hi,last)
    rows[key] = (n, first, last, *payload)


class ProfileBoard:
    def __init__(self, db):
        self.db = db
        self.pages = RecentPages()
        self.flush_epoch = 0
        self.lock = threading.Lock()
        self.writer = threading.Lock()
        # Reuse the .23 entry switch: no new capture switch or data source.
        self.enabled = db.setting("entry_board_enabled", {})
        self.pending = {}
        self.pending_events = {}
        self.revisions = {}
        self.skipped = {}
        self.signals = None
        self.seen = {}
        now = time.time()
        with db.readers.snapshot() as c:
            for anchor, room, _, recent in c.execute(
                "SELECT * FROM profile_replay WHERE expires>=?", (now,)
            ):
                self.seen[anchor, room] = OrderedDict(REPLAY_ENTRY.iter_unpack(recent))

    def sync_enabled(self, choices):
        with self.lock:
            self.enabled = dict(choices)

    def flags(self, row):
        anchor = str(row["anchor_id"])
        with self.lock:
            return {"profile_revision": self.revisions.get(anchor, 0)}

    def observe(self, streamer, room, message_id, now, user=None, kind="", detail="",
                events=None, attrs=None, open_id=""):
        anchor = str(streamer["anchor_id"])
        raw = list(events) if events is not None else ([(kind, detail)] if kind in KINDS else [])
        pairs = []
        for item in raw:
            k, d, owner = (*item, user) if len(item) == 2 else item
            if k in KINDS:
                pairs.append((k, _text(d) or "", owner))
        if (
            not isinstance(message_id, int)
            or not 0 < message_id < 2**64
            or not pairs
            or self.enabled.get(streamer["id"]) != anchor
        ):
            return
        now = int(now)
        room = str(room)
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
            observed = set()
            batch_keys = set()
            for k, d, owner in pairs:
                uid, nickname = speaker_identity(owner) if owner is not None else ("", "")
                key = (anchor, room, day_key(now), uid, k, d)
                if key in batch_keys:
                    continue
                batch_keys.add(key)
                if (len(self.pending) + len(self.pending_events) >= MAX_KEYS
                        and key not in self.pending_events):
                    self.skipped[key[:3]] = self.skipped.get(key[:3], 0) + 1
                    continue
                _combine(self.pending_events, key, 1, now, now, nickname)
                if uid and uid not in observed:
                    observed.add(uid)
                    values = attributes(owner, anchor, open_id) if attrs is None else attrs
                    pkey = (anchor, room, day_key(now), uid)
                    _combine(self.pending, pkey, 1, now, now, nickname, values)

    def flush(self):
        with self.writer:
            now = time.time()
            with self.lock:
                for scope, recent in list(self.seen.items()):
                    while recent and next(iter(recent.values())) < now:
                        recent.popitem(last=False)
                    if not recent:
                        del self.seen[scope]
                if not self.pending and not self.pending_events:
                    return
                self.flush_epoch += 1
                batch, self.pending = self.pending, {}
                events, self.pending_events = self.pending_events, {}
                replay = {scope: list(ids.items()) for scope, ids in self.seen.items()}
            try:
                windows = {}
                people = {}
                ev = {}
                for (anchor, room, day, uid), (n, first, last, nickname, attrs) in batch.items():
                    _combine(windows, (anchor, room, day), 1, first, last)
                    _combine(people, (anchor, room, day, uid), n, first, last, nickname, attrs)
                for (anchor, room, day, uid, kind, detail), (n, first, last, nickname) in events.items():
                    _combine(windows, (anchor, room, day), 1, first, last)
                    _combine(ev, (anchor, room, day, uid, kind, detail), n, first, last, nickname)
                active_rooms = {key[:2] for key in windows}
                checkpoints = [
                    (*key, rows[-1][1], b"".join(REPLAY_ENTRY.pack(*pair) for pair in rows))
                    for key, rows in replay.items()
                    if key in active_rooms
                ]
                with self.db.lock, self.db.connection as c:
                    save_counts(c, windows, people, ev, checkpoints)
            except Exception:
                with self.lock:
                    for key, values in batch.items():
                        _combine(self.pending, key, *values)
                    for key, values in events.items():
                        _combine(self.pending_events, key, *values)
                raise

    def read(self, identifier, room_id=None, query="", page=1, *,
             start_day=None, end_day=None, view="people", kind=None, export=None):
        from datetime import date
        if kind and kind not in (COHORT_FILTERS if view == "engagement" else KINDS if view == "events" else ()):
            raise ValueError("未知事件筛选")
        if view not in ("people", "events", "engagement"):
            raise ValueError("未知视图")
        now = time.time()
        cutoff, end = day_key(retention_cutoff(now)), day_key(now)
        by_date = start_day is not None or end_day is not None
        if by_date:
            if room_id is not None or not start_day or not end_day:
                raise ValueError("按日期查询需指定起止日期，不能同时限定场次")
            if (date.fromisoformat(start_day).isoformat() != start_day
                    or date.fromisoformat(end_day).isoformat() != end_day
                    or not cutoff <= start_day <= end_day <= end):
                raise ValueError("请选择最近 7 天内的有效日期范围")
            cutoff, end = start_day, end_day
        with self.db.readers.snapshot() as c:
            with self.writer:
                row = c.execute(
                    "SELECT anchor_id FROM streamers WHERE id=? AND removed=0", (identifier,)
                ).fetchone()
                if not row:
                    raise ValueError("主播已移出监控")
                anchor = row[0]
                with self.lock:
                    enabled = self.enabled.get(identifier) == anchor
                    version = self.revisions.get(anchor, 0)
                    page_key = None if export else (
                        identifier, anchor, version, self.flush_epoch, enabled, cutoff, end, by_date,
                        room_id, query, page, view, kind,
                    )
                    overview_key = None if export or query else (
                        "overview", identifier, anchor, version, self.flush_epoch, enabled,
                        cutoff, end, by_date, room_id,
                    )
                    cached = self.pages.get(page_key)
                    if cached is not None:
                        return cached
                    pending_people = [
                        [room, day, uid, nickname, *(attrs.get(k) for k in ATTRIBUTE_COLUMNS),
                         n, lo, hi, 2**62]
                        for (a, room, day, uid), (n, lo, hi, nickname, attrs) in self.pending.items()
                        if a == anchor and cutoff <= day <= end
                    ]
                    pending_events = [
                        [room, day, uid, nickname, kind, detail, n, lo, hi, 2**62]
                        for (a, room, day, uid, kind, detail), (n, lo, hi, nickname)
                        in self.pending_events.items()
                        if a == anchor and cutoff <= day <= end
                    ]
                    skipped = dict(self.skipped)
            windows = {}
            for rid, lo, hi in c.execute(
                """SELECT room_id,MIN(first_at),MAX(last_at) FROM profile_windows
                   WHERE anchor_id=? AND day BETWEEN ? AND ? GROUP BY room_id""",
                (anchor, cutoff, end),
            ):
                _combine(windows, rid, 1, lo, hi)
            for p in pending_people + pending_events:
                _combine(windows, p[0], 1, p[-3], p[-2])
            sessions = sorted(
                [dict(room_id=rid, first_at=a, last_at=b) for rid, (_, a, b) in windows.items()],
                key=lambda s: s["last_at"], reverse=True,
            )
            room = None if by_date else room_id
            pp = [p for p in pending_people if room is None or p[0] == room]
            pe = [p for p in pending_events if room is None or p[0] == room]
            q = (query or "").strip()

            if view == "engagement":
                result = _engagement(c, anchor, room, cutoff, end, pp, pe, q, kind, page, export)
                if export:
                    return result
                response = dict(streamer_id=identifier, room_id=room, enabled=enabled, revision=version,
                            sessions=sessions, view=view, **result,
                            skipped=sum(n for (a, rid, day), n in skipped.items()
                                        if a == anchor and (room is None or room == rid) and cutoff <= day <= end))
                return self.pages.keep(page_key, response)
            person_args = (c, anchor, room, cutoff, end, pp)
            paged = view == "events" and not q and not export
            # Both tabs show the same aggregate headers. Keep only counts, never
            # the seven-day population or the full list of event details.
            overview = self.pages.get(overview_key) if paged else None
            if view == "events" and not paged:
                event_rows = _dedup_events(c, anchor, room, cutoff, end, pe, q)
                event_rows.sort(key=lambda r: (-r["times"], r["first_at"], r["uid"], r["kind"], r["detail"]))
                if export:
                    return export([r for r in event_rows if r["kind"] == kind] if kind else event_rows, view)
            if overview is None:
                columns = ("club_level", "club_state", "wealth_level", "city")
                if q:
                    columns += ("display_id", "sec_uid")
                people_rows = _dedup_people(*person_args, columns=ATTRIBUTE_COLUMNS if export else columns)
                if q:
                    folded = q.casefold()
                    people_rows = [
                        r for r in people_rows if any(
                            folded in str(r.get(k) or "").casefold()
                            for k in ("uid", "nickname", "display_id", "sec_uid", "city")
                        )
                    ]
                if view == "people":
                    people_rows.sort(key=lambda r: (-r["times"], r["first_at"], r["uid"]))
                    if export:
                        return export(people_rows, view)
                if view == "people" or paged:
                    only = [r["uid"] for r in people_rows] if q else None
                    event_rows = _event_summary(c, anchor, room, cutoff, end, pe, only)
                overview = _profile_overview(people_rows, event_rows, grouped=view == "people" or paged)
                self.pages.keep(overview_key, overview)
            summary, counts = overview
            event_count, event_people = counts.get(kind or None, (0, 0))
            matches = summary["people"] if view == "people" else event_count
            if page > 1 and (page - 1) * PAGE_SIZE >= matches:
                page = 1
            cities = Counter()
            if paged:
                page_rows = _paged_events(c, anchor, room, cutoff, end, pe, kind, page) if matches else []
            elif view == "events":
                if kind:
                    event_rows = [r for r in event_rows if r["kind"] == kind]
                page_rows = event_rows[(page - 1)*PAGE_SIZE:page*PAGE_SIZE]
            else:
                cities.update(p["city"] for p in people_rows if p["city"])
                ids = [r["uid"] for r in people_rows[(page-1)*PAGE_SIZE:page*PAGE_SIZE]]
                visible = {r["uid"]: r for r in _dedup_people(*person_args, ids=ids)}
                page_rows = [visible[uid] for uid in ids]
                for r in event_rows:
                    if r["uid"] in visible:
                        visible[r["uid"]].setdefault("actions", {})[r["kind"]] = r["times"]
            response = dict(
                cities=cities.most_common(8), city_known=sum(cities.values()),
                streamer_id=identifier, room_id=room, enabled=enabled,
                revision=version, sessions=sessions, view=view,
                page=page, page_size=PAGE_SIZE, matches=matches, items=page_rows,
                event_rows=event_count, event_people=event_people,
                columns=list(ATTRIBUTE_COLUMNS), **summary,
                skipped=sum(
                    n for (uid, rid, day), n in skipped.items()
                    if uid == anchor and (room is None or room == rid) and cutoff <= day <= end
                ),
            )
            return self.pages.keep(page_key, response)


def _profile_overview(people, events, *, grouped):
    by_kind = defaultdict(lambda: {"n": 0, "groups": 0, "people": set()})
    users = set()
    for row in events:
        slot = by_kind[row["kind"]]
        slot["n"] += row["times"]
        slot["groups"] += row["groups"] if grouped else 1
        if row["uid"]:
            slot["people"].add(row["uid"])
            users.add(row["uid"])
    kinds = [
        dict(kind=k, label=KIND_LABELS.get(k, k), times=v["n"], people=len(v["people"]))
        for k, v in sorted(by_kind.items(), key=lambda x: -x[1]["n"])
    ]
    counts = {k: (v["groups"], len(v["people"])) for k, v in by_kind.items()}
    counts[None] = (sum(v["groups"] for v in by_kind.values()), len(users))
    return dict(total=sum(r["times"] for r in people), people=len(people),
                kinds=kinds, **distribution(people)), counts


def _dedup_people(c, anchor, room, cutoff, end, pending, *, columns=ATTRIBUTE_COLUMNS, ids=None):
    """Use the narrow projection for counts, hydrate wide attributes for visible IDs only."""
    cols = ", ".join(f"p.{k}" for k in columns)
    args = (anchor, room, room, cutoff, end)
    condition = ""
    if ids is not None:
        if not ids:
            return []
        condition = " AND p.speaker_id IN (SELECT value FROM json_each(?))"
        args += (json.dumps(sorted(ids)),)
    people = {}
    for row in c.execute(
        f"""SELECT p.speaker_id,p.nickname,{cols},p.times,p.first_at,p.last_at
             FROM profile_windows w JOIN profile_people p ON p.window_id=w.id
             WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?{condition}
             ORDER BY p.last_at,p.id""", args):
        uid, name, *values, n, lo, hi = row
        _combine(people, uid, n, lo, hi, name, dict(zip(columns,values)))
    indices = [ATTRIBUTE_COLUMNS.index(k) + 4 for k in columns]
    for record in sorted(pending, key=lambda p: p[-2]):
        uid = record[2]
        if ids is None or uid in ids:
            attrs = {k: record[i] for k, i in zip(columns, indices)}
            _combine(people, uid, *record[-4:-1], record[3], attrs)
    return [dict(uid=uid,nickname=name,**attrs,times=n,first_at=lo,last_at=hi)
            for uid,(n,lo,hi,name,attrs) in people.items()]


def _window_ids(c, anchor, room, start, end):
    return [r[0] for r in c.execute(
        """SELECT id FROM profile_windows WHERE anchor_id=?
           AND (? IS NULL OR room_id=?) AND day BETWEEN ? AND ?""",
        (anchor, room, room, start, end))]


def _paged_events(c, anchor, room, start, end, pending, kind, page):
    """Rank only event keys. Resolve a nonempty latest name for the page, not the entire history."""
    windows = _window_ids(c, anchor, room, start, end)
    extra = [row for row in pending if not kind or row[4] == kind]
    if len(windows) == 1 and not extra:
        return [dict(row) for row in c.execute(
            """SELECT speaker_id uid,nickname,kind,detail,times,first_at,last_at
               FROM profile_events WHERE window_id=? AND (? IS NULL OR kind=?)
               ORDER BY times DESC,first_at,uid,kind,detail LIMIT ? OFFSET ?""",
            (windows[0], kind, kind, PAGE_SIZE, (page-1)*PAGE_SIZE))]
    grouped = c.execute(
        """WITH events(uid,kind,detail,n,lo,hi) AS (
             SELECT speaker_id,kind,detail,times,first_at,last_at FROM profile_events
              WHERE window_id IN (SELECT value FROM json_each(?)) AND (? IS NULL OR kind=?)
             UNION ALL SELECT value->>2,value->>4,value->>5,value->>6,value->>7,value->>8
                FROM json_each(?)
           )
           SELECT uid,kind,detail,SUM(n) times,MIN(lo) first_at,MAX(hi) last_at
            FROM events GROUP BY uid,kind,detail
            ORDER BY times DESC,first_at,uid,kind,detail LIMIT ? OFFSET ?""",
        (json.dumps(windows), kind, kind, json.dumps(extra, ensure_ascii=False),
         PAGE_SIZE, (page-1)*PAGE_SIZE))
    rows = [dict(r) for r in grouped]
    if not rows:
        return []
    labels = {(r["uid"],r["kind"],r["detail"]): (-1,-1,"") for r in rows}
    for uid, k, d, hi, pos, name in c.execute(
        """SELECT e.speaker_id,e.kind,e.detail,e.last_at,e.id,e.nickname
           FROM json_each(?) keys CROSS JOIN json_each(?) windows CROSS JOIN profile_events e
           ON e.window_id=windows.value AND e.speaker_id=keys.value->>0
              AND e.kind=keys.value->>1 AND e.detail=keys.value->>2 WHERE e.nickname<>''""",
        (json.dumps(list(labels), ensure_ascii=False), json.dumps(windows))):
        key = (uid,k,d)
        labels[key] = max(labels[key], (hi,pos,name))
    for _, _, uid, name, k, d, _, _, hi, pos in extra:
        key = (uid,k,d)
        if key in labels and name:
            labels[key] = max(labels[key], (hi,pos,name))
    for row in rows:
        row["nickname"] = labels[(row["uid"],row["kind"],row["detail"])][2]
    return rows


class _LatestEventName:
    """Prefer the newest nonempty name, breaking timestamp ties by persistence order."""

    def __init__(self):
        self.best = (-1, -1)
        self.name = ""

    def step(self, name, at, pos):
        if name and (at, pos) >= self.best:
            self.best, self.name = (at, pos), name

    def finalize(self):
        return self.name


def _dedup_events(c, anchor, room, cutoff, end, pending, query=""):
    """Search the final event identity. Filtering raw names would drop counts after a rename."""
    windows = _window_ids(c, anchor, room, cutoff, end)
    if len(windows) == 1 and not pending:
        sql = """SELECT speaker_id uid,nickname,kind,detail,times,first_at,last_at
                 FROM profile_events WHERE window_id=?"""
        args = (windows[0],)
    else:
        c.create_aggregate("latest_event_name", 3, _LatestEventName)
        sql = """WITH raw(uid,name,kind,detail,n,lo,hi,pos) AS (
                    SELECT speaker_id,nickname,kind,detail,times,first_at,last_at,id
                      FROM profile_events WHERE window_id IN (SELECT value FROM json_each(?))
                    UNION ALL
                    SELECT value->>2,value->>3,value->>4,value->>5,value->>6,value->>7,
                           value->>8,value->>9 FROM json_each(?)
                 )
                 SELECT uid,latest_event_name(name,hi,pos) nickname,kind,detail,
                        SUM(n) times,MIN(lo) first_at,MAX(hi) last_at
                   FROM raw GROUP BY uid,kind,detail"""
        args = (json.dumps(windows), json.dumps(pending, ensure_ascii=False))
    if query:
        q = query.casefold()
        kinds = {k for k in KINDS if query in KIND_LABELS.get(k, "") or q in k.casefold()}
        if q == query.upper():
            # Numeric IDs and Chinese terms need no Unicode case folding.
            clause = """instr(uid,?) OR instr(nickname,?) OR instr(detail,?)
                        OR kind IN (SELECT value FROM json_each(?))"""
            args += (q, q, q, json.dumps(sorted(kinds)))
        else:
            def matches(uid, name, kind, detail):
                return kind in kinds or q in name.casefold() or q in uid.casefold() or q in detail.casefold()

            c.create_function("matches_profile_event", 4, matches)
            clause = "matches_profile_event(uid,nickname,kind,detail)"
        sql = f"SELECT * FROM ({sql}) WHERE {clause}"
    return [dict(row) for row in c.execute(sql, args)]


def _event_summary(c, anchor, room, cutoff, end, pending, only=None):
    args = (anchor, room, room, cutoff, end)
    condition = ""
    if only is not None:
        if not only:
            return []
        selected = set(only)
        pending = [p for p in pending if p[2] in selected]
        condition = " AND e.speaker_id IN (SELECT value FROM json_each(?))"
        args += (json.dumps(only),)
    return c.execute(f"""
        WITH events(uid,kind,detail,n) AS (
            SELECT e.speaker_id,e.kind,e.detail,e.times FROM profile_windows w
              JOIN profile_events e ON e.window_id=w.id
             WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?{condition}
            UNION ALL
            SELECT value->>2,value->>4,value->>5,value->>6 FROM json_each(?)
        )
        SELECT uid,kind,SUM(n) times,COUNT(DISTINCT detail) groups
          FROM events GROUP BY uid,kind""",
        (*args, json.dumps(pending,ensure_ascii=False))).fetchall()

def _engagement(c, anchor, room, start, end, pending, events, query, kind, page, export):
    """Intersect by room *before* combining a viewer across the selected rooms."""
    fields = ("entry", *ACTIONS)
    counts = ", ".join(f"SUM(times) FILTER (WHERE kind='{field}')" for field in fields)
    # Group in SQLite, without copying event details or full profiles to the caller.
    select = f"""SELECT w.room_id,e.speaker_id,{counts}
        FROM profile_windows w JOIN profile_events e ON e.window_id=w.id
        WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
          AND e.speaker_id<>'' AND kind IN ({','.join('?' for _ in fields)})
        GROUP BY w.room_id,e.speaker_id"""
    rooms = {(rid, uid): values for rid, uid, *values in
             c.execute(select, (anchor, room, room, start, end, *fields))}
    for rid, _, uid, _, action, _, n, *_ in events:
        if uid and action in fields:
            values = rooms.setdefault((rid, uid), [None] * len(fields))
            i = fields.index(action)
            values[i] = (values[i] or 0) + n
    users = {}
    for (_, uid), counts in rooms.items():
        if not counts[0]:
            continue
        row = users.setdefault(uid, dict(uid=uid, rooms=0))
        row["rooms"] += 1
        for field, n in zip(fields, counts):
            if n:
                row[field] = row.get(field, 0) + n
    del rooms

    # Match only the latest nonempty identity labels, pending and committed.
    for uid, name, display, stamp in c.execute("""
        SELECT p.speaker_id,p.nickname,p.display_id,p.last_at
        FROM profile_windows w JOIN profile_people p ON p.window_id=w.id
        WHERE w.anchor_id=? AND (? IS NULL OR w.room_id=?) AND w.day BETWEEN ? AND ?
        ORDER BY p.last_at,p.id""", (anchor,room,room,start,end)):
        if uid in users:
            _label(users[uid], name, display, stamp)
    for _, _, uid, name, display, *rest in pending:
        if uid in users:
            _label(users[uid], name, display, rest[-2])
    q = query.casefold()
    rows = []
    for row in users.values():
        row.pop("_name_at", None)
        row.pop("_display_at", None)
        if not q or any(q in (row.get(k) or "").casefold() for k in ("uid", "nickname", "display_id")):
            rows.append(row)
    summary = {k: sum(bool(r.get(k)) for r in rows) for k in fields}
    summary["repeat_rooms"] = sum(r["rooms"] >= 2 for r in rows)
    total = sum(r["entry"] for r in rows)
    if kind == "repeat_rooms":
        rows = [r for r in rows if r["rooms"] >= 2]
    elif kind:
        rows = [r for r in rows if r.get(kind)]
    sort = "rooms" if kind == "repeat_rooms" else kind or "entry"
    rows.sort(key=lambda r: (-r[sort], -r["entry"], r["uid"]))
    if export:
        return export(rows, "engagement")
    if (page-1)*PAGE_SIZE >= len(rows):
        page = 1
    return dict(summary=summary, matches=len(rows), total=total, page=page, page_size=PAGE_SIZE,
                items=rows[(page-1)*PAGE_SIZE:page*PAGE_SIZE])


def _label(row, name, display, stamp):
    if name and stamp >= row.get("_name_at", 0):
        row.update(nickname=name, _name_at=stamp)
    if display and stamp >= row.get("_display_at", 0):
        row.update(display_id=display, _display_at=stamp)
