"""Associate validated messages with cumulative groups without moving gift rows."""

from .gift_accounting import UnreliableGift


def resolve_event(connection, room_id, gift_id, sender, recipient, group, message_ids):
    fallback = f"{room_id}:message:{message_ids[0]}"
    grouped = (
        f"{room_id}:{gift_id}:{sender}:{recipient or 0}:{group}"
        if group and sender
        else None
    )
    aliases = [f"m:{room_id}:{mid}" for mid in dict.fromkeys(message_ids)]
    if grouped:
        aliases.append("g:" + grouped)
    keys = set()
    for alias in aliases:
        row = connection.execute(
            "SELECT event_key FROM gift_event_links WHERE alias=?", (alias,)
        ).fetchone()
        if row:
            keys.add(row[0])
    for key in [fallback, grouped]:
        if (
            key
            and connection.execute(
                "SELECT 1 FROM gifts WHERE event_key=?", (key,)
            ).fetchone()
        ):
            keys.add(key)
    # Only an unresolved recipient can be completed from the same validated
    # sender/group; a known different recipient must remain an independent group.
    if grouped and recipient:
        partial = f"{room_id}:{gift_id}:{sender}:0:{group}"
        row = connection.execute(
            """SELECT event_key FROM gifts WHERE event_key IN
            (?, (SELECT event_key FROM gift_event_links WHERE alias=?))
            AND recipient_id IS NULL LIMIT 1""",
            (partial, "g:" + partial),
        ).fetchone()
        if row:
            keys.add(row[0])
    if len(keys) > 1:
        # Previously stored conflicts lack enough evidence for automatic repair.
        raise UnreliableGift("gift_identity_conflict")
    key = next(iter(keys), grouped or fallback)
    previous = connection.execute(
        "SELECT * FROM gifts WHERE event_key=?", (key,)
    ).fetchone()
    if previous:
        checks = [
            ("gift_id", gift_id),
            ("sender_key", sender),
            ("recipient_id", recipient),
            ("raw_group_id", str(group or "")),
        ]
        if previous["room_id"] != str(room_id) or any(
            previous[field]
            and str(previous[field]) != "0"
            and value
            and str(previous[field]) != str(value)
            for field, value in checks
        ):
            raise UnreliableGift("gift_identity_conflict")
    return key, previous, aliases


def link_event(connection, aliases, key):
    connection.executemany(
        "INSERT OR IGNORE INTO gift_event_links(alias,event_key) VALUES(?,?)",
        ((alias, key) for alias in aliases),
    )
