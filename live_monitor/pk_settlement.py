"""Per-player terminal evidence. Live readings never certify a final score."""

from .pk_protocol import MILLION_DISPLAY_LABELS
from .pk_results import settle


def merge_terminal_field(state, field, value, version, at, fallback_at=None):
    # Return True only for an accepted nonempty revision of this exact field.
    if value is None:
        return False
    revision = field + "_version"
    stamp = field + "_at"
    conflict = field + "_conflict"
    previous = state.get(field)
    old_version = state.get(revision)
    old_time = state.get(stamp) or fallback_at or 0
    if previous is not None or state.get(conflict):
        if old_version and (not version or version < old_version):
            return False
        if not old_version and at < old_time:
            return False
        newer = bool(version and (not old_version or version > old_version))
        if state.get(conflict) and not newer:
            return False
        if previous != value and not newer:
            # Unversioned scores may have a later platform correction.
            if old_version or at <= old_time or field not in ("value", "team_value"):
                state[conflict] = True
                state[field] = None
                return False
        if previous == value and not newer:
            return False
    state[field] = value
    state[stamp] = at
    if version:
        state[revision] = version
    state.pop(conflict, None)
    return True


def terminal_score(previous, score, fields, at, finished_at):
    reading = dict(previous)
    version = score.get("version")
    for field in ("value", "team_value", "rank", "team_rank"):
        if field not in fields:
            continue
        old = reading.get(field)
        if field in ("value", "team_value"):
            reading.setdefault(field, None)
        if (
            old is not None
            and field + "_version" not in reading
            and field + "_at" not in reading
            and previous.get("version")
        ):
            reading[field + "_version"] = previous["version"]
        accepted = merge_terminal_field(
            reading, field, score.get(field), version, at, finished_at
        )
        if field in ("value", "team_value"):
            text = "display" if field == "value" else "team_display"
            if accepted or (
                old is None
                and not reading.get(field + "_conflict")
                and (version or 0) >= (previous.get("version") or 0)
                and score.get(text)
            ):
                reading[text] = score.get(text)
            if reading.get(field + "_conflict"):
                reading[text] = None
    if version and version > (reading.get("version") or 0):
        reading["version"] = version
    reading["exact"] = reading.get("value") is not None
    reading["final_missing"] = not reading["exact"]
    return reading


def last_live_reading(score):
    """Copy only a real, earlier personal reading, never a team score or gap."""
    if score.get("value") is not None and score.get("exact"):
        value, at = score["value"], score.get("observed_at")
    else:
        value, at = score.get("last_observed_value"), score.get("last_observed_at")
    result = {"last_observed_value": value}
    if value is not None and at is not None:
        result["last_observed_at"] = at
    return result


def merge_players(record, event, streamer, *, same_connection=False):
    players = {p["anchor_id"]: dict(p) for p in record["players"]}
    terminal = event["kind"] == "finish"
    if terminal and not record.get("finish_observed"):
        # A live score is not a final score. Clear it once, then merge successive
        # final batches without clearing already received terminal evidence.
        for p in players.values():
            p["score"] = {
                "value": None,
                "exact": False,
                **last_live_reading(p.get("score") or {}),
                "final_missing": True,
            }
    elif not terminal and not same_connection:
        for p in players.values():
            if "value_version" in (p.get("score") or {}):
                p["score"] = dict(p["score"])
                p["score"].pop("value_version")
    versions = {s["anchor_id"]: s.get("version") for s in event["scores"]}
    for incoming in event["players"]:
        old = players.setdefault(
            incoming["anchor_id"], {"anchor_id": incoming["anchor_id"]}
        )
        team = incoming.get("team_id")
        if team and old.get("team_id") and team != old["team_id"]:
            old["team_conflict"] = True
        if terminal and incoming.get("pk_result") not in (None, 0):
            merge_terminal_field(
                old,
                "pk_result",
                incoming["pk_result"],
                versions.get(incoming["anchor_id"]),
                event["at"],
            )
        for key in ["nickname", "avatar", "team_id"]:
            if incoming.get(key) and not (key == "team_id" and old.get("team_id")):
                old[key] = incoming[key]
    for score in event["scores"]:
        uid = score["anchor_id"]
        player = players.setdefault(
            uid, {"anchor_id": uid, "nickname": "", "avatar": "", "team_id": None}
        )
        previous = player.get("score") or {}
        if (
            previous.get("version") is not None
            and score.get("version") is not None
            and score["version"] < previous["version"]
        ):
            continue
        fields = score.get("present_fields")
        if fields is None:
            fields = [
                k
                for k, v in score.items()
                if v is not None and k not in {"anchor_id", "present_fields"}
            ]
        if terminal:
            player["score"] = terminal_score(
                previous, score, fields, event["at"], record.get("finished_at")
            )
            continue
        merged = dict(previous)
        keep_live_personal = (
            score.get("incomplete_open_score")
            and previous.get("value") is not None
            and previous.get("value_version") == score.get("version")
            and (
                score.get("display") not in MILLION_DISPLAY_LABELS
                or int(previous["value"]) > 1_000_000
            )
        )
        for key in fields:
            if keep_live_personal and key in {"value", "exact"}:
                continue
            if score.get(key) is not None or key in {
                "value",
                "display",
                "exact",
                "team_value",
                "team_display",
            }:
                merged[key] = score.get(key)
        if "value" in fields and not keep_live_personal:
            if merged.get("exact") and merged.get("value") is not None:
                merged.pop("last_observed_value", None)
                merged.pop("last_observed_at", None)
                if previous.get("value") != merged["value"] or not previous.get(
                    "observed_at"
                ):
                    merged["observed_at"] = event["at"]
            elif previous.get("value") is not None:
                # A later cap or display-only message invalidates the current
                # score, but it must not destroy the preceding observation.
                merged.update(last_live_reading(previous))
                merged.pop("observed_at", None)
            # A rank or team-only update can advance the packet version. Keep
            # the exact personal value tied to the version that supplied it.
            if merged.get("exact") and score.get("version") is not None:
                merged["value_version"] = score["version"]
            else:
                merged.pop("value_version", None)
        if any(key in fields for key in ("team_value", "team_display")):
            merged["team_observed_at"] = event["at"]
        player["score"] = merged
    own = players.setdefault(
        record["anchor_id"],
        {
            "anchor_id": record["anchor_id"],
            "nickname": "",
            "avatar": "",
            "team_id": None,
        },
    )
    if not own.get("nickname"):
        own["nickname"] = streamer["nickname"]
    if not own.get("avatar"):
        own["avatar"] = streamer.get("avatar", "")
    record["players"] = list(players.values())
    record["own_score"] = (own.get("score") or {}).get("value")


