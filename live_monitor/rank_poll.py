"""Scheduling policy for the one shared leaderboard worker."""
from .message_api import restriction_delay
from .sources import GuestAccessDeferred, RankPeriodMismatch


FAST_RANK_INTERVAL = 3
TOP_INTERVAL = 15
SUPPLEMENT_INTERVAL = 15
SUPPLEMENT_PER_ROOM = 60
SUPPLEMENT_BATCH = 2
ROOM_CONTEXT_TTL = 300
LANES = ('full', 'hour', 'top', 'supplement', 'context')


def normalize_rank(payload, kind, *, wire=True):
    """Copy only valid rows. Retain platform positions, never renumber around a hole."""
    from .sources import RankSourceError
    if not isinstance(payload, dict) or not isinstance(payload.get('ranks'), list):
        raise RankSourceError('rank_invalid_response')
    rows=[]
    seen=set()
    for row in payload['ranks']:
        if not isinstance(row,dict) or not isinstance(row.get('user'),dict):
            continue
        user=row['user']
        uid=str(user.get('id_str') or user.get('id') or '')
        position=row.get('rank' if kind=='popularity' else 'index')
        if not uid or uid in seen or type(position) is not int or position<0:
            continue
        if wire and (not uid.isdecimal() or not uid.strip('0') or
                user.get('id') and str(user['id'])!=uid):
            continue
        room=user.get('own_room')
        ids=room.get('room_ids_str') if isinstance(room,dict) else None
        if not isinstance(ids,list):ids=[]
        ids=[str(i) for i in ids if type(i) in (str,int) and i and (not wire or str(i).isdecimal() and str(i).strip('0'))]
        if not ids and kind=='popularity':
            continue
        clean=dict(user,id_str=uid,own_room={'room_ids_str':ids})
        if not isinstance(clean.get('nickname'),str):clean['nickname']='未知主播'
        safe=dict(row,user=clean)
        for name in ('gap_description','contributor_text'):
            if not isinstance(safe.get(name),str):safe[name]=''
        rows.append(safe)
        seen.add(uid)
    if payload['ranks'] and not rows:
        raise RankSourceError('rank_invalid_response')
    anchor=payload.get('anchor_info')
    return dict(payload,ranks=rows,anchor_info=anchor if isinstance(anchor,dict) else {},
                _invalid_rows=len(payload['ranks'])-len(rows))


def observation_key(lane, payload, context=None):
    if lane == 'full':
        return payload['hour_start'], payload['values']
    rows = tuple((row.get('rank', row.get('index')), row.get('gap_description'),
                  row.get('contributor_text'), (row.get('user') or {}).get('id_str'),
                  tuple(((row.get('user') or {}).get('own_room') or {}).get('room_ids_str') or ()))
                 for row in payload.get('ranks', ()))
    anchor = payload.get('anchor_info') or {}
    local = (anchor.get('score_desc'), anchor.get('contributor_text'), anchor.get('rank'))
    return payload.get('_hour_start'), context, rows, local


class RankSchedule:
    def __init__(self):
        self.due = dict.fromkeys(LANES, 0.)
        self.errors = {}
        self.local_wait = set()
        self.previous = {}
        self.unchanged = {}
        self.failed = {}

    def success(self, lane, now, key):
        self.errors.pop(lane, None)
        self.failed.pop(lane, None)
        self.local_wait.discard(lane)
        if lane in ('full', 'hour'):
            identical = key == self.previous.get(lane)
            repeats = min(3, self.unchanged.get(lane, 0) + 1) if identical else 0
            self.unchanged[lane] = repeats
            self.previous[lane] = key
            interval = (FAST_RANK_INTERVAL, FAST_RANK_INTERVAL, 6, 12)[repeats]
        else:
            interval = {'top':TOP_INTERVAL,'supplement':SUPPLEMENT_INTERVAL,'context':ROOM_CONTEXT_TTL}[lane]
        self.due[lane] = now + interval
        return interval

    def failure(self, lane, now, error):
        code = getattr(error, 'code', None)
        status = getattr(getattr(error, 'response', None), 'status_code', None)
        if isinstance(error, GuestAccessDeferred):
            reason = error.wait_reason
        elif isinstance(error, RankPeriodMismatch):
            reason = 'period_transition'
        elif status is not None:
            reason = f'http_{status}'
        else:
            reason = code or 'network_or_invalid_response'
        if reason == 'manual_verification':
            self.local_wait.add(lane)
        else:
            self.local_wait.discard(lane)
        delay = max(10, restriction_delay(error), getattr(error, 'retry_seconds', 0))
        if reason in ('guest_verification_required', 'room_verification_required'):
            delay = max(120, delay)
        elif reason in ('rank_empty_response','rank_invalid_response','rank_platform_response','network_or_invalid_response'):
            count=self.failed.get(lane,0)+1 if self.errors.get(lane)==reason else 1
            self.failed[lane]=count
            delay=max(delay,min(60,10*2**min(count-1,3)))
        self.errors[lane] = reason
        self.due[lane] = now + delay
        return reason, delay

    def verification_finished(self, now):
        for lane in self.local_wait:
            self.due[lane] = min(now, self.due[lane])
        self.local_wait.clear()
