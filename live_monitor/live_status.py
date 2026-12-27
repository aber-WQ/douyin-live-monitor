"""Bounded, staggered live discovery independent of message-collection leases."""
import threading
import time
import logging
import re
from collections import Counter

import requests

from .sources import AccountHTTPDeferred,GuestDouyinClient,GuestAccessDeferred
from .diagnostic_history import safe_trace,error_type as safe_error_type,reason as safe_reason

TRANSIENT_STATUS_ERRORS={'room_response_empty','room_metadata_unavailable','room_status_unknown','offline_unconfirmed',
                         'ReadTimeout','ConnectTimeout','ConnectionError','TimeoutError'}
ROOM_ENDPOINTS={'home','room_enter','fixed_room','share','reflow'}
SHARED_ENDPOINTS={'home','rank_full','rank_hour','rank_top','anchor_profile'}
PUBLIC_ENDPOINTS=ROOM_ENDPOINTS|SHARED_ENDPOINTS
OFFLINE_PAGE_INTERVAL = 120


def status_from_packet(row, packet_at):
    if not packet_at or not 0 <= time.time()-packet_at <= 30:
        return
    if row.get('stream_status')=='offline' and (row.get('stream_status_at') or 0)>=packet_at:
        return
    row.update(stream_status='live',stream_status_at=packet_at)
    row['status_check']={**row.get('status_check',{}),'checked_at':packet_at,'source':'messages',
                         'confirmed_source':'messages','confirmed_http_source':None,'http_source':None,
                         'error_code':None,'rate_limited_until':None,'deferred_reason':None,
                         'using_last_confirmation':False,'last_confirmed_status':'live',
                         'last_confirmed_source':'messages','evidence_expires_at':packet_at+60}


