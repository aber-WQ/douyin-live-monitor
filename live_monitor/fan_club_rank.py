"""The user's selected anchors, ranked by verified fan club snapshots."""
import json
import logging
import math
import time

import requests

from .fans_query import numeric_id
from .follower_metrics import ACCOUNT_PROFILE_SOURCE, PROFILE_INTERVAL, read_anchor_profile
from .http_data import RESTRICTIONS, Selection, error_code
from .message_api import restriction_delay
from .read_model import read_query
from .reporting import day_key, day_start
from .sources import AccountHTTPDeferred, RoomResolutionError


ARCHIVE_HOUR = 23
CAPTURE_INTERVAL = 20
CAPTURE_SETTING = 'fan_club_snapshot_capture'
log = logging.getLogger(__name__)


class FanClubSnapshotStorage:
    def _init_fan_club_snapshots(self):
        self.connection.execute('''CREATE TABLE IF NOT EXISTS fan_club_daily(
            anchor_id TEXT NOT NULL, day TEXT NOT NULL, observed_at REAL NOT NULL,
            total_members INTEGER NOT NULL, lit_members INTEGER NOT NULL CHECK(lit_members BETWEEN 0 AND total_members),
            PRIMARY KEY(anchor_id, day)) WITHOUT ROWID''')

    def save_fan_club_snapshot(self, anchor, club):
        at = club['observed_at']
        with self.lock, self.connection:
            updated = self.connection.execute('''INSERT INTO fan_club_daily VALUES(?,?,?,?,?)
                ON CONFLICT(anchor_id, day) DO UPDATE SET observed_at=excluded.observed_at,
                    total_members=excluded.total_members, lit_members=excluded.lit_members
                WHERE excluded.observed_at > fan_club_daily.observed_at''',
                (anchor, day_key(at), at, club['total_members'], club['lit_members']))
            if updated.rowcount:
                self.connection.execute('''DELETE FROM fan_club_daily WHERE anchor_id=? AND day < (
                    SELECT date(MAX(day),'-30 day') FROM fan_club_daily WHERE anchor_id=?)''',
                    (anchor, anchor))

    @read_query
    def fan_club_readings(self, anchors, day=None):
        rows = self.connection.execute('''SELECT targets.value AS anchor_id,
                c.observed_at, c.total_members, c.lit_members, f.followers, f.at AS followers_at
            FROM json_each(?) AS targets LEFT JOIN fan_club_daily c ON c.anchor_id=targets.value
                AND c.day=COALESCE(?, (SELECT day FROM fan_club_daily WHERE anchor_id=targets.value
                                      ORDER BY day DESC LIMIT 1))
            LEFT JOIN audience_followers_daily f ON f.anchor_id=targets.value
                AND f.day=(SELECT day FROM audience_followers_daily WHERE anchor_id=targets.value
                           AND day<=? ORDER BY day DESC LIMIT 1)''',
            (json.dumps(list(anchors)), day, day or '9999-12-31'))
        return {row['anchor_id']: dict(row) for row in rows}


def fan_club_targets(streamers, references):
    targets = {}
    for row in (*streamers, *references):
        anchor = numeric_id(row.get('anchor_id'))
        if anchor and anchor not in targets:
            targets[anchor] = {**row, 'anchor_id': anchor}
    return targets


def fan_club_row(target, followers, club):
    return {key: target.get(key) for key in ('anchor_id', 'nickname', 'avatar')} | {
        key: source.get(key) for source, keys in (
            (followers, ('followers', 'followers_at')),
            (club, ('total_members', 'lit_members', 'observed_at')),
        ) for key in keys
    }


def fan_club_ranking(monitor, targets, generation):
    yesterday = day_key(day_start(day_key(time.time())) - 1)
    latest = monitor.db.fan_club_readings(targets)
    daily = monitor.db.fan_club_readings(targets, day=yesterday)
    cached = monitor.http_data.fan_club_snapshots(targets, Selection('account', None, generation))
    items = []
    for anchor, target in targets.items():
        saved = latest.get(anchor, {})
        club = cached.get(anchor, {})
        if (saved.get('observed_at') or 0) >= (club.get('observed_at') or 0):
            club = saved
        items.append(fan_club_row(target, saved, club))
    return {'generation': generation, 'items': items, 'yesterday': yesterday,
            'yesterday_items': [fan_club_row(target, daily[anchor], daily[anchor])
                                for anchor, target in targets.items()],
            'archive_hour': ARCHIVE_HOUR}


