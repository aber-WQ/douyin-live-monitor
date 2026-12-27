"""On-demand comparisons. Use retained local observations only."""

from datetime import date, timedelta
from statistics import median
import time

from .reporting import day_key, day_start


def rate(value, seconds, scale=60):
    return (
        value * scale / seconds
        if value is not None and seconds and seconds > 0
        else None
    )


def club_days(c, anchor, days=30):
    end = date.fromisoformat(day_key(time.time()))
    start = end - timedelta(days=days)
    result = []
    previous = None
    for row in c.execute(
        """SELECT day,observed_at,total_members,lit_members FROM fan_club_daily
                 WHERE anchor_id=? AND day BETWEEN ? AND ? ORDER BY day""",
        (anchor, start.isoformat(), end.isoformat()),
    ):
        item = dict(row)
        d = date.fromisoformat(item["day"])
        if previous and d == previous[0] + timedelta(days=1):
            item["change"] = item["lit_members"] - previous[1]
            item["club_change"] = item["total_members"] - previous[2]
        previous = (d, item["lit_members"], item["total_members"])
        if d > start:
            result.append(item)
    return result[::-1]


def _metrics(row):
    observed = row["monitor_seconds"]
    online = row["online_seconds"]
    result = dict(
        at=row["first_seen"],
        last=row["last_live_at"],
        room=row["room_id"],
        closed=row["detected_end_at"] is not None,
        observed=observed,
        online_seconds=online,
        gift_seconds=row["gift_monitor_seconds"],
        avg=rate(row["online_weighted"], online, 1),
        peak=row["online_peak"],
        chats=rate(row["chat_count"], observed),
        entries=rate(row["entry_count"], observed),
        likes=rate(row["like_delta"], row["like_seconds"]),
        intensity=rate(row["chat_count"], row["online_weighted"], 60000)
        if online and observed and abs(online - observed) < 0.01
        else None,
        diamonds=rate(row["known_diamonds"], row["gift_monitor_seconds"], 3600)
        if row["unpriced_quantity"] == 0
        else None,
    )
    result["peak_factor"] = rate(result["peak"], result["avg"], 1)
    if (
        row.get("followers_first")
        and row.get("followers_end")
        and row.get("followers_first_at")
        and row.get("followers_end_at")
        and row["followers_end_at"] > row["followers_first_at"]
    ):
        result["fans"] = row["followers_end"] - row["followers_first"]
        result["fans_hour"] = rate(
            result["fans"], row["followers_end_at"] - row["followers_first_at"], 3600
        )
    return result


MINUTE_SUMS = """SELECT SUM(m.seconds) online_seconds,SUM(m.weighted) online_weighted,
                       MAX(online_peak) online_peak,SUM(chat_count) chat_count,SUM(entry_count) entry_count,
                       SUM(monitor_seconds) monitor_seconds,SUM(gift_monitor_seconds) gift_monitor_seconds,
                       SUM(known_diamonds) known_diamonds,SUM(unpriced_quantity) unpriced_quantity,
                       SUM(like_delta) like_delta,SUM(like_seconds) like_seconds
"""


