"""Explicit cumulative group counting; no guesses from names or timestamps."""

from dataclasses import dataclass
import hashlib


class UnreliableGift(ValueError):
    """A safe reason code, never a raw message or credential."""


def counter(message):
    for name in ("repeat_count", "combo_count", "group_count", "total_count"):
        value = getattr(message, name)
        if value > 0:
            return int(value), name
    raise UnreliableGift("count_missing")


def sent_time(message, now):
    value = message.common.create_time
    if value > 10**12:
        value /= 1000
    if value < 0 or value > now + 300:
        raise UnreliableGift("invalid_gift_time")
    return value


@dataclass(frozen=True)
class GiftData:
    gift_id: str
    name: str
    sender_key: str | None
    recipient: str | None
    msg_id: str
    icon: str
    price: int | None
    sender_name: str | None
    sender_level: int | None
    recipient_name: str | None


def describe(message, salt, payload_id):
    gift_id = str(message.gift_id or message.gift.id)
    sender = str(message.user.id or message.user.id_str or "")
    recipient = str(message.to_user.id or message.to_user.id_str or "")
    sender = "" if sender == "0" else sender
    recipient = None if recipient in {"", "0"} else recipient
    urls = message.gift.icon.url_list_list or message.gift.image.url_list_list
    grade = message.user.pay_grade
    return GiftData(
        gift_id,
        message.gift.name or f"礼物 {gift_id}",
        hashlib.sha256((salt + sender).encode()).hexdigest() if sender else None,
        recipient,
        str(payload_id or message.common.msg_id),
        urls[0] if urls else "",
        int(message.gift.diamond_count)
        if message.gift.is_set("diamond_count")
        else None,
        message.user.nick_name or None,
        int(grade.level) if grade.is_set("level") else None,
        message.to_user.nick_name or None,
    )


def metadata_changed(previous, data, group):
    return any(
        [
            data.sender_name is not None
            and data.sender_name != previous["sender_name"],
            data.sender_level is not None
            and data.sender_level != previous["sender_level"],
            previous["unit_diamonds"] is None and data.price is not None,
            previous["sender_key"] is None and data.sender_key is not None,
            not previous["raw_group_id"] and bool(group),
            previous["recipient_id"] is None and data.recipient is not None,
            previous["recipient_name"] is None and bool(data.recipient_name),
        ]
    )


def evidence(message, source):
    return (
        2,
        str(message.group_id or ""),
        source,
        message.repeat_count,
        message.combo_count,
        message.group_count,
        message.total_count,
        message.repeat_end,
    )
