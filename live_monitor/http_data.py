"""Selected monitor HTTP source, account admission and verified room reuse."""
from collections import Counter, OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
import logging
import sqlite3
import threading
import time

import requests

from .follower_metrics import GLOBAL_INTERVAL
from .sources import AccountHTTPDeferred, DouyinClient, RoomResolutionError, normalize_url


METADATA_SPACING = 1.0
ROOM_TTL = 12
ROOM_CACHE_SIZE = 512
METADATA_QUEUE_LIMIT = 8
FAN_CLUB_TTL = 60
# Profiles have their own one-per-minute admission. Giving that single job a
# turn keeps a continuously due status queue from starving profile refresh.
METADATA_PRIORITY = {'add': 0, 'profile': 1, 'fan_club': 1, 'status': 2, 'fan_club_daily': 3}
RESTRICTIONS = {'http_401', 'http_403', 'http_429', 'room_verification_required',
                'guest_verification_required', 'fan_club_access_denied'}


def error_code(error):
    response = getattr(error, 'response', None)
    if isinstance(error, requests.HTTPError) and response is not None:
        return f'http_{response.status_code}'
    return getattr(error, 'code', None) or type(error).__name__


@dataclass(frozen=True)
class Selection:
    source: str
    epoch: int | None
    generation: int | None


@dataclass(frozen=True)
class RoomObservation:
    room: dict
    at: float
    trace: dict