def query_fan_club_rank(monitor, target, generation, *, resume=False, scheduled=False):
    http = monitor.http_data
    selection = Selection('account', None, generation)
    anchor = target['anchor_id']
    if not http.current(selection, require_ready=False):
        raise AccountHTTPDeferred('http_source_changed')
    if not http.current(selection):
        raise AccountHTTPDeferred('account_http_unavailable')
    room = monitor.live_status.live_room(target['id']) if target.get('id') else None
    if room and str(room.get('anchor_id')) != anchor:
        room = None
    saved = monitor.db.fan_club_readings([anchor]).get(anchor, {})
    follower = saved
    club = http.fan_club_snapshots([anchor], selection, fresh=not resume).get(anchor)
    retry_seconds = 0
    notice = None

    profile_old = time.time()-(follower.get('followers_at') or 0) >= PROFILE_INTERVAL
    if (profile_old and not scheduled) or not (club or room or target.get('url')):
        try:
            with http.account_metadata(selection, 'fan_club_daily' if scheduled else 'profile', target) as client:
                http.reserve_profile()
                profile = read_anchor_profile(client, anchor)
            if not http.current(selection):
                raise AccountHTTPDeferred('http_source_changed')
            at, count = profile['observed_at'], profile['followers']
            if count is not None:
                monitor.db.save_audience_followers(anchor, count, at, ACCOUNT_PROFILE_SOURCE)
                follower = {'followers': count, 'followers_at': at}
            http.outcome('account', 'profile', at=at)
            if not room and profile['room_id']:
                room = {'anchor_id': anchor, 'room_id': profile['room_id']}
        except RoomResolutionError as failure:
            if failure.code == 'anchor_profile_wait':
                retry_seconds = math.ceil(failure.retry_seconds)
            elif failure.code != 'anchor_profile_unavailable':
                raise

    if club is None:
        if room or target.get('url'):
            try:
                club = http.fan_club_stats(target, room, selection=selection,
                                           role='fan_club_daily' if scheduled else 'fan_club')
            except RoomResolutionError as failure:
                if failure.code not in {'fan_club_unavailable', 'room_identity_mismatch', 'room_metadata_unavailable',
                                         'room_status_unknown', 'room_response_empty'}:
                    raise
                notice = str(failure)
        elif not retry_seconds:
            notice = '平台暂未返回可核验的直播间'
    if not http.current(selection):
        raise AccountHTTPDeferred('http_source_changed')
    if club is None:
        club = http.fan_club_snapshots([anchor], selection).get(anchor) or saved
    return fan_club_row(target, follower, club) | {'retry_seconds': retry_seconds, 'notice': notice}


class FanClubSnapshotCapture:
    def __init__(self, monitor, references):
        self.monitor = monitor
        self.references = references
        self.task = None
        self.next_at = 0
        self.phase = None
        self.recheck_at = float('inf')
        self.deferred = {}

    def schedule(self, pool):
        if self.task is not None:
            if not self.task.done():
                return
            try:
                self.task.result()
            except Exception:
                log.exception('Fan club snapshot capture failed')
            self.task = None
        if (time.time() >= min(self.next_at,self.recheck_at) and not self.monitor.stop_event.is_set()
                and self.monitor.auth.status()['state'] == 'valid'):
            self.task = pool.submit(self.capture_one)

    def capture_one(self, now=None):
        now = time.time() if now is None else now
        self.recheck_at=float('inf')
        self.next_at = now + CAPTURE_INTERVAL
        monitor = self.monitor
        account = monitor.auth.status()
        if monitor.stop_event.is_set() or account['state'] != 'valid':
            return
        today = day_key(now)
        midnight = day_start(today)
        evening = midnight + ARCHIVE_HOUR * 3600
        closing = now >= evening
        ends_at = midnight + 86400 if closing else evening
        phase = today + ('/evening' if closing else '/initial')
        if phase != self.phase:
            self.deferred.clear()
            self.phase = phase
        targets = fan_club_targets(monitor.db.streamers(), self.references(with_urls=True))
        if not targets:
            self.next_at = now + 300
            return
        readings = monitor.db.fan_club_readings(targets)
        saved = monitor.db.setting(CAPTURE_SETTING, {})
        if saved.get('blocked_until', 0) > now:
            self.next_at = saved['blocked_until']
            return
        if saved.get('phase') != phase:
            saved = {'phase': phase, 'done': []}
            monitor.db.set_setting(CAPTURE_SETTING, saved)
        if saved.get('stopped'):
            self.next_at = ends_at
            return
        done = set(saved['done'])
        cutoff = evening if closing else 1  # Daytime fills only anchors without any known reading.
        pending = [anchor for anchor in targets if anchor not in done
                   and (readings[anchor].get('observed_at') or 0) < cutoff]
        if not pending:
            # Local membership recheck only. Never accelerate an endpoint cooldown.
            self.recheck_at = now + 120
            self.next_at = ends_at
            return
        anchor = next((key for key in pending if self.deferred.get(key, 0) <= now), None)
        if anchor is None:
            self.next_at = min(ends_at, min(self.deferred[key] for key in pending))
            return
        try:
            result = query_fan_club_rank(monitor, targets[anchor], account['generation'], scheduled=True)
        except AccountHTTPDeferred as error:
            self.next_at = max(self.next_at, now + error.retry_seconds)
            if error.code == 'account_http_limited':
                monitor.db.set_setting(CAPTURE_SETTING, {**saved, 'blocked_until': self.next_at})
            return
        except (RoomResolutionError, requests.RequestException, ValueError, OSError) as error:
            if error_code(error) in RESTRICTIONS:
                blocked_until = now + max(60, restriction_delay(error))
                monitor.db.set_setting(CAPTURE_SETTING, {**saved, 'stopped': True, 'blocked_until': blocked_until})
                self.next_at = max(ends_at, blocked_until)
                return
        else:
            if result['retry_seconds']:
                self.deferred[anchor] = now + result['retry_seconds']
                return
        monitor.db.set_setting(CAPTURE_SETTING, {**saved, 'done': [*saved['done'], anchor]})