def compare(c, ids, minutes=0, days=7, period="all", block=None):
    now = time.time()
    since = day_start(day_key(now)) - (days - 1) * 86400
    result = []
    seen = set()
    for identifier in dict.fromkeys(ids):
        s = c.execute(
            "SELECT anchor_id,nickname FROM streamers WHERE id=? AND removed=0",
            (identifier,),
        ).fetchone()
        if not s or not s[0] or s[0] in seen:
            continue
        anchor = s[0]
        seen.add(anchor)
        sessions = []
        # The first observation is not a verified platform start. Skip partial boundary buckets.
        for raw in c.execute(
            """SELECT * FROM audience_sessions WHERE anchor_id=? AND first_seen BETWEEN ? AND ?
                                ORDER BY first_seen DESC,room_id DESC LIMIT 120""",
            (anchor, since, now),
        ):
            row = dict(raw)
            start = row["first_seen"]
            hour = int(start // 3600 + 8) % 24
            if period != "all" and hour // 6 != int(period):
                continue
            if minutes:
                cutoff = start + minutes * 60
                if row["last_live_at"] < cutoff or cutoff > now:
                    continue
                bucket = c.execute(
                    MINUTE_SUMS
                    + """                       FROM audience_minutes m WHERE anchor_id=? AND room_id=? AND minute>=? AND minute<=?""",
                    (anchor, row["room_id"], start, cutoff - 60),
                ).fetchone()
                if not bucket["monitor_seconds"] and not bucket["online_seconds"]:
                    continue
                row.update(dict(bucket), followers_first=None, last_live_at=cutoff)
            sessions.append(_metrics(row))
            if len(sessions) == 8:
                break
        previous = [r for r in sessions[1:] if r["closed"]]
        reference = {}
        for key in (
            "avg",
            "peak",
            "chats",
            "entries",
            "likes",
            "diamonds",
            "fans",
            "fans_hour",
            "intensity",
            "peak_factor",
            "observed",
        ):
            values = [r[key] for r in previous if r.get(key) is not None]
            if values:
                reference[key] = dict(value=median(values), mean=sum(values)/len(values), n=len(values))
        daily = [
            dict(day=d, followers=n, at=at, source=src)
            for d, n, at, src in c.execute(
                """SELECT day,followers,at,source FROM audience_followers_daily WHERE anchor_id=? AND day>=?
            AND at<=? ORDER BY day""",
                (anchor, day_key(since), now),
            )
        ]
        for a, b in zip(daily, daily[1:]):
            if (
                a["source"] == b["source"]
                and day_start(b["day"]) - day_start(a["day"]) == 86400
            ):
                b["change"] = b["followers"] - a["followers"]
        calendar = []
        for raw in c.execute(
            """SELECT * FROM audience_daily_totals WHERE anchor_id=? AND day BETWEEN ? AND ?
                                ORDER BY day DESC""",
            (anchor, day_key(since), day_key(now)),
        ):
            r = dict(raw)
            if block is not None:
                start = day_start(r["day"]) + block * 21600
                if start >= now:
                    continue
                # Keep days outermost so SQLite probes the full (anchor, room, minute) index.
                segment = c.execute(
                    MINUTE_SUMS
                    + """,COUNT(DISTINCT m.room_id) sessions
                    FROM audience_days d CROSS JOIN audience_minutes m
                    ON m.anchor_id=d.anchor_id AND m.room_id=d.room_id
                    AND m.minute>=? AND m.minute+60<=? AND m.minute<?
                    WHERE d.anchor_id=? AND d.day=?""",
                    (start, min(now, start + 21600), start + 21600, anchor, r["day"]),
                ).fetchone()
                if not segment["sessions"]:
                    continue
                r.update(dict(segment))
            calendar.append(
                dict(
                    _metrics(
                        dict(
                            r,
                            first_seen=day_start(r["day"]),
                            last_live_at=None,
                            room_id=None,
                            detected_end_at=None,
                        )
                    ),
                    day=r["day"],
                    sessions=r["sessions"],
                )
            )
        rhythm = c.execute(
            """SELECT COUNT(*) rounds,COUNT(DISTINCT date(first_seen,'unixepoch','+8 hours')) days,
            AVG(CASE WHEN detected_end_at IS NOT NULL AND monitor_seconds>0 THEN monitor_seconds END) avg_seconds,
            SUM(monitor_seconds) duration, MAX(first_seen) latest FROM audience_sessions
            WHERE anchor_id=? AND first_seen BETWEEN ? AND ?""",
            (anchor, since, now),
        ).fetchone()
        result.append(
            dict(
                rhythm=dict(rhythm),
                id=identifier,
                name=s[1],
                sessions=sessions,
                reference=reference,
                followers=daily[::-1],
                calendar=calendar,
            )
        )
    return result