class HTTPData:
    def __init__(self, auth, source, stopped, *, save_fan_club=None):
        self.auth, self.source, self.stopped = auth, source, stopped
        self.save_fan_club = save_fan_club
        self.condition = threading.Condition()
        self.epoch = 0
        self.account_client = None
        self.client_generation = None
        self.metadata_busy = False
        self.queue = []
        self.ticket = 0
        self.normal_active = False
        self.priority_active = 0
        self.next_metadata_at = 0.
        self.next_profile_at = 0.
        self.limits = {}
        self.rooms = OrderedDict()
        self.fan_clubs = OrderedDict()
        self.room_requests = set()
        self.totals = {mode: {} for mode in ('guest', 'account')}
        self.jobs = {mode: {} for mode in self.totals}
        self.counters = Counter()

    def selection(self):
        with self.condition:
            return Selection(self.source, self.epoch, self.auth.status()['generation'] if self.source == 'account' else None)

    def current(self, selection, require_ready=True):
        with self.condition:
            if self.stopped.is_set() or (selection.epoch is not None and
                    (self.source, self.epoch) != (selection.source, selection.epoch)):
                return False
            if selection.source == 'guest':
                return True
            account = self.auth.status()
            return account['generation'] == selection.generation and (not require_ready or account['state'] == 'valid')

    def select(self, source):
        with self.condition:
            if self.source != source:
                self.source = source
                self.epoch += 1
                self._close_obsolete_client()
                self.condition.notify_all()

    def wake(self):
        with self.condition:
            self._close_obsolete_client()
            self.condition.notify_all()

    def _close_obsolete_client(self):
        if self.account_client and not self.metadata_busy and (self.stopped.is_set() or self.source != 'account'
                or self.auth.status()['generation'] != self.client_generation):
            self.account_client.close()
            self.account_client = None

    def _require(self, selection):
        if not self.current(selection, require_ready=False):
            raise AccountHTTPDeferred('http_source_changed')
        if not self.current(selection):
            raise AccountHTTPDeferred('account_http_unavailable', 15)

    def observe(self, mode, role, endpoint, status):
        with self.condition:
            row = self.totals[mode].setdefault(endpoint, {'requests': 0, 'errors': 0, 'roles': {}})
            row['requests'] += 1
            row['errors'] += status is None or status >= 400
            row['roles'][role] = row['roles'].get(role, 0) + 1

    def outcome(self, mode, role, *, at=None, error=None):
        with self.condition:
            info = self.jobs[mode].setdefault(role, {})
            if error is None and at is not None and at >= (info.get('last_success_at') or 0):
                info.update(last_success_at=at, error=None, restriction=None, retry_at=None)
            elif error is not None:
                retry = getattr(error, 'retry_seconds', None)
                info.update(error=error_code(error), restriction=getattr(error, 'restriction', None),
                            last_failed_at=time.time(), retry_at=time.time()+retry if retry else None)

    def snapshot(self):
        with self.condition:
            now = time.monotonic()
            active = {}
            for (endpoint, _), limit in self.limits.items():
                remaining = max(0, limit['until']-now)
                if remaining or limit['probe'] is not None:
                    entry = active.setdefault(endpoint, {'reason': limit['reason'], 'retry_seconds': 0, 'probe': False})
                    if remaining >= entry['retry_seconds']:
                        entry.update(reason=limit['reason'], retry_seconds=remaining)
                    entry['probe'] |= limit['probe'] is not None
            return {'source': self.source, 'ordinary_account_spacing_seconds': METADATA_SPACING,
                    'ordinary_queue': len(self.queue), 'account_limits': active,
                    'counts': {mode: {key: {**row, 'roles': dict(row['roles'])} for key, row in endpoints.items()}
                               for mode, endpoints in self.totals.items()},
                    'jobs': {mode: {key: dict(row) for key, row in jobs.items()} for mode, jobs in self.jobs.items()},
                    'reuse': dict(self.counters)}

    def bind_guest(self, client, role):
        client.request_observer = lambda endpoint, status: self.observe('guest', role, endpoint, status)

    def reserve_profile(self):
        with self.condition:
            now=time.monotonic()
            if now<self.next_profile_at:
                raise AccountHTTPDeferred('anchor_profile_wait',self.next_profile_at-now)
            self.next_profile_at=now+GLOBAL_INTERVAL

    def bind_account(self, client, role, target=None, selection=None, *, generation=None):
        actor = str((target or {}).get('web_rid') or '') if (target or {}).get('anchor_id') else ''
        lane = 'priority' if role in {'gift', 'auth'} else 'rank' if role == 'rank' else 'ordinary'
        attempts = {}

        def before(endpoint):
            with self.condition:
                deadline = time.monotonic()+5
                while True:
                    if selection is not None:
                        self._require(selection)
                    elif (client.cancelled() or self.stopped.is_set() or generation is not None
                            and self.auth.status()['generation'] != generation):
                        raise AccountHTTPDeferred('http_source_changed')
                    now = time.monotonic()
                    scoped = [self.limits[key] for key in {(endpoint, ''), (endpoint, actor)} if key in self.limits]
                    for limit in scoped:
                        if limit['until'] > now or limit['probe'] is not None:
                            self.counters['account_limit_deferrals'] += 1
                            raise AccountHTTPDeferred('account_http_limited', limit['until']-now, limit['reason'])
                    if lane != 'ordinary' or not self.normal_active and not self.priority_active and now >= self.next_metadata_at:
                        break
                    if now >= deadline:
                        self.counters['account_budget_deferrals'] += 1
                        raise AccountHTTPDeferred('account_http_busy')
                    self.condition.wait(min(.2, deadline-now))
                if lane == 'ordinary':
                    self.normal_active = True
                    self.next_metadata_at = now+METADATA_SPACING
                elif lane == 'priority':
                    self.priority_active += 1
                marker = object()
                attempts[endpoint] = (now, marker)
                for limit in scoped:
                    limit['probe'] = marker

        def result(endpoint, outcome, retry):
            with self.condition:
                at, marker = attempts.get(endpoint, (0, None))
                now = time.monotonic()
                if outcome in RESTRICTIONS:
                    # A challenged, identified fixed room supplies narrower evidence
                    # than a 429 or a common endpoint restriction.
                    scope = actor if endpoint in {'fixed_room', 'reflow'} and outcome == 'room_verification_required' else ''
                    key = (endpoint, scope)
                    self.limits[key] = {'reason': outcome, 'at': now,
                                        'until': max(self.limits.get(key, {}).get('until', 0), now+max(60, retry)),
                                        'probe': None}
                    if len(self.limits) > 512:
                        stale = [key for key, limit in self.limits.items() if limit['until'] <= now and limit['probe'] is None]
                        for key in stale:
                            del self.limits[key]
                elif outcome == 'ok':
                    for key in {(endpoint, ''), (endpoint, actor)}:
                        if key in self.limits and self.limits[key]['at'] <= at:
                            del self.limits[key]
                elif outcome == 'finished':
                    for key in {(endpoint, ''), (endpoint, actor)}:
                        limit = self.limits.get(key)
                        if limit and marker is not None and limit['probe'] is marker:
                            limit.update(probe=None, until=max(limit['until'], now+60))
                    if lane == 'ordinary':
                        self.normal_active = False
                    elif lane == 'priority':
                        self.priority_active -= 1
                    self.condition.notify_all()

        client.access_before = before
        client.access_result = result
        client.request_observer = lambda endpoint, status: self.observe('account', role, endpoint, status)

    @contextmanager
    def account_metadata(self, selection, role, target=None):
        with self.condition:
            self._require(selection)
            if len(self.queue) >= METADATA_QUEUE_LIMIT:
                self.counters['account_queue_deferrals'] += 1
                raise AccountHTTPDeferred('account_http_busy')
            self.ticket += 1
            ticket = (METADATA_PRIORITY[role], self.ticket)
            self.queue.append(ticket)
            try:
                deadline = time.monotonic()+12
                while self.metadata_busy or min(self.queue) != ticket:
                    self._require(selection)
                    remain = deadline-time.monotonic()
                    if remain <= 0:
                        self.counters['account_queue_deferrals'] += 1
                        raise AccountHTTPDeferred('account_http_busy')
                    self.condition.wait(min(.2, remain))
                self._require(selection)
                self.metadata_busy = True
            finally:
                self.queue.remove(ticket)
                self.condition.notify_all()
        client = None
        try:
            if self.account_client is None or self.client_generation != selection.generation:
                if self.account_client:
                    self.account_client.close()
                cookie, agent = self.auth.credentials()
                self._require(selection)
                if not cookie:
                    raise AccountHTTPDeferred('account_http_unavailable', 15)
                self.account_client = DouyinClient(cookie, agent)
                self.client_generation = selection.generation
            client = self.account_client
            self.bind_account(client, role, target, selection)
            client.cancelled = lambda: not self.current(selection)
            client.resolution = {}
            yield client
            self._require(selection)
        except Exception as error:
            error.http_trace = dict(client.resolution) if client else {}
            raise
        finally:
            with self.condition:
                self.metadata_busy = False
                self._close_obsolete_client()
                self.condition.notify_all()

    def cached_room(self, selection, url, expected=None, confirm_offline=False):
        with self.condition:
            if not self.current(selection):
                return None
            key = (selection, url)
            saved = self.rooms.get(key)
            if not saved:
                return None
            expires, value = saved
            if time.monotonic() >= expires:
                del self.rooms[key]
                return None
            if expected is not None and str(expected) != str(value.room['anchor_id']):
                raise RoomResolutionError('room_identity_mismatch')
            if confirm_offline and value.room['status']==4 and value.trace.get('source') not in {'confirmed_offline', 'room_page_offline'}:
                return None
            self.counters['account_room_cache_hits'] += 1
            self.rooms.move_to_end(key)
            return RoomObservation(dict(value.room), value.at, {'source': value.trace.get('source'),
                                   'session_kind': 'account', 'http_requests': 0, 'requests': []})

    def _read_room(self, selection, role, url, target, client, confirm_offline):
        expected=(target or {}).get('anchor_id')
        key=(selection,url)
        with self.condition:
            deadline=time.monotonic()+12
            while key in self.room_requests:
                self._require(selection)
                remaining=deadline-time.monotonic()
                if role=='context' or remaining<=0:
                    self.counters['coalesced_metadata_deferrals'] += 1
                    raise AccountHTTPDeferred('account_http_busy')
                self.condition.wait(min(.2,remaining))
            cached=self.cached_room(selection,url,expected,confirm_offline)
            if cached:return cached
            self._require(selection)
            self.room_requests.add(key)
        try:
            client.confirm_offline_page=confirm_offline
            room=(client.detect_live_status(target) if role=='status'
                  else client.public_room(url,expected_anchor_id=expected))
            value=RoomObservation(dict(room),time.time(),dict(client.resolution))
            self._require(selection)
            if room.get('status') in {2,4}:
                with self.condition:
                    for alias in {url,room['url']}:
                        cache_key=(selection,alias)
                        self.rooms[cache_key]=(time.monotonic()+ROOM_TTL,value)
                        self.rooms.move_to_end(cache_key)
                    while len(self.rooms)>ROOM_CACHE_SIZE:self.rooms.popitem(last=False)
            return value
        finally:
            with self.condition:
                self.room_requests.discard(key)
                self.condition.notify_all()

    def account_room(self, selection, role, text, target=None, *, confirm_offline=False, rank_client=None):
        url = normalize_url(text)
        expected = (target or {}).get('anchor_id')
        try:
            self._require(selection)
            value = self.cached_room(selection, url, expected, confirm_offline)
            if not value:
                if rank_client is not None:
                    # The existing rank thread already budgets this fallback.
                    value=self._read_room(selection,role,url,target,rank_client,confirm_offline)
                else:
                    with self.account_metadata(selection,role,target) as client:
                        value=self._read_room(selection,role,url,target,client,confirm_offline)
            self.outcome('account', role, at=value.at)
            return value
        except Exception as error:
            self.outcome('account', role, error=error)
            raise

    def fan_club_snapshots(self, anchors, selection, *, fresh=False):
        with self.condition:
            if not self.current(selection):
                return {}
            now=time.monotonic()
            return {anchor:dict(saved[1]) for anchor in anchors
                    if (saved:=self.fan_clubs.get((selection.generation,anchor)))
                    and (not fresh or now-saved[0]<FAN_CLUB_TTL)}

    def fan_club_stats(self, target, room=None, *, selection=None, role='fan_club'):
        # Club aggregates use the authorized account independently of ordinary monitoring.
        selection = selection or Selection('account', None, self.auth.status()['generation'])
        anchor = str(target.get('anchor_id') or '')
        if not anchor.isascii() or not anchor.isdecimal() or anchor.startswith('0'):
            raise RoomResolutionError('fan_club_unavailable')
        key = (selection.generation, anchor)

        def cached():
            with self.condition:
                self._require(selection)
                saved = self.fan_clubs.get(key)
                if saved and time.monotonic()-saved[0]<FAN_CLUB_TTL:
                    self.fan_clubs.move_to_end(key)
                    return dict(saved[1])
                return None

        try:
            if result := cached():return result
            with self.account_metadata(selection,role,target) as client:
                if result := cached():return result
                if not room or str(room.get('anchor_id'))!=anchor or room.get('room_id') in (None,'',0,'0'):
                    if not target.get('url'):raise RoomResolutionError('fan_club_unavailable')
                    selected = self.selection()
                    known = self.cached_room(selected, target['url'], anchor) if selected.source=='account' else None
                    room = known.room if known else client.public_room(target['url'], expected_anchor_id=anchor)
                if str(room.get('anchor_id'))!=anchor:raise RoomResolutionError('room_identity_mismatch')
                result = client.fan_club_stats(room)
                with self.condition:
                    self._require(selection)
                    self.fan_clubs[key] = (time.monotonic(), dict(result))
                    self.fan_clubs.move_to_end(key)
                    while len(self.fan_clubs)>128:self.fan_clubs.popitem(last=False)
            if self.save_fan_club is not None:
                try:
                    self.save_fan_club(anchor, result)
                except sqlite3.Error:
                    logging.getLogger(__name__).exception('Fan club snapshot could not be saved')
            self.outcome('account',role,at=result['observed_at'])
            return result
        except Exception as error:
            self.outcome('account',role,error=error)
            raise

    def close(self):
        with self.condition:
            if self.account_client and not self.metadata_busy:
                self.account_client.close()
                self.account_client = None