class LiveStatusWatcher:
    def __init__(self, changed, evidence, interval=15, concurrency=2, spacing=.3,event_sink=None,client_factory=None,http_data=None):
        self.changed,self.evidence=changed,evidence
        self.interval,self.spacing=interval,spacing
        self.condition=threading.Condition(threading.RLock())
        self.entries={};self.inflight=set();self.next_dispatch=0.;self.stopped=False
        self.event_sink=event_sink
        self.local=threading.local()
        self.client_factory=client_factory
        self.http_data=http_data
        self.checks_started=self.checks_finished=self.checks_failed=self.responses_discarded=0
        self.last_finished_at=None
        self.public_limits={}
        self.public_inflight={};self.verification_owner=None
        self.status_requests=Counter()
        self.threads=[threading.Thread(target=self.run,daemon=True,name=f'live-status-{i}') for i in range(concurrency)]

    def start(self):
        for thread in self.threads:thread.start()

    def sync(self, streamers):
        now=time.monotonic()
        with self.condition:
            remaining={s['id'] for s in streamers}
            self.entries={k:v for k,v in self.entries.items() if k in remaining}
            for index,s in enumerate(streamers):
                old=self.entries.get(s['id'])
                identity=(s['anchor_id'],s['web_rid'],s['url'],bool(s['enabled']))
                if old and old['identity']==identity:
                    old['target']=dict(s);continue
                self.entries[s['id']]={'target':dict(s),'identity':identity,'version':(old['version']+1 if old else 1),
                    'due':now+index*self.spacing,'active':False,'failures':0,'manual':False,'last_manual':None,
                    'page_checked_at':None,
                    'room':None,'stream_status':'unknown','stream_status_at':None,'last_confirmed_status':None,'last_trace':{},'last_failure':None,
                    'check':{'checked_at':None,'last_attempt_at':None,'next_check_at':None,'checking':False,
                             'source':None,'confirmed_source':None,'error_code':None,'interval_seconds':self.interval}}
            self.condition.notify_all()

    def wake(self):
        with self.condition:self.condition.notify_all()

    def http_available(self, selected_source=None):
        with self.condition:
            now=time.monotonic()
            for entry in self.entries.values():
                check=entry['check']
                if check.get('error_code') in {'account_http_unavailable','http_source_changed'} or (
                    selected_source and check.get('error_code') and check.get('http_source')!=selected_source):
                    entry['due']=min(now,entry['due'])
            self.condition.notify_all()

    def control_token(self, identifier, room_id):
        with self.condition:
            entry = self.entries.get(identifier)
            if (entry and entry['target']['enabled'] and entry['stream_status']=='live'
                and entry['room'] and entry['room']['room_id']==room_id):
                return entry, entry['version']
            return None

    def mark_ended(self, identifier, room_id=None):
        snapshot = self.commit_room_end(identifier,room_id)
        if snapshot is not None and room_id is not None:self.changed(identifier,snapshot,None)
        return snapshot is not None

    def commit_room_end(self, identifier, room_id, *, token=None):
        """Commit while the caller still owns the admitted feed; publish outside its lock."""
        with self.condition:
            entry=self.entries.get(identifier)
            if not entry:return None
            if token is not None and (entry is not token[0] or entry['version']!=token[1] or not entry['target']['enabled']):
                return None
            room=entry['room']
            if room_id is not None and (not room or str(room['room_id'])!=str(room_id)):return None
            now=time.time()
            entry.update(version=entry['version']+1,room=None,stream_status='offline',stream_status_at=now,
                         last_confirmed_status='offline',failures=0,due=time.monotonic()+self.interval)
            entry['check'].update(checked_at=now,source='control',confirmed_source='control',error_code=None,
                                  confirmed_http_source=None,http_source=None,next_check_at=now+self.interval,
                                  rate_limited_until=None,deferred_reason=None)
            self._resolve_failure(entry,now)
            self.condition.notify_all()
            return self.snapshot(identifier)

    def confirm_live(self, identifier, room):
        with self.condition:
            entry=self.entries.get(identifier)
            if not entry or str(entry['target']['anchor_id'])!=str(room.get('anchor_id')):return
            now=time.time()
            entry.update(version=entry['version']+1,room=dict(room),stream_status='live',stream_status_at=now,last_confirmed_status='live',
                         failures=0,due=time.monotonic()+self.interval)
            entry['check'].update(checked_at=now,source='connection',confirmed_source='connection',error_code=None,
                                  confirmed_http_source=None,http_source=None,deferred_reason=None,rate_limited_until=None,
                                  next_check_at=now+self.interval)
            self._resolve_failure(entry,now)
            self.condition.notify_all()

    def confirm_discovery(self, identifier, room, observed_at, mode):
        """The same verified public-room response can seed add and discovery."""
        fresh=self.evidence(identifier)
        if fresh and str(fresh.get('anchor_id'))==str(room.get('anchor_id')):
            return
        with self.condition:
            entry=self.entries.get(identifier)
            now=time.time()
            if (not entry or str(entry['target']['anchor_id'])!=str(room.get('anchor_id'))
                    or str(entry['target']['web_rid'])!=str(room.get('web_rid')) or room.get('status') not in {2,4}
                    or not 0<=now-observed_at<=60 or observed_at<(entry['stream_status_at'] or 0)):
                return
            status='live' if room['status']==2 else 'offline'
            entry.update(version=entry['version']+1,room=dict(room),stream_status=status,stream_status_at=observed_at,
                         last_confirmed_status=status,failures=0,due=time.monotonic()+self.interval)
            entry['check'].update(checked_at=observed_at,source='anchor_add',confirmed_source='anchor_add',
                                  confirmed_http_source=mode,http_source=mode,error_code=None,rate_limited_until=None,
                                  deferred_reason=None,next_check_at=now+self.interval)
            self._resolve_failure(entry,now)
            snapshot=self.snapshot(identifier)
            self.condition.notify_all()
        self.changed(identifier,snapshot,dict(room))

    def snapshot(self, identifier,include_trace=False):
        with self.condition:
            entry=self.entries.get(identifier)
            if not entry:return {'stream_status':'unknown','stream_status_at':None,'status_check':{}}
            status=entry['stream_status']
            at=entry['stream_status_at']
            if not at or not 0<=time.time()-at<=60:status='unknown'
            check=dict(entry['check'])
            check.update(using_last_confirmation=bool(check.get('error_code') and status!='unknown'),
                         account_evidence_fresh=bool(status!='unknown' and check.get('confirmed_source')=='account_status'),
                         last_confirmed_status=entry['last_confirmed_status'],last_confirmed_source=check.get('confirmed_source'),
                         evidence_expires_at=at+60 if at else None)
            result={'stream_status':status,'stream_status_at':at,'status_check':check}
            if include_trace:
                import copy
                result.update(last_trace=safe_trace(entry['last_trace']),last_failure=copy.deepcopy(entry['last_failure']),
                              last_discarded_trace=safe_trace(entry.get('last_discarded_trace',{})))
            return result

    def statistics(self):
        with self.condition:
            now=time.monotonic()
            pending=[e for e in self.entries.values() if (e['target']['enabled'] or e['manual']) and not e['active'] and e['due']<=now]
            return {'workers_configured':len(self.threads),'workers_alive':sum(t.is_alive() for t in self.threads),
                    'inflight':len(self.inflight),'queued_due':len(pending),
                    'maximum_dispatch_lag_seconds':round(max([now-e['due'] for e in pending],default=0),2),
                    'checks_started':self.checks_started,'checks_finished':self.checks_finished,'checks_failed':self.checks_failed,
                    'status_http_requests':dict(self.status_requests),
                    'responses_discarded':self.responses_discarded,'last_finished_at':self.last_finished_at,
                    'manual_verification':{'active':self.verification_owner is not None,'inflight_metadata':sum(self.public_inflight.values())},
                    'public_access':{key:{'shared':s['shared'],'reason_code':s['reason'],
                        'retry_seconds':round(max(0,s['until']-now)),
                        'blocked_targets':sum(w['until']>now for w in s['witnesses'].values()),
                        'probe_inflight':s['probe'],'skipped_requests':s['skipped']}
                        for key,s in self.public_limits.items()}}

    def bind_public_client(self,client,target):
        """Reuse this scheduler's condition and budget, independent of Auth.

        Two distinct verified anchors establish a shared endpoint restriction;
        unresolved additions honor it but cannot fabricate that evidence.
        """
        if getattr(client,'session_kind',None)!='guest':return
        anchor=str(target.get('anchor_id') or '')
        verified=bool(re.fullmatch(r'[1-9]\d{0,23}',anchor))
        actor='anchor:'+anchor if verified else 'entry:'+str(target['id'])
        owner=getattr(client,'verification_id',None)
        client.access_before=lambda endpoint:self._public_before(endpoint,actor,owner)
        def result(endpoint,outcome,retry):
            if outcome=='finished':
                with self.condition:
                    key=(endpoint,actor,owner);count=self.public_inflight.get(key,0)
                    if count<=1:self.public_inflight.pop(key,None)
                    else:self.public_inflight[key]=count-1
                    self.condition.notify_all()
            scope=self._public_result(endpoint,actor,verified,outcome,retry)
            observer=getattr(client,'guest_access_result',None)
            if observer and outcome!='finished' and scope:
                observer(endpoint,outcome,retry,scope=scope,actor=actor,generation=getattr(client,'guest_generation',None))
        client.access_result=result

    def reserve_verification(self,owner):
        with self.condition:
            if self.verification_owner not in {None,owner}:raise RuntimeError('另一次游客核验仍在进行')
            self.verification_owner=owner;self.condition.notify_all()

    def release_verification(self,owner):
        with self.condition:
            if self.verification_owner==owner:self.verification_owner=None
            self.condition.notify_all()

    def verification_delay(self,owner,target,endpoint=None):
        """Reservation changes priority only; existing cooldowns stay intact."""
        with self.condition:
            if self.stopped:raise RuntimeError('程序正在退出')
            if self.verification_owner!=owner:raise RuntimeError('游客核验已取消')
            now=time.monotonic();wait=0.;blocked=None
            for key,scope in self.public_limits.items():
                if endpoint is not None and endpoint!=key:continue
                if endpoint is None and key not in ROOM_ENDPOINTS:continue
                # A share alias may not yet have a verified anchor. Human
                # verification waits for all known endpoint restrictions.
                until=max([scope['until'] if scope['shared'] else 0,*[w['until'] for w in scope['witnesses'].values()]])
                delay=max(0,until-now,self.interval if scope['probe'] else 0)
                if delay>wait:wait,blocked=delay,key
            if any(key[2]!=owner and (endpoint is None or key[0]==endpoint) for key in self.public_inflight):wait=max(1,wait)
            return wait,blocked

    def _public_before(self,endpoint,actor,owner=None):
        if endpoint not in PUBLIC_ENDPOINTS:return
        with self.condition:
            if self.verification_owner is not None and owner!=self.verification_owner:
                if endpoint in self.public_limits:self.public_limits[endpoint]['skipped']+=1
                raise GuestAccessDeferred(self.interval,'manual_verification')
            scope=self.public_limits.get(endpoint)
            if scope:
                now=time.monotonic();witness=scope['witnesses'].get(actor,{})
                until=max(scope['until'] if scope['shared'] else 0,witness.get('until',0))
                if until>now or scope['probe']:
                    scope['skipped']+=1
                    raise GuestAccessDeferred(max(self.interval,until-now))
                if scope['shared']:scope.update(probe=True,probe_actor=actor)
            key=(endpoint,actor,owner);self.public_inflight[key]=self.public_inflight.get(key,0)+1

    def _public_result(self,endpoint,actor,verified,outcome,retry):
        if endpoint not in PUBLIC_ENDPOINTS:return
        event=None;audience=None
        with self.condition:
            now=time.monotonic();scope=self.public_limits.get(endpoint)
            if outcome=='ok':
                if not scope:return 'shared' if endpoint in SHARED_ENDPOINTS else 'room'
                if scope['shared'] and scope.get('probe_actor')!=actor:return None
                was_shared=scope['shared']
                was_restricted=was_shared or actor in scope['witnesses']
                scope['witnesses'].pop(actor,None)
                if was_shared:
                    scope['witnesses']={key:w for key,w in scope['witnesses'].items() if w['until']>now}
                scope.update(shared=False,until=0,probe=False,probe_actor=None,cooldown=60)
                audience='shared' if was_shared or endpoint in SHARED_ENDPOINTS else 'room'
                if was_restricted:event={'outcome':'success','reason_code':'public_access_recovered'}
            elif outcome=='finished':
                if scope and scope['probe'] and scope.get('probe_actor')==actor:
                    scope.update(probe=False,until=now+scope['cooldown'])
            else:
                scope=self.public_limits.setdefault(endpoint,{'witnesses':{},'shared':False,'until':0,
                    'probe':False,'probe_actor':None,'cooldown':60,'reason':None,'skipped':0})
                witnesses=scope['witnesses']
                # Keep bounded endpoint-local evidence, never URLs or cookies.
                for key in list(witnesses):
                    if now-witnesses[key]['at']>120 and witnesses[key]['until']<=now:del witnesses[key]
                if actor not in witnesses and len(witnesses)>=128:
                    del witnesses[min(witnesses,key=lambda key:witnesses[key]['at'])]
                wait=max(60,retry)
                witnesses[actor]={'at':now,'until':now+wait,'verified':verified,'reason':outcome}
                if endpoint in SHARED_ENDPOINTS or scope['shared'] or sum(w['verified'] and w['reason']==outcome for w in witnesses.values())>=2:
                    wait=max(wait,min(120,scope['cooldown']*2) if scope['shared'] else 60)
                    scope.update(shared=True,until=max(scope['until'],now+wait,*[w['until'] for w in witnesses.values()]),cooldown=wait,probe=False,probe_actor=None)
                scope['reason']=outcome
                audience='shared' if scope['shared'] else 'room'
                event={'outcome':'waiting','reason_code':outcome,'retry_seconds':wait}
            self.condition.notify_all()
        if event:self._emit(phase='public_access',endpoint=endpoint,session_kind='guest',**event)
        return audience

    def _emit(self,**event):
        if self.event_sink:
            try:self.event_sink(**event)
            except Exception:logging.getLogger(__name__).warning('Safe diagnostic event could not be recorded')

    @staticmethod
    def _resolve_failure(entry,now):
        if entry['last_failure'] and entry['last_failure'].get('active',True):
            entry['last_failure'].update(active=False,recovered_at=now)

    def live_room(self, identifier):
        with self.condition:
            entry=self.entries.get(identifier)
            if entry and (not entry['check'].get('error_code') or entry['check'].get('confirmed_http_source')=='account'
                          or entry['check'].get('confirmed_source')=='account_status') and entry['stream_status']=='live' and entry['room'] and entry['stream_status_at'] and 0<=time.time()-entry['stream_status_at']<=60:
                return dict(entry['room'])
        return None

    def target_token(self,identifier):
        with self.condition:
            entry=self.entries.get(identifier)
            return entry if entry and entry['target']['enabled'] else None

    def accept_account_status(self,identifier,room,token,observed_at=None):
        """Share a newly validated account fact, never a guessed or late target."""
        with self.condition:
            entry=self.entries.get(identifier)
            if (not entry or token is None or entry is not token or not entry['target']['enabled']
                or room.get('status') not in {2,4}
                or not re.fullmatch(r'[1-9]\d{0,23}',str(room.get('room_id','')))
                or str(room.get('anchor_id'))!=str(entry['target']['anchor_id'])
                or str(room.get('web_rid'))!=str(entry['target']['web_rid'])):return False
            now=time.time();status='live' if room['status']==2 else 'offline'
            at=now if observed_at is None else observed_at
            if not 0<=now-at<=60 or at<(entry['stream_status_at'] or 0):return False
            entry.update(version=entry['version']+1,room=dict(room),stream_status=status,stream_status_at=at,
                last_confirmed_status=status,failures=0,due=time.monotonic()+self.interval)
            entry['check'].update(checked_at=at,source='account_status',confirmed_source='account_status',error_code=None,
                confirmed_http_source='account',http_source='account',next_check_at=now+self.interval,
                rate_limited_until=None,deferred_reason=None,account_evidence_reused=False)
            self._resolve_failure(entry,now);self.condition.notify_all()
            snapshot=self.snapshot(identifier)
        self.changed(identifier,snapshot,dict(room))
        return True

    def guest_recovered(self,target,room,at):
        """Publish this actual guest fact and reschedule; never clear restrictions."""
        changed=None
        target_evidence=self.evidence(target.get('id'))
        with self.condition:
            entry=self.entries.get(target.get('id'))
            if (entry and not target_evidence and entry['target']['enabled'] and str(entry['target']['anchor_id'])==str(room.get('anchor_id'))
                and str(entry['target']['web_rid'])==str(room.get('web_rid')) and room.get('status') in {2,4}
                and at>=(entry['stream_status_at'] or 0)
                and not (entry['check'].get('confirmed_source') in {'account_status','connection'}
                         and time.time()-(entry['stream_status_at'] or 0)<=60)):
                status='live' if room['status']==2 else 'offline'
                entry.update(version=entry['version']+1,room=dict(room),stream_status=status,stream_status_at=at,last_confirmed_status=status,failures=0)
                entry['check'].update(checked_at=at,source='guest_verification',confirmed_source='guest_verification',error_code=None)
                self._resolve_failure(entry,at);changed=(target['id'],self.snapshot(target['id']),dict(room))
            now=time.monotonic()
            for e in self.entries.values():
                if (e['target']['enabled'] and e['last_failure'] and e['last_failure'].get('active')
                        and (e['check'].get('deferred_reason')=='manual_verification'
                             or e['check'].get('error_code') in {'guest_verification_required','guest_access_limited'})):
                    # Endpoint gates retain actual restrictions on the new generation.
                    limited=e['check'].get('rate_limited_until') or 0
                    if e['check'].get('deferred_reason')=='manual_verification' or limited<=time.time():
                        e['due']=min(e['due'],now)
            self.condition.notify_all()
        if changed:self.changed(*changed)

    def request(self, identifier):
        now=time.monotonic()
        with self.condition:
            entry=self.entries.get(identifier)
            if not entry:raise ValueError('主播不存在，请刷新列表')
            if (entry['check'].get('rate_limited_until') or 0)>time.time():
                return {'queued':False,'retry_after':max(1,round(entry['check']['rate_limited_until']-time.time()))}
            if entry['active'] or entry['manual']:return {'queued':True,'already_checking':True}
            if entry['last_manual'] is not None and now-entry['last_manual']<10:return {'queued':False,'retry_after':max(1,round(10-now+entry['last_manual']))}
            entry.update(manual=True,last_manual=now,due=now)
            self.condition.notify_all()
        return {'queued':True}

    def take(self):
        now=time.monotonic()
        if now<self.next_dispatch:return None
        ready=[(k,e) for k,e in self.entries.items() if not e['active'] and k not in self.inflight and
               (e['target']['enabled'] or e['manual']) and e['due']<=now]
        if not ready:return None
        identifier,entry=min(ready,key=lambda pair:pair[1]['due'])
        self.inflight.add(identifier)
        self.checks_started+=1
        entry.update(active=True,manual=False)
        entry['check'].update(checking=True,last_attempt_at=time.time(),check_started_at=time.time(),dispatch_lag_seconds=round(max(0,now-entry['due']),2))
        self.next_dispatch=now+self.spacing
        return identifier,entry,entry['version'],dict(entry['target'])

    def wait_seconds(self):
        # A fixed polling sleep rounds the .3 s dispatch spacing upward for
        # large lists. Sleep until an actual due time; completions and edits
        # still wake the same condition immediately.
        due=[e['due'] for key,e in self.entries.items() if not e['active'] and key not in self.inflight and
             (e['target']['enabled'] or e['manual'])]
        if not due:return None
        return max(.001,max(self.next_dispatch,min(due))-time.monotonic())

    def check(self, job):
        identifier,entry,version,target=job
        started=time.monotonic();client=None;room=None;error_code=None;failure_type=None;source=None;delay=self.interval;limited_until=None;reused_account=False;deferred_reason=None
        http_selection=None;http_source=None;observed_at=None;raw_trace={}
        try:
            fresh=self.evidence(identifier)
            if fresh:
                room=fresh;source='messages';observed_at=fresh.get('_packet_at')
            else:
                with self.condition:
                    if (entry['check'].get('confirmed_source')=='account_status' and entry['stream_status_at']
                        and 0<=time.time()-entry['stream_status_at']<=60 and entry['room']):
                        room=dict(entry['room']);source='account_status';reused_account=True
                if not room:
                    # A live-to-offline transition gets a second opinion. Stable
                    # offline rooms use identity-bound JSON on the 15 s cadence.
                    last_page=entry['page_checked_at']
                    confirm=(entry['last_confirmed_status']!='offline' or last_page is None
                             or started-last_page>=OFFLINE_PAGE_INTERVAL)
                    http_selection=self.http_data.selection() if self.http_data else None
                    http_source=http_selection.source if http_selection else 'guest'
                    if http_source=='account':
                        result=self.http_data.account_room(http_selection,'status',target['url'],target,confirm_offline=confirm)
                        room,observed_at,raw_trace=result.room,result.at,result.trace
                    else:
                        client=getattr(self.local,'client',None)
                        if client is None:
                            client=self.local.client=(self.client_factory or GuestDouyinClient)()
                        client.cancelled=lambda:self.stopped
                        self.bind_public_client(client,target)
                        client.confirm_offline_page=confirm
                        room=client.detect_live_status(target)
                        raw_trace=client.resolution
                        observed_at=time.time()
                        if self.http_data:self.http_data.outcome('guest','status',at=observed_at)
                    source=raw_trace.get('source')
        except Exception as error:
            raw_trace=getattr(error,'http_trace',None) or (getattr(client,'resolution',{}) if client else {})
            if self.http_data and http_source=='guest':self.http_data.outcome('guest','status',error=error)
            failure_type=safe_error_type(type(error).__name__)
            error_code=getattr(error,'code',None) or type(error).__name__
            delay=min(120,self.interval*2**min(entry['failures']+1,3))
            if error_code in {'offline_unconfirmed','room_status_unknown','room_response_empty'}:delay=self.interval
            if isinstance(error,GuestAccessDeferred):
                delay=max(self.interval,error.retry_seconds);limited_until=time.time()+delay;deferred_reason=error.wait_reason
            if isinstance(error,AccountHTTPDeferred):
                delay=max(self.interval,error.retry_seconds)
                if error.restriction:limited_until=time.time()+delay;deferred_reason=error.restriction
                else:deferred_reason=error.code
            if isinstance(error,requests.HTTPError) and error.response is not None:error_code=f'http_{error.response.status_code}'
            if isinstance(error,requests.HTTPError) and error.response is not None and error.response.status_code==429:
                from .message_api import retry_seconds
                delay=max(delay,retry_seconds(error.response.headers.get('Retry-After')))
                limited_until=time.time()+delay;error_code='http_rate_limited'
        # A newly received live message wins over a concurrent stale HTTP result.
        fresh=self.evidence(identifier)
        if fresh:
            room=fresh;source='messages';error_code=None;failure_type=None;delay=self.interval;reused_account=False
            http_selection=None;http_source=None;observed_at=fresh.get('_packet_at');limited_until=None;deferred_reason=None
        trace=safe_trace(raw_trace)
        elapsed_ms=round((time.monotonic()-started)*1000,1)
        if trace:trace['total_elapsed_ms']=elapsed_ms
        snapshot=None;discarded=False
        with self.condition:
            self.checks_finished+=1;self.last_finished_at=time.time()
            for request in trace.get('requests',[]):
                endpoint=request.get('endpoint')
                if endpoint in ROOM_ENDPOINTS:self.status_requests[endpoint]+=1
            self.inflight.discard(identifier)
            current=self.entries.get(identifier)
            if current is entry:entry['active']=False;entry['check']['checking']=False
            if self.stopped:return
            invalid_selection=(http_selection is not None and not self.http_data.current(http_selection,require_ready=not error_code))
            if current is not entry or entry['version']!=version or invalid_selection:
                discarded=True;self.responses_discarded+=1
                if current is entry:
                    entry['last_discarded_trace']=trace
                    if invalid_selection:entry['due']=max(entry['due'],time.monotonic()+self.spacing)
            else:
                now=time.time()
                if any(step.get('endpoint')=='fixed_room' for step in trace.get('requests',[])):
                    entry['page_checked_at']=started
                entry['last_trace']=trace
                entry['check'].update(source=source,error_code=error_code,last_attempt_at=now,rate_limited_until=limited_until,elapsed_ms=elapsed_ms,
                    deferred_reason=deferred_reason,account_evidence_reused=reused_account,http_source=http_source)
                if error_code:
                    self.checks_failed+=1
                    entry['last_failure']={'at':now,'error_type':failure_type,'reason_code':safe_reason(error_code),'trace':trace,'active':True}
                if room and room.get('status') in {2,4}:
                    status='live' if room['status']==2 else 'offline'
                    entry.update(room=dict(room),stream_status=status,last_confirmed_status=status,failures=0)
                    if not reused_account:
                        confirmed_at=observed_at if observed_at is not None else now
                        entry.update(stream_status_at=confirmed_at)
                        entry['check'].update(checked_at=confirmed_at,confirmed_source=source,confirmed_http_source=http_source)
                        self._resolve_failure(entry,now)
                    entry['check']['account_evidence_reused']=reused_account
                else:
                    reusable=((error_code in TRANSIENT_STATUS_ERRORS or deferred_reason=='manual_verification'
                              or entry['check'].get('confirmed_source')=='account_status' or http_source=='account') and entry['stream_status'] in {'live','offline'} and
                              entry['stream_status_at'] is not None and 0<=now-entry['stream_status_at']<=60)
                    if not reusable:entry['stream_status']='unknown'
                    entry['failures']=0 if error_code in {'offline_unconfirmed','room_status_unknown'} else entry['failures']+1
                entry['due']=max(started+self.interval,time.monotonic()+self.spacing) if not error_code else time.monotonic()+delay
                entry['check']['next_check_at']=now+max(0,entry['due']-time.monotonic())
                snapshot=self.snapshot(identifier)
            self.condition.notify_all()
        self._emit(streamer_id=identifier,phase='status_check',outcome='discarded' if discarded else 'unknown' if error_code else snapshot['stream_status'],
                   reason_code='stale_response' if discarded else safe_reason(error_code),error_type=failure_type,
                   source=source,room_id=str(room['room_id']) if room else None,trace=trace,elapsed_ms=elapsed_ms,
                   retry_seconds=delay if error_code else None,
                   using_last_confirmation=False if discarded else snapshot['status_check']['using_last_confirmation'])
        if not discarded:self.changed(identifier,snapshot,dict(room) if room else None)

    def run(self):
        try:
            while True:
                with self.condition:
                    if self.stopped:return
                    job=self.take()
                    if not job:self.condition.wait(self.wait_seconds());continue
                try:self.check(job)
                except Exception:
                    logging.getLogger(__name__).exception('Live status task failed')
                    with self.condition:
                        self.inflight.discard(job[0]);job[1]['active']=False;job[1]['check']['checking']=False
                        job[1]['due']=time.monotonic()+self.interval
                        self.condition.notify_all()
        finally:
            client=getattr(self.local,'client',None)
            if client:client.close()

    def stop(self):
        with self.condition:self.stopped=True;self.condition.notify_all()
        deadline=time.monotonic()+30
        for thread in self.threads:
            if thread.ident and thread is not threading.current_thread():thread.join(max(0,deadline-time.monotonic()))
        client=getattr(self.local,'client',None)
        if client:client.close()
