"""Local health view from existing state and in-process diagnostics."""

import time


VERIFICATION = {
    "guest_verification_required",
    "room_verification_required",
    "manual_verification",
}
RESTRICTIONS = {
    "http_rate_limited",
    "http_429",
    "http_401",
    "http_403",
    "guest_access_limited",
    "account_http_limited",
}


def state_for(row, now, connection, packet_at, online_at, errors):
    if row.get("duplicate_of"):
        return "duplicate"
    if not row["enabled"]:
        return "paused"
    if row.get("stream_status") == "offline":
        return "offline"
    if (
        connection
        and row.get("stream_status") == "live"
        and online_at
        and packet_at
        and 0 <= now - online_at <= 60
        and 0 <= now - packet_at <= 60
    ):
        return "normal"
    if errors & VERIFICATION:
        return "verification"
    if errors & RESTRICTIONS:
        return "limited"
    if (
        row.get("failure_stage") == "public_messages"
        or row.get("gift_status") == "reconnecting"
    ) and not connection:
        return "connection_error"
    return "waiting"


def metric_health(row, key, now):
    from .hourly_metrics import FRESH_SECONDS

    text = row.get(f"{key}_approx")
    exact_time = row.get(
        "popularity_value_at" if key == "popularity" else "supporters_at"
    )
    base = f"{key}_approx" if text else key
    observed = row.get(f"{base}_at") if text else exact_time
    kind = (
        ("lower" if "+" in str(text) else "approx")
        if text
        else ("exact" if observed else "unknown")
    )
    stale = bool(
        observed
        and (row.get(f"{key}_stale") or not 0 <= now - observed <= FRESH_SECONDS)
    )
    return dict(
        at=observed,
        exact_at=exact_time,
        kind=kind,
        stale=stale,
        source=row.get(f"{base}_source"),
        provider=row.get(f"{base}_provider"),
    )


def monitor_health(monitor, resources):
    now = time.time()
    view = monitor.view()
    scheduler = monitor.live_status.statistics()
    public = monitor.public.statistics()
    service = getattr(monitor, "http_data", None)
    providers = service.snapshot() if service else {}
    room_rows = []
    with monitor.lock:
        workers = dict(monitor.workers)
        rank = getattr(monitor, "rank_health", {})
        rank_http = {key: dict(value) for key, value in rank.get("http", {}).items()}
        rank_sources = {
            key: dict(value) for key, value in rank.get("sources", {}).items()
        }
        rank_mode = {
            key: rank.get(key)
            for key in (
                "provider",
                "provider_state",
                "started_at",
                "heartbeat_at",
                "published_at",
                "publish_error",
                "failed_at",
                "failed_cycles",
            )
        }
        thread = getattr(monitor, "thread", None)
        rank_mode["alive"] = thread.is_alive() if thread else None
    tasks = getattr(monitor, "operations", None)
    for row in view["streamers"]:
        identifier = row["id"]
        worker = workers.get(identifier)
        account = (
            worker
            and not worker.stop_event.is_set()
            and worker.ws
            and worker.state.get("status") == "live"
        )
        counters = worker.diagnostics.snapshot(compact=True) if worker else {}
        consumer = monitor.public.consumers.get(identifier)
        guest = (
            consumer
            and consumer.ws
            and not consumer.ws.closed
            and not consumer.stop_event.is_set()
        )
        connection = "account" if account else "guest" if guest else None
        check = row.get("status_check", {})
        errors = {
            check.get("error_code"),
            check.get("deferred_reason"),
            row.get("last_error_code"),
            row.get("gift_error_code"),
        }
        online_at = row.get("online_at")
        packet_at = (
            counters.get("last_packet_at")
            if account
            else consumer.row.packet_at
            if guest
            else None
        )
        metrics = {
            key: metric_health(row, key, now) for key in ("popularity", "supporters")
        }
        room_rows.append(
            {
                "id": identifier,
                "nickname": row["nickname"],
                "connection": connection,
                "state": state_for(row, now, connection, packet_at, online_at, errors),
                "stream_status": row.get("stream_status"),
                "status_checked_at": check.get("checked_at"),
                "status_source": check.get("confirmed_http_source")
                or check.get("confirmed_source"),
                "status_error": check.get("error_code"),
                "status_provider": check.get("http_source"),
                "online_source": row.get("normal_source"),
                "metrics": metrics,
                "gift_error": row.get("gift_error_code"),
                "gift_status": row.get("gift_status"),
                "gift_status_text": row.get("gift_status_text"),
                "gift_errors": {
                    "parse": counters.get("parse_errors", 0),
                    "storage": counters.get("storage_errors", 0),
                },
                "at": {
                    "packet": packet_at,
                    "popularity": metrics["popularity"]["at"],
                    "supporters": metrics["supporters"]["at"],
                    "online": online_at,
                    "pk": monitor.pk.last_observation(
                        row["anchor_id"], row.get("room_id")
                    ),
                    "gift": counters.get("last_stored_gift_at"),
                    "gift_message": counters.get("last_gift_message_at"),
                },
                "retry_at": check.get("rate_limited_until")
                or (check.get("next_check_at") if any(errors) else None),
            }
        )
    usage = resources.view()
    tree = usage.get("owned_process_tree", {})
    storage = usage.get("storage", {})
    guest_status, auth = view.get("guest_access") or {}, view["auth"]
    return {
        "at": now,
        "rooms": room_rows,
        "tasks": tasks.snapshot() if tasks else {},
        "monitoring": view["collection"],
        "guest_connections": public["guest_connections"],
        "guest": {
            key: guest_status.get(key)
            for key in ("state", "message", "verified_at", "retry_after")
        },
        "account": {key: auth.get(key) for key in ("state", "message", "last_checked")},
        "http": {
            "status": scheduler["status_http_requests"],
            "status_failures": scheduler["checks_failed"],
            "status_finished": scheduler["checks_finished"],
            "limits": scheduler["public_access"],
            "ranks": rank_http,
            "rank_sources": rank_sources,
            "rank_mode": rank_mode,
            "providers": providers,
        },
        "resources": {
            "at": usage.get("at"),
            "database_bytes": usage.get("database_bytes"),
            "database_files": usage.get("database_files", {}),
            "database_readable": storage.get("reusable_database_bytes") is not None,
            "storage": storage,
            "python_cpu_percent": usage.get("cpu_percent"),
            "python_memory": usage.get("memory"),
            "working_bytes": tree.get("working_bytes"),
            "cpu_percent": tree.get("cpu_percent"),
            "thread_count": tree.get("thread_count"),
            "process_count": tree.get("process_count"),
            "counts": tree.get("counts", {}),
        },
    }
