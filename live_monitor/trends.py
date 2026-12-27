"""Read-only same-identity trend queries, with one snapshot for all selected rooms."""

from math import ceil
import time
from .read_model import read_query


class Trends:
    @read_query
    def trends(self, identifiers, hours=1, window="rolling", room_id=None):
        """Bounded local samples; nulls and scene/hour changes remain visible."""
        if window == "session":
            if len(identifiers) != 1 or not room_id:
                raise ValueError("本场趋势需要指定一位主播和直播场次")
            return self._session_trend(identifiers[0], room_id, time.time())
        if (
            hours not in {1, 6, 24, 168}
            or window not in {"rolling", "current_hour", "15m", "30m"}
            or len(identifiers) > 20
            or len(set(identifiers)) != len(identifiers)
        ):
            raise ValueError("不支持的趋势查询范围")
        from .database import retention_cutoff

        now = time.time()
        hour_start = int(now // 3600) * 3600
        span = {"15m": 900, "30m": 1800}.get(window, hours * 3600)
        since = max(
            hour_start if window == "current_hour" else now - span,
            retention_cutoff(now),
        )
        bucket = max(30, int(span / 480)) if window == "rolling" else 10
        result = []
        with self.lock:
            names = {}
            aliases = {}
            for row in self.connection.execute(
                "SELECT id,nickname,anchor_id,removed FROM streamers"
            ):
                anchor = row["anchor_id"]
                key = (
                    ("anchor", anchor)
                    if anchor and str(anchor) != "0"
                    else ("entry", row["id"])
                )
                aliases.setdefault(key, []).append(row["id"])
                if not row["removed"]:
                    names[row["id"]] = (row["nickname"], key)
            if any(i not in names for i in identifiers):
                raise ValueError("主播已移出监控，请刷新")
            targets = [(i, a) for i in identifiers for a in aliases[names[i][1]]]
            if len(identifiers) == 1:
                params = [a for i, a in targets]
                where = "streamer_id IN (" + ",".join("?" for _ in params) + ")"
                series = {
                    identifiers[0]: self._snapshot_trend(
                        where, params, since, now, bucket
                    )
                }
            else:
                series = self._batch_trends(targets, since, now, bucket)
            for identifier in identifiers:
                points = series[identifier]
                if window == "current_hour":
                    for point in points:
                        if point["hour_start"] != hour_start:
                            point.update(popularity=None, supporters=None)
                result.append(
                    {
                        "id": identifier,
                        "nickname": names[identifier][0],
                        "points": points,
                    }
                )
        return {
            "series": result,
            "bucket_seconds": bucket,
            "from": since,
            "to": now,
            "window": window,
            "hour_start": hour_start,
        }

    def _batch_trends(self, targets, start, end, bucket):
        # Plan independent indexed range scans as one read; do not build a
        # global window over all channels. An alias moves into its owner's
        # partition before selecting the last observation (timestamp, row id).
        aliases = {}
        for owner, alias in targets:
            aliases.setdefault(owner, []).append(alias)
        series = {i: [] for i in aliases}
        if not series:
            return series
        queries = []
        values = []
        for owner, ids in aliases.items():
            marks = ",".join("?" for _ in ids)
            queries.append(f"""SELECT ? AS owner,s.at,s.room_id,s.hour_start,s.online,s.popularity,s.supporters
                FROM (
                    SELECT room_id,hour_start,MAX(at) stamp FROM snapshots
                    WHERE streamer_id IN ({marks}) AND at BETWEEN ? AND ?
                    GROUP BY CAST(at/? AS INTEGER),room_id,hour_start
                ) bucket CROSS JOIN snapshots s ON s.id=(
                    SELECT MAX(id) FROM snapshots WHERE streamer_id IN ({marks}) AND at=bucket.stamp
                    AND room_id IS bucket.room_id AND hour_start IS bucket.hour_start
                )""")
            values.extend((owner, *ids, start, end, bucket, *ids))
        sql = " UNION ALL ".join(queries)
        for (
            owner,
            at,
            room,
            hour,
            online,
            popularity,
            supporters,
        ) in self.connection.execute(sql, values):
            series[owner].append(
                dict(
                    at=at,
                    room_id=room,
                    hour_start=hour,
                    online=online,
                    popularity=popularity,
                    supporters=supporters,
                )
            )
        for points in series.values():
            points.sort(key=lambda p: p["at"])
        return series

    def _snapshot_trend(self, where, args, start, end, bucket):
        return [
            dict(point)
            for point in self.connection.execute(
                f"""WITH source AS (
            SELECT id,at,room_id,hour_start,online,popularity,supporters, CAST(at / ? AS INTEGER) bucket,
                LAG(at) OVER (PARTITION BY room_id ORDER BY at,id) previous_at
            FROM snapshots WHERE {where} AND at>=? AND at<=?
            ) SELECT at,room_id,hour_start,online,popularity,supporters,gap_online,gap_popularity,gap_supporters FROM (
                SELECT *,ROW_NUMBER() OVER (bins ORDER BY at DESC,id DESC) AS sample,
                  MAX(online IS NULL OR COALESCE(at-previous_at>30,0)) OVER bins gap_online,
                  MAX(popularity IS NULL OR COALESCE(at-previous_at>30,0)) OVER bins gap_popularity,
                  MAX(supporters IS NULL OR COALESCE(at-previous_at>30,0)) OVER bins gap_supporters FROM source
                WINDOW bins AS (PARTITION BY bucket,room_id,hour_start)
            ) WHERE sample=1 ORDER BY at""",
                (bucket, *args, start, end),
            )
        ]

    def _session_trend(self, identifier, room_id, now):
        streamer = self.connection.execute(
            "SELECT anchor_id,nickname FROM streamers WHERE id=? AND removed=0",
            (identifier,),
        ).fetchone()
        if streamer is None:
            raise ValueError("主播已移出监控，请刷新")
        anchor = streamer["anchor_id"]
        session = (
            self.connection.execute(
                """SELECT first_seen,detected_end_at FROM audience_sessions
            WHERE anchor_id=? AND room_id=?""",
                (anchor, room_id),
            ).fetchone()
            if anchor not in ("", "0")
            else None
        )
        where, args = self._identity_filter(identifier)
        from .database import retention_cutoff

        cutoff = retention_cutoff(now)
        end = (
            min(now, session["detected_end_at"])
            if session and session["detected_end_at"]
            else now
        )
        where, args = f"{where} AND room_id=?", (*args, room_id)
        # Legacy ten-second samples can predate the long-term scene's first
        # observation. The stable identity and native room still bind them.
        first = self.connection.execute(
            f"SELECT MIN(at) FROM snapshots WHERE {where} AND at>=? AND at<=?",
            (*args, cutoff, end),
        ).fetchone()[0]
        start = first if first is not None else end
        bucket = 10 * max(1, ceil((end - start) / 36000))
        points = (
            self._snapshot_trend(where, args, start, end, bucket)
            if first is not None
            else []
        )
        # The raw coverage starts at the first real input, even if drawing
        # downsampling chose a later point in that input's bucket.
        archived = (
            self._session_trend_archive(
                anchor,
                room_id,
                session["first_seen"],
                first if first is not None else end + 0.001,
            )
            if session
            else []
        )
        bounds = [points[0]["at"]] if points else []
        if session:
            bounds.append(session["first_seen"])
        return {
            "series": [
                {
                    "id": identifier,
                    "nickname": streamer["nickname"],
                    "points": archived + points,
                }
            ],
            "bucket_seconds": bucket,
            "from": min(bounds) if bounds else now,
            "to": end,
            "window": "session",
            "room_id": room_id,
        }
