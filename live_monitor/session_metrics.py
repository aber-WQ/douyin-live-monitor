"""Verified native cumulative likes and observed online maximum, per room scene."""
import math

from .vendor.douyin_proto import LikeMessage

FIELDS = ('session_likes', 'session_likes_at', 'monitored_online_peak', 'monitored_online_peak_at')
MAX_COUNT = 2**63 - 1


def exact_count(value):
    return type(value) is int and 0 <= value <= MAX_COUNT


def observe_online(state, value, at):
    if not exact_count(value):
        return
    previous = state.get('monitored_online_peak')
    if previous is None or value > previous:
        state.update(monitored_online_peak=value, monitored_online_peak_at=at)


def native_like_total(message, room):
    if message.common.room_id and str(message.common.room_id) != str(room['room_id']):
        return None
    if message.linkmic_guest_uid and str(message.linkmic_guest_uid) != str(room['anchor_id']):
        return None
    return message.total if message.is_set('total') and exact_count(message.total) else None


def observe_likes(state, payload, room, at, *, message=None):
    message = LikeMessage().parse(payload) if message is None else message
    total = native_like_total(message, room)
    if total is None:
        return False
    previous = state.get('session_likes')
    if previous is None or total >= previous:
        # Never add count or infer a total from individual like events.
        state.update(session_likes=total, session_likes_at=at)
        return True
    return False


def stored_values(row):
    values = {}
    for field in ('session_likes', 'monitored_online_peak'):
        stamp = row.get(field + '_at')
        valid = exact_count(row.get(field)) and type(stamp) in (int, float) and math.isfinite(stamp) and stamp > 0
        values[field] = row.get(field) if valid else None
        values[field + '_at'] = stamp if valid else None
    return values