def confirm_split_finish_scores(record, event, pending_rounds):
    """Confirm a wire integer against a separate final batch of the same revision."""
    battle = record["battle_id"]
    incoming = event.get("finish_gap_candidates", ())
    pending = pending_rounds.get(battle)
    if not incoming and not pending:
        return
    players = record["players"]
    if (
        len(players) != 2
        or record.get("team_mode") == 1
        or any(p.get("team_id") for p in players)
        or event["at"] < (record.get("started_at") or 0)
    ):
        return
    scores = {p["anchor_id"]: p.get("score", {}) for p in players}
    if pending is None:
        if len(pending_rounds) >= 8:
            pending_rounds.pop(next(iter(pending_rounds)))
        pending = pending_rounds[battle] = {}
    for anchor, version, raw, gap in incoming:
        reading = scores.get(anchor)
        if (
            reading is None
            or reading.get("value_conflict")
            or reading.get("value") is not None
            or reading.get("version") != version
        ):
            continue
        previous = pending.get(anchor)
        candidate = (version, raw, gap)
        pending[anchor] = (
            (version, None, None)
            if previous and previous[0] == version and previous != candidate
            else candidate
        )
    for anchor, (version, raw, gap) in tuple(pending.items()):
        reading = scores.get(anchor, {})
        if (
            reading.get("value_conflict")
            or reading.get("value") is not None
            or reading.get("version") != version
        ):
            del pending[anchor]
            continue
        peer = next(value for uid, value in scores.items() if uid != anchor)
        # A delayed peer batch can corroborate this candidate at its exact
        # revision without rolling back the peer's own newer stored score.
        other = next(uid for uid in scores if uid != anchor)
        corroborating = [
            s
            for s in event.get("scores", [])
            if s["anchor_id"] == other
            and s.get("version") == version
            and s.get("exact")
            and s.get("value") is not None
        ]
        if peer.get("exact") and peer.get("value_version") == version:
            corroborating.append(peer)
        if raw is not None and not peer.get("value_conflict") and corroborating:
            if all(raw - int(s["value"]) == gap for s in corroborating):
                reading.update(
                    value=str(raw),
                    exact=True,
                    value_version=version,
                    value_at=event["at"],
                    final_missing=False,
                )
                del pending[anchor]
    if not pending:
        pending_rounds.pop(battle, None)
    own = scores.get(record["anchor_id"], {})
    record["own_score"] = own.get("value")


def finish_record(record, event, pending_rounds):
    confirm_split_finish_scores(record, event, pending_rounds)
    record.update(
        state="finished",
        finish_observed=bool(
            record.get("finish_observed") or event.get("finished_explicit")
        ),
        finished_at=record.get("finished_at") or event["at"],
    )
    settle(record)
    ranks = event.get("contribution_ranks")
    if not ranks or event["at"] < (record.get("started_at") or 0):
        return
    saved = record.get("contribution_ranks", {})
    for player in record["players"]:
        anchor = player["anchor_id"]
        entries = ranks.get(anchor)
        if not entries:
            continue
        previous = saved.get(anchor)
        if previous:
            old = previous["entries"]
            at = event["at"]
            # Settlement can repeat the first few ranks in a smaller packet.
            # Keep a longer verified list if all of the repeated ranks agree.
            if at < previous["at"] or old[: len(entries)] == entries:
                continue
            if at == previous["at"] and entries[: len(old)] != old:
                continue
        saved[anchor] = {"at": event["at"], "entries": entries}
    if saved:
        record["contribution_ranks"] = saved
