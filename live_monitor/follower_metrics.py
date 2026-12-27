"""Low-frequency snapshots from the verified anchor's own public profile."""
import logging
import re
import subprocess
import time

import requests

from .fans_query import FansClient, numeric_id, person
from .reporting import day_key
from .sources import AccountHTTPDeferred, GuestAccessDeferred, RoomResolutionError


PROFILE_URL = 'https://live.douyin.com/webcast/user/'
PROFILE_SOURCE = 'guest_anchor_profile'
ACCOUNT_PROFILE_SOURCE = 'account_anchor_profile'
PROFILE_INTERVAL = 3600
GLOBAL_INTERVAL = 60
BOUNDARY_WINDOW = 120
log = logging.getLogger(__name__)


def _profile_owner(body, anchor):
    if not isinstance(body, dict) or type(body.get('status_code')) is not int or body['status_code'] != 0:
        return None
    owner = body.get('data')
    identity = person(owner)
    if not identity or identity['uid'] != anchor:
        return None
    return owner


def _followers(owner):
    follow = (owner or {}).get('follow_info')
    count = follow.get('follower_count') if isinstance(follow, dict) else None
    # The display field can be a sentinel even when the exact count is positive.
    return count if type(count) is int and 0 < count <= 2**63 - 1 else None


def profile_followers(body, anchor):
    return _followers(_profile_owner(body, anchor))


def read_anchor_profile(client, anchor):
    client._start_resolution('anchor_profile')
    params=client._room_signature(FansClient.params({'uid':anchor}),'anchor_profile')
    response=client._metadata_get(PROFILE_URL,params=params,timeout=5,allow_redirects=False)
    response.raise_for_status()
    if response.is_redirect:
        if client.session_kind=='account' and client.access_result:
            client.access_result('anchor_profile','room_verification_required',0)
        raise RoomResolutionError('room_verification_required')
    owner=_profile_owner(response.json(),anchor) if response.status_code==200 else None
    client._parse_note('ok' if owner is not None else 'metadata_missing')
    if owner is None:
        raise RoomResolutionError('anchor_profile_unavailable')
    owned=owner.get('own_room')
    ids=owned.get('room_ids_str') if isinstance(owned,dict) else None
    room_id=numeric_id(ids[0]) if isinstance(ids,list) and len(ids)==1 else ''
    if room_id and 'room_ids' in owned and owned['room_ids']!=[int(room_id)]:
        room_id=''
    return {'followers':_followers(owner),'room_id':room_id,'observed_at':time.time()}


class FollowerSampling:
    def __init__(self, manager):
        self.manager = manager
        self.client = None
        self.task = None
        self.task_key = None
        self.next_request = 0
        self.last = {}

    def schedule(self, samples, now, pool):
        if self.task is not None:
            if not self.task.done():
                return
            retry_at, retry_target = self.task.result()
            self.next_request = max(self.next_request, retry_at)
            if retry_target:self.last.pop(self.task_key,None)
            self.task = None
        if now < self.next_request or self.manager.stop_event.is_set():
            return
        http=getattr(self.manager,'http_data',None)
        selection=http.selection() if http else None
        mode=selection.source if selection else 'guest'
        if mode=='account' and not http.current(selection):return
        eligible = {}
        for public, row in samples:
            anchor = row.get('anchor_id')
            state = row.get('stream_status')
            at = row.get('stream_status_at')
            if (not isinstance(anchor, str) or not re.fullmatch(r'[1-9]\d{0,23}', anchor)
                    or state not in {'live', 'offline'} or at is None or not 0 <= now - at <= 60
                    or row.get('status_check', {}).get('using_last_confirmation')):
                continue
            with public.lock:
                room = public.session_open_room if state == 'live' else public.follower_end_room
            if state == 'live' and room != row.get('room_id'):
                room = None
            if state == 'offline' and room:
                room, ended_at = room
                if not 0 <= now - ended_at <= BOUNDARY_WINDOW:
                    room = None
            previous_at, previous_day, previous_boundary = self.last.get((mode,anchor), (0, None, None))
            boundary = (state, room) if room else None
            new_boundary = boundary is not None and boundary != previous_boundary
            if new_boundary or day_key(now) != previous_day or now - previous_at >= PROFILE_INTERVAL:
                eligible[anchor] = (not new_boundary, previous_at, row, state, room, boundary)
        monitored = {row.get('anchor_id') for _, row in samples}
        self.last = {key: cursor for key, cursor in self.last.items() if key[1] in monitored}
        if not eligible:
            return
        anchor = min(eligible, key=lambda key: (*eligible[key][:2], key))
        _, _, row, state, room, boundary = eligible[anchor]
        self.task_key=(mode,anchor)
        self.last[self.task_key] = now, day_key(now), boundary
        self.next_request = now + GLOBAL_INTERVAL
        self.task = pool.submit(self.fetch, row, anchor, state, room, selection)

    @staticmethod
    def _read(client, anchor, http):
        if http:http.reserve_profile()
        count=read_anchor_profile(client,anchor)['followers']
        if count is None:
            raise RoomResolutionError('anchor_profile_unavailable')
        return count

    def fetch(self, row, anchor, state, room, selection):
        if self.manager.stop_event.is_set():
            return 0,False
        http=getattr(self.manager,'http_data',None)
        mode=selection.source if selection else 'guest'
        try:
            if mode=='account':
                with http.account_metadata(selection,'profile',row) as client:
                    count=self._read(client,anchor,http)
                source=ACCOUNT_PROFILE_SOURCE
            else:
                if self.client is None:self.client=self.manager.guest_client('profile')
                self.manager.live_status.bind_public_client(self.client,row)
                self.client.bootstrap()
                count=self._read(self.client,anchor,http)
                source=PROFILE_SOURCE
            if not self.manager.stop_event.is_set() and (selection is None or http.current(selection)):
                observed=time.time()
                self.manager.db.save_audience_followers(anchor,count,observed,source,room,state)
                if http:http.outcome(mode,'profile',at=observed)
        except (AccountHTTPDeferred,GuestAccessDeferred) as error:
            if http:http.outcome(mode,'profile',error=error)
            return time.time()+error.retry_seconds,True
        except (requests.RequestException, RoomResolutionError, ValueError, OSError, subprocess.SubprocessError) as error:
            if http:http.outcome(mode,'profile',error=error)
            from .message_api import restriction_delay
            return time.time()+max(GLOBAL_INTERVAL,restriction_delay(error)),False
        except Exception:
            log.exception('Unable to save a public anchor follower snapshot')
            return time.time()+GLOBAL_INTERVAL,False
        return 0,False

    def close(self):
        if self.client:
            self.client.close()
