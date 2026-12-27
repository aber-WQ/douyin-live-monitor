"""Conservative upgrade boundaries, separate from current message identity."""

import json
from dataclasses import dataclass
from .reporting import day_key


def intent_counter(connection,key,previous,baseline,quantity,source,cutoff,now):
    """Retain counted history; a resume snapshot cannot allocate the quiet gap.

    Existing offsets also represent an earlier upgrade baseline. Store the raw
    high water and its already counted amount in the existing baseline table.
    """
    epoch=baseline['intent_at'] if baseline else None
    rebase=bool(cutoff and (epoch is None or cutoff>epoch) and
        (epoch is not None or previous is not None and previous['observed_at']<cutoff or previous is None and quantity>1))
    if rebase:
        counted=previous['quantity'] if previous else 0
        offset=baseline['quantity']-(baseline['base_quantity'] if epoch is not None else 0) if baseline else 0
        raw=max(quantity,counted+offset)
        connection.execute('''INSERT INTO gift_counter_baselines(event_key,quantity,at,intent_at,base_quantity) VALUES(?,?,?,?,?)
            ON CONFLICT(event_key) DO UPDATE SET quantity=excluded.quantity,at=excluded.at,intent_at=excluded.intent_at,base_quantity=excluded.base_quantity''',
            (key,raw,now,cutoff,counted))
        return True,((counted,source+';intent_baseline') if counted else None)
    if epoch is not None:
        value=baseline['base_quantity']+max(0,quantity-baseline['quantity'])
        return True,((value,source+';intent_baseline') if value else None)
    return False,None


def _fresh_send(message, room_id, created, cutoff, now):
    sent = getattr(message, 'send_time', 0)
    if sent > 10**12:
        sent /= 1000
    return sent if (
        message.repeat_end in (0, 1)
        and message.common.msg_id > 0
        and message.common.room_id > 0
        and str(message.common.room_id) == str(room_id)
        and str(message.user.id or message.user.id_str or '0') != '0'
        and not (message.gift_id and message.gift.id and message.gift_id != message.gift.id)
        and cutoff < sent <= now + 5
        and cutoff < created <= now + 5
        and -1 <= created - sent <= 10
    ) else None


def _single(message, quantity):
    return (message.combo_count == 1 and
            message.repeat_count == message.group_count == message.total_count == quantity)


def confirmed_pack(message, room_id, quantity, created, cutoff, now):
    """Envelope time alone cannot prove a fresh send after a pause."""
    return bool(quantity > 1 and _single(message, quantity)
                and _fresh_send(message, room_id, created, cutoff, now))


@dataclass
class _High:
    context: tuple
    at: float
    sent: float
    created: float
    mid: int
    quantity: int
    step: int
    initial: bool
    end: tuple | None = None
    restart: tuple | None = None


