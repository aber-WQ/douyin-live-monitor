"""Independent projections of the same local 10-second observation, no network polling."""

import time

from .gift_recovery import recovery_due
from .hourly_metrics import fields
from .public_monitor import PublicMonitor


def _sample_row(monitor, room, metrics, now):
    row = room.view()
    row.update(
        fields(
            metrics,
            row.get("anchor_id"),
            row.get("room_id"),
            int(now // 3600) * 3600,
            now,
        )
    )
    if (
        hasattr(monitor, "pk")
        and row.get("stream_status") == "live"
        and row.get("room_id")
    ):
        row["audience_pk"] = monitor.pk.audience_observation(
            row["anchor_id"], row["room_id"]
        )
    return row


def _check_worker(monitor, worker, now):
    monitor.state_changed(worker)
    if (
        getattr(worker, "transport", None) != "message_ws"
        or worker.state.get("status") != "live"
    ):
        return
    attempts = worker.gift_recovery_attempts
    attempts[:] = [t for t in attempts if 0 <= now - t < 1800]
    if recovery_due(worker.diagnostics.snapshot(), attempts, now):
        try:
            monitor.reconnect_gifts(worker.streamer["id"], automatic=True)
        except ValueError:
            pass


_LIVE_SUMS = (
    "monitor_seconds",
    "like_seconds",
    "like_delta",
    "chat_count",
    "entry_count",
    "follow_events",
    "share_events",
    "club_joins",
    "club_upgrades",
)


def _include_open_metrics(sessions, key, buckets):
    """Project uncommitted observations once on top of the same-room snapshot."""
    if not buckets:
        return
    session = sessions.setdefault(key, {})
    for bucket in buckets.values():
        for field in _LIVE_SUMS:
            value = bucket.get(field)
            if value is not None:
                session[field] = (session.get(field) or 0) + value
        # A sample of zero is valid. A lone sample covers no time.
        seconds = bucket.get("seconds")
        if seconds and bucket.get("weighted") is not None:
            session["online_seconds"] = (session.get("online_seconds") or 0) + seconds
            session["online_weighted"] = (session.get("online_weighted") or 0) + bucket[
                "weighted"
            ]


def _workbench(monitor, streamers, samples, now):
    anchors = list(
        dict.fromkeys(
            str(r["anchor_id"])
            for r in streamers
            if r.get("anchor_id") not in {None, "", "0"}
        )
    )
    rooms = list(
        dict.fromkeys(
            (str(r["anchor_id"]), str(r["room_id"]))
            for _, r in samples
            if r.get("room_id") and r.get("stream_status") == "live"
        )
    )
    # The database normally trails by one or two open minutes. Take one
    # snapshot on the existing sample tick, never on each UI publication.
    with monitor.public.flush_lock:
        metrics = (
            monitor.db.workbench_metrics(anchors, rooms, now) if anchors else ({}, {})
        )
        metrics = (
            metrics[0],
            {key: dict(value) for key, value in metrics[1].items()},
        )  # read_query may return a shared snapshot
        active = set(rooms)
        for anchor, room_id, buckets, *_ in monitor.public.pending_batches:
            key = str(anchor), str(room_id)
            if key in active:
                _include_open_metrics(metrics[1], key, buckets)
        for room, row in samples:
            key = str(row.get("anchor_id")), str(row.get("room_id"))
            if key not in active:
                continue
            with room.lock:
                if (
                    not room.stop_event.is_set()
                    and room.session_open_room == row["room_id"]
                ):
                    _include_open_metrics(metrics[1], key, room.traffic.minutes)
            active.remove(key)
    for session in metrics[1].values():
        weight = session.pop("online_weighted", None)
        seconds = session.get("online_seconds")
        if seconds and weight is not None:
            session["average_online"] = weight / seconds
    with monitor.lock:
        if metrics != monitor.workbench_data:
            monitor.workbench_data = metrics
            monitor.cache_at = 0


def sample_monitor(monitor, call):
    if monitor.stop_event.is_set():
        return
    if hasattr(monitor, "pk"):
        call("pk", monitor.pk.flush)
    if hasattr(monitor, "chat_board"):
        call("chat board", monitor.chat_board.flush)
    if hasattr(monitor, "entry_board"):
        call("entry board", monitor.entry_board.flush)
    if hasattr(monitor, "profile_board"):
        call("profile board", monitor.profile_board.flush)
    db = monitor.db
    now = time.time()
    public = getattr(monitor, "public", None)
    samples = []
    if public:
        with public.lock:
            ordinary = list(public.rows.values())
        with monitor.lock:
            metrics = monitor.metric_cache().snapshot()
        for room in ordinary:
            if room.stop_event.is_set():
                continue
            row = call("room sample", _sample_row, monitor, room, metrics, now)
            if row is not None:
                samples.append((room, row))
        call("traffic", public.save_traffic, samples, now)
        call("trends", db.snapshot_many, [row for _, row in samples])
        if isinstance(public, PublicMonitor):
            call("followers", public.followers.schedule, samples, now, public.pool)
    with monitor.lock:
        workers = list(monitor.workers.values())
    for worker in workers:
        if monitor.stop_event.is_set():
            return
        if worker.stop_event.is_set():
            continue
        if not public:
            call("worker trend", lambda: db.snapshot(worker.sampling_view()))
        call("gift health", _check_worker, monitor, worker, now)
    call("capture events", db.touch_capture_events)
    streamers = call("streamers", db.streamers)
    if streamers is not None:
        call(
            "heartbeat",
            db.capture_heartbeat,
            [r["id"] for r in streamers if r["enabled"] and r.get("gift_enabled")],
        )
        if isinstance(public, PublicMonitor):
            call("workbench", _workbench, monitor, streamers, samples, now)
    call("rank history", monitor.flush_rank_history)
