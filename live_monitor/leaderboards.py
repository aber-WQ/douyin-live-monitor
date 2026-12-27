"""Shared rank pipeline. No new scheduler, connection, or retry budget."""

import logging
import subprocess
import time
import requests
from .rank_poll import (
    FAST_RANK_INTERVAL,
    ROOM_CONTEXT_TTL,
    SUPPLEMENT_BATCH,
    SUPPLEMENT_PER_ROOM,
    RankSchedule,
    observation_key,
    normalize_rank,
)
from .sources import (
    RankPeriodMismatch,
    approximate_popularity,
    approximate_supporters,
    exact_display_value,
    exact_supporters,
)
from .hourly_metrics import fields as hourly_fields
from .public_monitor import PublicRoom

log = logging.getLogger(__name__)


def first_user_avatar(user):
    avatar = user.get("avatar_thumb")
    urls = avatar.get("url_list") if isinstance(avatar, dict) else None
    return (
        urls[0] if isinstance(urls, list) and urls and isinstance(urls[0], str) else ""
    )


def run(monitor, account_factory):
    """One scheduled worker and one explicitly selected client for all boards."""
    rank_health = {
        "http": {},
        "sources": {},
        "started_at": time.time(),
        "provider": "guest",
    }
    monitor.rank_health = rank_health
    state = {mode: RankSchedule() for mode in ("guest", "account")}
    stats = {mode: {"http": {}, "sources": {}} for mode in state}
    rate_limits = {}
    wake = getattr(monitor, "rank_wake", None)
    http = getattr(monitor, "http_data", None)
    client = None
    key = None
    rank_room = None
    room_until = 0.0
    detail_due = {}
    history = getattr(monitor, "rank_history", None)
    context_grace_until = 0.0
    full = {}
    popularity = {}
    top100 = {}
    recoverable = (
        requests.RequestException,
        ValueError,
        OSError,
        RuntimeError,
        subprocess.SubprocessError,
    )

    def wait(seconds):
        (wake if wake is not None else monitor.stop_event).wait(max(0.02, seconds))

    def is_current():
        if http:
            return http.current(selection)
        if (
            mode != getattr(monitor, "rank_source", "guest")
            or monitor.stop_event.is_set()
        ):
            return False
        if mode == "guest":
            return True
        current = monitor.auth.status()
        return current["state"] == "valid" and current["generation"] == generation

    def request_observed(endpoint, status):
        if http:
            http.observe(mode, "rank", endpoint, status)
        with monitor.lock:
            counters = stats[mode]["http"].setdefault(
                endpoint, {"requests": 0, "errors": 0}
            )
            counters["requests"] += 1
            if status is None or status >= 400:
                counters["errors"] += 1

    def publish_status(lane, **values):
        with monitor.lock:
            monitor.cache_at = 0
            stats[mode]["sources"].setdefault(lane, {}).update(**values)

    def allowed(lane, operation, signature=None):
        route = "hour" if lane == "supplement" else lane
        now = time.monotonic()
        if not is_current() or now < max(schedule.due[lane], rate_limits.get(route, 0)):
            return None
        try:
            result = operation()
            if not is_current():
                return None
            signature_value = signature(result) if signature else None
        except (*recoverable, TypeError, AttributeError, KeyError, IndexError) as error:
            if history and lane in ("full", "hour") and is_current():
                history.discontinuity(lane)
            reason, delay = schedule.failure(lane, time.monotonic(), error)
            if reason == "http_429":
                rate_limits[route] = schedule.due[lane]
            restriction = getattr(error, "restriction", None)
            if lane == "supplement" and (
                restriction
                or reason
                in {
                    "http_401",
                    "http_403",
                    "http_429",
                    "guest_verification_required",
                    "room_verification_required",
                }
            ):
                schedule.due["hour"] = max(schedule.due["hour"], schedule.due[lane])
                schedule.errors["hour"] = reason
                publish_status("hour", error=reason, retry_at=time.time() + delay)
            previous = dict(stats[mode]["sources"].get(lane, {}))
            publish_status(
                lane,
                error=reason,
                restriction=restriction,
                retry_at=time.time() + delay,
                last_failed_at=time.time(),
                failures=previous.get("failures", 0) + 1,
            )
            if previous.get("error") != reason:
                log.warning("Rank %s/%s paused: %s", mode, lane, reason)
            return None
        interval = schedule.success(lane, time.monotonic(), signature_value)
        publish_status(
            lane,
            error=None,
            restriction=None,
            retry_at=None,
            last_success_at=time.time(),
            interval_seconds=interval,
            unchanged_responses=schedule.unchanged.get(lane, 0),
            invalid_rows=result.get("_invalid_rows", 0)
            if isinstance(result, dict)
            else 0,
        )
        return result

    def current_rank(context, kind, hour):
        result = normalize_rank(client.rank(context, kind), kind)
        result.setdefault("_fetched_at", time.time())
        observed_hour = int(result["_fetched_at"] // 3600) * 3600
        if (
            observed_hour != hour
            or result.get("_observation", {}).get("stat_hour", hour) != hour
        ):
            raise RankPeriodMismatch("榜单正在换小时")
        result["_hour_start"] = hour
        result["_context_room"] = str(context["room_id"])
        result["_context_anchor"] = str(context["anchor_id"])
        return result

    try:
        while not monitor.stop_event.is_set():
            rank_health["heartbeat_at"] = time.time()
            try:
                selection = http.selection() if http else None
                mode = (
                    selection.source
                    if selection
                    else getattr(monitor, "rank_source", "guest")
                )
                account = monitor.auth.status() if mode == "account" else {}
                generation = (
                    selection.generation if selection else account.get("generation")
                )
                schedule = state[mode]
                if wake and wake.is_set():
                    wake.clear()
                    if mode == "guest":
                        schedule.verification_finished(time.monotonic())
                ready = is_current()
                with monitor.lock:
                    rank_health.update(
                        provider=mode,
                        provider_state="active" if ready else "account_unavailable",
                        **stats[mode],
                    )
                    monitor.boards["rank_source"] = mode
                    if not ready:
                        monitor.boards["error"] = "账号榜单等待有效登录"
                if not ready:
                    if client:
                        if history:
                            history.discontinuity()
                        client.close()
                        client = None
                        key = None
                    wait(5)
                    continue
                client_key = (mode, generation, selection.epoch if selection else 0)
                if key != client_key:
                    if client:
                        if history:
                            history.discontinuity()
                        client.close()
                    if mode == "guest":
                        client = monitor.guest_client()
                    else:
                        cookie, agent = monitor.auth.credentials()
                        if not is_current() or not cookie:
                            client = None
                            key = None
                            wait(1)
                            continue
                        client = account_factory(cookie, agent)
                        if http:
                            http.bind_account(client, "rank", selection=selection)
                    client.cancelled = lambda: not is_current()
                    client.request_observer = request_observed
                    key = client_key
                    rank_room = None
                    room_until = 0.0
                    detail_due = {}
                    context_grace_until = time.monotonic() + 3
                    if "context" not in schedule.errors:
                        schedule.due["context"] = 0.0
                    full = {}
                    popularity = {}
                    top100 = {}
                hour = int(time.time() // 3600) * 3600

                def full_for_hour():
                    result = client.full_values()
                    if result["hour_start"] != hour or time.time() >= hour + 3600:
                        raise RankPeriodMismatch("完整人气值正在换小时")
                    return result

                current_full = allowed(
                    "full",
                    full_for_hour,
                    lambda result: observation_key("full", result),
                )
                if current_full is not None:
                    full = current_full
                metrics = (
                    full
                    if full.get("hour_start") == hour
                    else {"hour_start": hour, "hour_end": hour + 3600, "values": {}}
                )
                with getattr(monitor.public, "lock", monitor.lock):
                    workers = list(monitor.public.rows.values())
                context = None
                for worker in workers:
                    with worker.lock:
                        candidate = dict(worker.state)
                    if (
                        candidate.get("room_id")
                        and candidate.get("status", "live") == "live"
                    ):
                        context = candidate
                        break

                context_ready_at = context_grace_until if workers else 0.0
                if context is None:
                    if rank_room is not None and time.monotonic() < room_until:
                        context = rank_room
                    elif time.monotonic() >= context_ready_at:
                        # Refresh metadata once and diagnose that route separately.
                        # A later, independently confirmed watched room may supply
                        # the context without retrying a restricted metadata route.
                        url = "https://live.douyin.com/187786036155"
                        if http and mode == "account":
                            context = allowed(
                                "context",
                                lambda: (
                                    http.account_room(
                                        selection, "context", url, rank_client=client
                                    ).room
                                ),
                            )
                        else:
                            context = allowed(
                                "context", lambda: client.public_room(url)
                            )
                        if context is not None:
                            rank_room = context
                            room_until = time.monotonic() + ROOM_CONTEXT_TTL
                have_context = context is not None
                current_hour = (
                    allowed(
                        "hour",
                        lambda: current_rank(context, "popularity", hour),
                        lambda result: observation_key(
                            "hour", result, result["_context_room"]
                        ),
                    )
                    if have_context
                    else None
                )
                if current_hour is not None:
                    popularity = current_hour
                if monitor.stop_event.is_set():
                    break
                current_top = (
                    allowed("top", lambda: current_rank(context, "top100", hour))
                    if have_context
                    else None
                )
                if current_top is not None:
                    top100 = current_top
                board = popularity if popularity.get("_hour_start") == hour else {}
                secondary = top100 if top100.get("_hour_start") == hour else {}
                if not is_current():
                    continue
                if (
                    board and (current_full is not None or current_hour is not None)
                ) or current_top is not None:
                    published = monitor.update_boards(board, secondary, metrics)
                    if published:
                        with monitor.lock:
                            rank_health.update(
                                published_at=time.time(), publish_error=None
                            )
                            for lane, payload in [
                                ("hour", current_hour),
                                ("top", current_top),
                                ("full", current_full),
                            ]:
                                if payload is not None:
                                    publish_status(lane, last_published_at=time.time())
                with monitor.lock:
                    monitor.full = metrics
                    monitor.boards["rank_source"] = mode
                    errors = set(schedule.errors) - (
                        {"context"} if have_context else set()
                    )
                    monitor.boards["error"] = (
                        "部分榜单暂时无法更新，正在按计划重试" if errors else None
                    )
                anchors = {
                    str(
                        row.get("user", {}).get("id_str")
                        or row.get("user", {}).get("id")
                        or ""
                    ): row
                    for row in board.get("ranks", [])
                }
                context_room = (
                    {
                        "room_id": board["_context_room"],
                        "anchor_id": board["_context_anchor"],
                    }
                    if board
                    else {}
                )
                if current_full is not None or current_hour is not None:
                    for worker in workers:
                        if not is_current():
                            break
                        monitor.update_popularity(
                            worker,
                            client,
                            metrics,
                            board,
                            context_room,
                            False,
                            anchors.get(str(worker.streamer["anchor_id"])),
                        )
                now = time.monotonic()
                detail_due = {
                    w.streamer["id"]: detail_due.get(w.streamer["id"], 0.0)
                    for w in workers
                }
                needed = []
                if board and "hour" not in schedule.errors:
                    for worker in workers:
                        identifier = worker.streamer["id"]
                        with worker.lock:
                            room = dict(worker.state)
                        if (
                            room.get("room_id")
                            and room.get("status", "live") == "live"
                            and now >= detail_due[identifier]
                            and str(worker.streamer["anchor_id"]) not in anchors
                            and room["room_id"] != context_room.get("room_id")
                        ):
                            needed.append(worker)

                def supplements():
                    for worker in sorted(
                        needed, key=lambda w: detail_due[w.streamer["id"]]
                    )[:SUPPLEMENT_BATCH]:
                        if not is_current():
                            break
                        detail_due[worker.streamer["id"]] = (
                            time.monotonic() + SUPPLEMENT_PER_ROOM
                        )
                        monitor.update_popularity(
                            worker, client, metrics, board, context_room, True, None
                        )
                    return True

                if needed:
                    allowed("supplement", supplements)
                lanes = [
                    "full",
                    *(["hour", "top"] if have_context else ["context"]),
                    *(["supplement"] if needed else []),
                ]
                next_request = min(
                    max(
                        schedule.due[lane],
                        rate_limits.get("hour" if lane == "supplement" else lane, 0),
                        context_ready_at if lane == "context" else 0.0,
                    )
                    for lane in lanes
                )
                wait(next_request - time.monotonic())
            except Exception as error:
                # Keep lane deadlines, session and existing client on local failures.
                with monitor.lock:
                    rank_health.update(
                        publish_error=type(error).__name__,
                        failed_at=time.time(),
                        failed_cycles=rank_health.get("failed_cycles", 0) + 1,
                    )
                    monitor.boards["error"] = "榜单本轮处理失败，已保留上一轮有效数据"
                    monitor.cache_at = 0
                log.exception("Shared rank cycle failed")
                if history:
                    try:
                        history.discontinuity()
                    except Exception:
                        log.exception("Could not mark history discontinuity")
                monitor.stop_event.wait(10)
    finally:
        if client:
            client.close()


def merge_metrics(monitor, anchor_id, room_id, full, data, anchor, source):
    cache = monitor.metric_cache()
    hour = full["hour_start"]
    observed = data.get("_fetched_at", time.time())
    observation = data.get(
        "_observation", {"requested_at": observed, "received_at": observed}
    )
    full_at = full.get("fetched_at") or observed
    full_observation = full.get(
        "_observation", {"requested_at": full_at, "received_at": full_at}
    )
    cache.observe(
        anchor_id,
        room_id,
        hour,
        "popularity",
        full["values"].get(str(room_id)),
        "full",
        full_observation,
    )
    # The same verified rank reply also has anchor_info for its context room.
    # Each metric can use that room's value if the global row omitted it.
    context = {}
    if (
        source == "global"
        and data.get("_context_room") == str(room_id)
        and data.get("_context_anchor") == str(anchor_id)
    ):
        context = data.get("anchor_info") or {}
    for metric, field, exact, approximate in (
        ("popularity", "score_desc", exact_display_value, approximate_popularity),
        ("supporters", "contributor_text", exact_supporters, approximate_supporters),
    ):
        text = anchor.get(field)
        context_text = context.get(field)
        value, origin, key = exact(text), source, metric
        if value is None and context_text is not None:
            context_value = exact(context_text)
            if context_value is not None:
                value, origin = context_value, "room"
        if value is None:
            value, key = approximate(text), f"{metric}_approx"
            if value is None and context_text is not None:
                value, origin = approximate(context_text), "room"
        cache.observe(anchor_id, room_id, hour, key, value, origin, observation)
    return hourly_fields(cache.values, anchor_id, room_id, hour, max(observed, full_at))


def publish(monitor, popularity, top100, full):
    if popularity and "_invalid_rows" not in popularity:
        popularity = normalize_rank(popularity, "popularity", wire=False)
    if top100 and "_invalid_rows" not in top100:
        top100 = normalize_rank(top100, "top100", wire=False)
    with monitor.lock:
        previous = monitor.boards
        observation = popularity.get("_observation", {})
        if observation.get("stat_hour", full["hour_start"]) != full["hour_start"]:
            raise RankPeriodMismatch("榜单统计小时不一致")
        if (
            previous.get("hour_start") is not None
            and full["hour_start"] < previous["hour_start"]
        ):
            return
        before = previous.get("_observation", {})
        if previous.get("hour_start") == full["hour_start"]:
            for field in ["requested_at", "response_at"]:
                if (
                    observation.get(field) is not None
                    and before.get(field) is not None
                    and observation[field] < before[field]
                ):
                    return
        same_hour = previous.get("hour_start") == full["hour_start"]
        old_pop = (
            {r["anchor_id"]: r for r in previous["popularity"]} if same_hour else {}
        )
        old_top = {r["anchor_id"]: r for r in previous["top100"]} if same_hour else {}
        hour = full["hour_start"]
        boards = {
            "popularity": [],
            "top100": [],
            "updated_at": popularity.get("_fetched_at", previous.get("updated_at")),
            "top100_updated_at": top100.get(
                "_fetched_at", previous.get("top100_updated_at")
            ),
            "popularity_hour_start": hour
            if popularity
            else previous.get("popularity_hour_start"),
            "top100_hour_start": hour if top100 else previous.get("top100_hour_start"),
            "minimum_query_interval_seconds": FAST_RANK_INTERVAL,
            "hour_start": hour,
            "hour_end": full["hour_end"],
            "error": None,
        }
        boards["_observation"] = observation
        for kind, payload in [("popularity", popularity), ("top100", top100)]:
            if not payload:
                boards[kind] = previous.get(kind, [])
                continue
            rows = payload.get("ranks", [])
            for row in rows:
                user = row.get("user", {})
                ids = user.get("own_room", {}).get("room_ids_str", [])
                room_id = ids[0] if ids else None
                anchor_id = str(user.get("id_str") or user.get("id") or "")
                rank = row.get("rank") if kind == "popularity" else row.get("index")
                old = (old_pop if kind == "popularity" else old_top).get(anchor_id, {})
                observed = (popularity if kind == "popularity" else top100).get(
                    "_fetched_at", time.time()
                )
                value = full["values"].get(room_id)
                value_at = full.get("fetched_at") if value is not None else observed
                if value is None and kind == "popularity":
                    value = exact_display_value(row.get("gap_description"))
                supporter_text = row.get("contributor_text", "")
                entry = {
                    "anchor_id": anchor_id,
                    "nickname": user.get("nickname", "未知主播"),
                    "avatar": first_user_avatar(user),
                    "rank": rank,
                    "rank_delta": old["rank"] - rank
                    if old.get("rank") and rank
                    else None,
                    "room_id": room_id,
                    "url": f"https://webcast.amemv.com/douyin/webcast/reflow/{room_id}"
                    if room_id
                    else None,
                    "value": value,
                    "value_at": value_at or observed,
                    "supporters_at": observed,
                    "value_display": row.get("gap_description", ""),
                    "supporters": exact_supporters(supporter_text),
                    "supporters_display": supporter_text,
                    "value_delta": value - old["value"]
                    if value is not None and old.get("value") is not None
                    else None,
                }
                current_supporters = entry["supporters"]
                old_supporters = old.get("supporters")
                entry["supporters_delta"] = (
                    current_supporters - old_supporters
                    if current_supporters is not None and old_supporters is not None
                    else None
                )
                if kind == "popularity":
                    metrics = merge_metrics(
                        monitor,
                        anchor_id,
                        room_id,
                        full,
                        popularity,
                        {
                            "score_desc": row.get("gap_description"),
                            "contributor_text": supporter_text,
                        },
                        "global",
                    )
                    entry.update(
                        value=metrics.get("popularity"),
                        value_at=metrics.get("popularity_value_at"),
                        value_approx=metrics.get("popularity_approx"),
                        value_approx_at=metrics.get("popularity_approx_at"),
                        value_approx_source=metrics.get("popularity_approx_source"),
                        value_approx_provider=metrics.get("popularity_approx_provider"),
                        value_last=metrics.get("popularity_last_value"),
                        value_provider=metrics.get("popularity_provider"),
                        value_source=metrics.get("popularity_source"),
                        value_delta=metrics.get("popularity_delta"),
                        supporters=metrics.get("supporters"),
                        supporters_at=metrics.get("supporters_at"),
                        supporters_approx=metrics.get("supporters_approx"),
                        supporters_approx_at=metrics.get("supporters_approx_at"),
                        supporters_approx_source=metrics.get(
                            "supporters_approx_source"
                        ),
                        supporters_approx_provider=metrics.get(
                            "supporters_approx_provider"
                        ),
                        supporters_last=metrics.get("supporters_last_value"),
                        supporters_provider=metrics.get("supporters_provider"),
                        supporters_source=metrics.get("supporters_source"),
                        supporters_delta=metrics.get("supporters_delta"),
                    )
                boards[kind].append(entry)
        ranked = {
            r["rank"]: r for r in boards["popularity"] if isinstance(r.get("rank"), int)
        }
        for entry in boards["popularity"] if popularity else ():
            rank = entry.get("rank")
            if not isinstance(rank, int) or not 1 <= rank <= 10:
                continue
            for direction, neighbor_rank in [
                ("previous", rank - 1),
                ("next", rank + 1),
            ]:
                neighbor = ranked.get(neighbor_rank)
                if neighbor:
                    entry[direction + "_gap"] = {
                        "rank": neighbor_rank,
                        "nickname": neighbor["nickname"],
                        "value": entry["value"] - neighbor["value"]
                        if entry["value"] is not None and neighbor["value"] is not None
                        else None,
                        "supporters": entry["supporters"] - neighbor["supporters"]
                        if entry["supporters"] is not None
                        and neighbor["supporters"] is not None
                        else None,
                    }
        boards["invalid_rows"] = {
            k: v.get("_invalid_rows", 0)
            for k, v in [("popularity", popularity), ("top100", top100)]
        }
        history = getattr(monitor, "rank_history", None)
        if history and popularity and boards["updated_at"] is not None:
            history.observe(
                hour,
                max(boards["updated_at"], full.get("fetched_at") or 0),
                boards["popularity"],
            )

        monitor.boards = boards
        monitor.cache_at = 0
    return True


def update_popularity(
    monitor,
    worker,
    client,
    full,
    source_data,
    source_room,
    allow_request=True,
    global_anchor=None,
):
    with worker.lock:
        room = dict(worker.state)
    if not room.get("room_id"):
        return
    # The global row must belong to THIS room, not merely the same anchor.
    ids = (((global_anchor or {}).get("user") or {}).get("own_room") or {}).get(
        "room_ids_str"
    ) or []
    if global_anchor is not None and str(room["room_id"]) not in [str(x) for x in ids]:
        global_anchor = None
    if global_anchor is not None:
        data = source_data
        source = "global"
        anchor = {
            "rank": global_anchor.get("rank"),
            "score_desc": global_anchor.get("gap_description"),
            "contributor_text": global_anchor.get("contributor_text"),
        }
    elif room["room_id"] == source_room.get("room_id") and str(
        room.get("anchor_id")
    ) == str(source_room.get("anchor_id")):
        data = source_data
        source = "room"
    elif allow_request:
        data = client.rank(room, "popularity")
        source = "room"
    else:
        data = {}
        source = "room"
    if monitor.stop_event.is_set() or worker.stop_event.is_set():
        return
    if (
        data.get("_observation", {}).get("stat_hour", full["hour_start"])
        != full["hour_start"]
    ):
        raise RankPeriodMismatch("直播间补充榜单的统计小时不一致")
    if source != "global":
        anchor = data.get("anchor_info") or {}
    with monitor.lock:
        metrics = merge_metrics(
            monitor,
            str(room.get("anchor_id")),
            str(room["room_id"]),
            full,
            data,
            anchor,
            source,
        )
        monitor.cache_at = 0
    if not metrics:
        return
    with worker.lock:
        if worker.state.get("room_id") != room["room_id"] or worker.stop_event.is_set():
            return
        worker.update(
            **metrics,
            popularity_display=anchor.get("score_desc", ""),
            supporters_display=anchor.get("contributor_text", ""),
            rank=anchor.get("rank"),
            rank_at=data.get("_fetched_at") if anchor.get("rank") else None,
        )
        if isinstance(worker, PublicRoom) and worker.state.get("status") == "live":
            worker.observe_fast_rank(
                {**metrics, "room_id": room["room_id"]}, time.time()
            )