def _reconcile_order(db, key, context, message, msg_id, previous, baseline, quantity, created, now):
    """Require independent send evidence. Never split on a counter drop alone.

    Serialized by the ledger lock. Only retain short-lived numeric evidence.
    Eviction or restart leaves the normal cumulative rules in force.
    """
    recent = db._gift_order
    while recent and now - next(iter(recent.values())).at > 10:
        recent.popitem(last=False)
    high = recent.get(key)
    if high is None and (baseline or quantity <= 1 or message.repeat_end):
        return
    _, room, intent, monitor, *_ = context
    sent = _fresh_send(message, room, created, max(monitor or 0, intent), now)
    mid = message.common.msg_id
    if (not sent or str(mid) != msg_id or message.repeat_count != quantity
            or not message.gift.is_set('diamond_count')
            or int(created // 60) != int(sent // 60)):
        return
    step = message.group_count
    if (not baseline and not message.repeat_end and quantity > 1
            and message.combo_count > 1 and 0 < step == message.total_count < quantity
            and (previous is None or (
                previous['accounting_version'] == 2 and previous['count_source'] == 'repeat_count'
                and previous['observed_at'] >= intent and previous['quantity'] == quantity - 1
                and previous['raw_repeat_count'] == previous['raw_combo_count'] == quantity - 1
                and previous['raw_group_count'] == previous['raw_total_count'] == 1
                and previous['unit_diamonds'] == message.gift.diamond_count
                and quantity == message.combo_count and step == 1))):
        recent[key] = _High(context, now, sent, created, mid, quantity, step, previous is None)
        recent.move_to_end(key)
        if len(recent) > 1024:
            recent.popitem(last=False)
        return
    if (not high or high.context != context or high.mid == mid or not 0 <= now - high.at <= 10
            or int(high.created // 60) != int(created // 60)):
        return
    def previously_seen():
        return db.connection.execute('SELECT 1 FROM gift_event_links WHERE alias=?', (f'm:{room}:{mid}',)).fetchone()

    if high.initial:
        # A later envelope can certify the earlier first pack, e.g. 111 then
        # 100 with the subsequent native 11-unit step. Count 111, never 211.
        if (previous or not baseline or baseline['intent_at'] != intent or baseline['base_quantity']
                or baseline['quantity'] != high.quantity or baseline['at'] != high.at
                or not message.repeat_end or not _single(message, quantity)
                or not 0 < high.sent - sent <= 10 or quantity + high.step != high.quantity
                or previously_seen()):
            return
        stage = 'verified_late_first'
        total = high.quantity
    else:
        # A fresh, independent single after a matching terminal. The terminal
        # may arrive second. Retain the high water against replays of either.
        if (baseline or not previous or previous['quantity'] != high.quantity
                or previous['updated_at'] != high.at):
            return
        end, restart = high.end, high.restart
        if (message.repeat_end and quantity == message.combo_count == high.quantity
                and step == message.total_count == 1 and sent == high.sent and created > high.created):
            if end or previously_seen():
                return
            end = (mid, created)
        elif (not message.repeat_end and quantity == 1 and _single(message, 1)
              and 0 < sent - high.sent <= 10 and created >= sent):
            if restart or previously_seen():
                return
            restart = (mid, created)
        else:
            return
        if not end or not restart:
            high.end, high.restart = end, restart
            return
        if end[0] == restart[0] or end[1] >= restart[1]:
            return
        stage = 'verified_new_single'
        total = high.quantity + 1
    if high.initial:
        db.connection.execute('DELETE FROM gift_counter_baselines WHERE event_key=?', (key,))
    # On success the stored quantity / baseline guards stop a second credit.
    # Keep the proof until expiry so a rolled-back transaction can be retried.
    db._gift_result.pack = (stage, total if high.initial else 1)
    return total, 'repeat_count;' + stage


def legacy_counter(
    db,
    identifier,
    room_id,
    message,
    msg_id,
    key,
    previous,
    quantity,
    source,
    created,
    now,
    intent_since=None,
    monitor_since=0,
    scope='anchor',
):
    connection = db.connection
    legacy_room = str(room_id) in db.legacy_message_rooms
    if (
        legacy_room
        and message.group_id
        and connection.execute(
            "SELECT 1 FROM gifts WHERE event_key=? AND accounting_version=1",
            (f"{room_id}:message:{msg_id}",),
        ).fetchone()
    ):
        return None
    if created and created < db.accounting_boundary and previous is None:
        if connection.execute(
            "SELECT 1 FROM gifts WHERE room_id=? AND accounting_version=1 LIMIT 1",
            (str(room_id),),
        ).fetchone():
            return None
    if intent_since and message.group_id and (message.user.id or message.user.id_str):
        baseline=connection.execute('SELECT * FROM gift_counter_baselines WHERE event_key=?',(key,)).fetchone()
        if (quantity > 1 and previous is None and baseline is None and not legacy_room
                and confirmed_pack(message, room_id, quantity, created, max(monitor_since or 0, intent_since), now)):
            db._gift_result.pack = ('confirmed_pack', quantity)
            return quantity, source
        if not legacy_room and (key in db._gift_order or (not baseline and quantity > 1 and not message.repeat_end)):
            context = (identifier, str(room_id), intent_since, monitor_since, scope, message.group_id,
                       message.gift_id or message.gift.id, str(message.user.id or message.user.id_str),
                       str(message.to_user.id or message.to_user.id_str or ''), message.gift.diamond_count)
            recovered = _reconcile_order(db, key, context, message, msg_id, previous, baseline, quantity, created, now)
            if recovered:
                return recovered
        handled,result=intent_counter(connection,key,previous,baseline,quantity,source,intent_since,now)
        if handled:
            if previous is None and baseline is None:
                db._gift_result.pack = ('initial_baseline', quantity)
            if result is None or previous is not None and result[0]<=previous['quantity']:db._gift_result.reason='intent_baseline'
            return result
    if not (
        legacy_room and message.group_id and (message.user.id or message.user.id_str)
    ):
        return quantity, source
    baseline = connection.execute(
        "SELECT * FROM gift_counter_baselines WHERE event_key=?", (key,)
    ).fetchone()
    if baseline:
        if baseline['intent_at'] is not None:
            return intent_counter(connection,key,previous,baseline,quantity,source,baseline['intent_at'],now)[1]
        quantity = max(0, quantity - baseline['quantity'])
        return (quantity, source + ";upgrade_baseline") if quantity else None
    if previous is None and quantity > 1:
        connection.execute(
            "INSERT INTO gift_counter_baselines(event_key,quantity,at) VALUES(?,?,?)", (key, quantity, now)
        )
        day = day_key(now)
        old = db.setting("gift_accounting_legacy_through_day")
        # Keep this marker in the surrounding gift transaction; set_setting()
        # opens a nested connection context and could commit the baseline early.
        connection.execute(
            """INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            ("gift_accounting_legacy_through_day", json.dumps(max(day, old or day))),
        )
        connection.execute(
            """INSERT INTO gift_legacy_days VALUES(?,?) ON CONFLICT(streamer_id)
            DO UPDATE SET through_day=MAX(through_day,excluded.through_day)""",
            (identifier, day),
        )
        db.invalidate_summaries()
        return None
    return quantity, source
