"""Per-room WebSocket collectors and low-frequency public rank polling."""

import hashlib
import logging
import json
import sqlite3
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass


from .auth import AuthManager
from .guest_access import GuestAccess
from .database import gift_rejection
from .diagnostics import RoomDiagnostics
from .capacity import CollectionCapacity
from .scheduling import PeriodicTask
from .operations import TaskHealth, Shutdown
from .sampling import sample_monitor
from .message_api import MessageSocket,consume_messages,restriction_delay
from .gift_recovery import recovery_due,recovery_status
from .live_status import LiveStatusWatcher, status_from_packet
from .diagnostic_history import DiagnosticHistory,safe_trace,error_type as safe_error_type,reason as safe_reason
from .collection_control import CollectionControl
from .public_monitor import OBSERVED_INTERACTIONS, ROOM_SIGNALS, PublicMonitor, PublicRoom
from .valuation import valuation_settings, normalize_valuation
from .reporting import day_key
from .hourly_metrics import HourlyMetrics,fields as hourly_fields
from .http_data import HTTPData, error_code as http_error_code
from .rank_history import RankHistory
from . import leaderboards
from .sources import (AccountHTTPDeferred, DouyinClient, GuestDouyinClient, GuestAccessDeferred, RoomResolutionError,
                      normalize_url)
from .gift_wire import AccountingGiftMessage as GiftMessage,standard_metadata,gift_profile_events


log = logging.getLogger(__name__)




class RoomWorker:
    def __init__(self, manager, streamer):
        self.manager = manager
        self.streamer = streamer
        self.stop_event = threading.Event()
        self.reconnect = threading.Event()
        self.ws = None
        self.diagnostics = RoomDiagnostics()
        self.last_diagnostic_log = 0
        self.transport = 'message_ws'
        self.message_socket=None
        self.public_feed=None
        self.message_statistics={}
        self.message_checkpoint={}
        self.message_checkpoint_key=None
        self.room_resolution={}
        self.collection_attempts=0;self.last_failure=None
        self.last_message_failure=None
        self.lock = threading.RLock()
        previous = manager.db.latest(streamer["id"]) or {}
        self.state = {**streamer, "status": "checking", "status_text": "正在读取直播间", "room_id": previous.get("room_id"),
                      "popularity": previous.get("popularity"), "supporters": previous.get("supporters"), "supporters_display": previous.get("supporters_display"),
                      "online": previous.get("online"), "hour_start": previous.get("hour_start"), "online_delta": None, "popularity_delta": None,
                      "supporters_delta": None, "rank": None, "monitor_since": None, "online_at": None, "popularity_at": None,
                      "stream_status":"unknown", "stream_status_at":None, "gift_at": None, "gift_delta": None, "title": "", "gap_since": previous.get("at"), "last_error": None,
                      "failure_stage":None,"last_error_code":None}
        self.thread=None
        self.lease_owner=None;self.retry_at=0.;self.failures=0
        factory = getattr(type(manager), 'recovery_budget_for', None)
        self.recovery_budget = (factory(manager, streamer) if callable(factory)
                                else {'attempts': [], 'last_request_at': 0, 'created_at': time.time()})
        self.gift_recovery_attempts = self.recovery_budget['attempts']

    def start(self,lease_owner):
        if self.thread and self.thread.is_alive():raise RuntimeError('旧礼物连接尚未退出')
        self.lease_owner=lease_owner;self.stop_event=threading.Event();self.reconnect=threading.Event()
        self.thread=threading.Thread(target=self.run,daemon=True,name=f"gift-{self.streamer['web_rid']}")
        self.thread.start()

    def update(self, **values):
        with self.lock:
            old_status=self.state.get('status')
            self.state.update(values)
        callback=getattr(self.manager,'state_changed',None)
        if callback and old_status!=self.state.get('status'):callback(self)

    def record_diagnostic(self,phase,outcome,**fields):
        callback=getattr(self.manager,'record_diagnostic',None)
        if callback:
            try:callback(streamer_id=self.streamer['id'],phase=phase,outcome=outcome,**fields)
            except Exception:log.warning('Collection diagnostic event could not be recorded')

    def record_failure(self,error,stage,client):
        trace=safe_trace(getattr(client,'resolution',{})) if client else {}
        failure={'at':time.time(),'phase':stage,'error_type':safe_error_type(type(error).__name__),
                 'reason_code':safe_reason(getattr(error,'code',None)),'trace':trace}
        self.last_failure=failure
        self.record_diagnostic(stage,'failed',error_type=failure['error_type'],reason_code=failure['reason_code'],trace=trace,
                               room_id=str(self.state['room_id']) if self.state.get('room_id') else None,
                               attempt=getattr(self,'collection_attempts',0))

    def record_message_failure(self,error,phase,method='frame'):
        method=method if method in {'WebcastGiftMessage','WebcastControlMessage','WebcastRoomUserSeqMessage','frame'} else 'other'
        failure={'at':time.time(),'phase':phase,'method':method,'error_type':safe_error_type(type(error).__name__)}
        code=getattr(error,'sqlite_errorcode',None)
        if type(code) is int:failure['sqlite_code']=code
        previous=getattr(self,'last_message_failure',None)
        self.last_message_failure=failure
        key=(phase,method,failure['error_type'],failure.get('sqlite_code'))
        old_key=(previous['phase'],previous['method'],previous['error_type'],previous.get('sqlite_code')) if previous else None
        if key!=old_key or time.time()-getattr(self,'last_message_failure_log_at',0)>=60:
            self.last_message_failure_log_at=time.time()
            self.record_diagnostic(phase,'failed',method=method,error_type=failure['error_type'],sqlite_code=failure.get('sqlite_code'),
                reason_code=phase+'_failed',room_id=str(self.state['room_id']) if self.state.get('room_id') else None)

    def sampling_view(self):
        with self.lock:row=dict(self.state)
        self.apply_status_view(row)
        if row.get('online_at') and time.time()-row['online_at']>60:row['online_stale']=True
        if row.get('hour_start')!=int(time.time()//3600)*3600:row.update(popularity=None,supporters=None)
        return row

    def view(self,gift_view=None):
        with self.lock:
            state = dict(self.state)
        self.apply_status_view(state)
        if not state.get('online_at') or state.get('status') in {'waiting_capacity','waiting_login'}:
            state.update(online=None,online_delta=None)
        if state.get("hour_start") != int(time.time() // 3600) * 3600:
            for field in ["popularity", "supporters", "popularity_delta", "supporters_delta"]:
                state[field] = None
            state.update(popularity_display="", supporters_display="")
        if state.get("online_at") and time.time() - state["online_at"] > 60:
            state.update(online_delta=None, online_stale=True)
        state.update(gift_view if gift_view is not None else self.manager.db.today_gift_views([state['id']])[state['id']])
        state['diagnostics'] = self.diagnostics.snapshot(compact=True)
        state['gift_activity']=self.diagnostics.gift_activity(day_key(time.time()),state.get('gift_scope','anchor'))
        if state.get('stream_status_at') and time.time()-state['stream_status_at']>60 and state.get('status')!='live':state['stream_status']='unknown'
        state['transport'] = self.transport
        state['message_api'] = self.message_socket.statistics() if self.message_socket else dict(self.message_statistics)
        if self.transport == 'message_ws':
            state['gift_recovery'] = self.gift_recovery_view()
        return state

    def gift_recovery_view(self):
        policy = recovery_status(self.diagnostics.snapshot(), getattr(self, 'gift_recovery_attempts', []), time.time())
        if self.stop_event.is_set() or self.state.get('status') != 'live':
            policy['state'] = 'inactive'
        elif self.reconnect.is_set():
            policy['state'] = 'reconnecting'
        return {**policy, **self.diagnostics.recovery_snapshot()}

    def apply_status_view(self, state):
        watcher=getattr(self.manager,'live_status',None)
        if watcher:state.update(watcher.snapshot(self.streamer['id']))
        packet=self.diagnostics.snapshot().get('last_packet_at') if hasattr(self,'diagnostics') else None
        if self.state.get('status')=='live' and self.state.get('stream_status')=='live':
            status_from_packet(state,packet)

    def adopt_room(self, room):
        metadata={'nickname':room['nickname'],'avatar':room.get('avatar',''),'anchor_id':room['anchor_id']}
        if any(self.streamer.get(k)!=v for k,v in metadata.items()) or (room.get('url') and self.streamer.get('url')!=room['url']):
            self.manager.db.update_streamer(self.streamer['id'],room)
        self.streamer={**self.streamer,**metadata}
        if room.get('url') and str(room.get('web_rid'))==str(self.streamer['web_rid']):
            self.streamer={**self.streamer,'url':room['url']}
        changed=self.state.get('room_id')!=room['room_id']
        self.update(nickname=room['nickname'],avatar=room.get('avatar',''),anchor_id=room['anchor_id'],
                    title=room.get('title',''),room_id=room['room_id'])
        if changed:
            self.update(online=None,online_delta=None,online_at=None,popularity=None,popularity_delta=None,
                supporters=None,supporters_delta=None,popularity_display='',supporters_display='',gift_at=None,gift_delta=None,gap_since=None)

    def close(self):
        self.stop_event.set()
        watcher=getattr(self.manager,'live_status',None)
        if watcher:watcher.wake()
        self.reconnect.set()
        if self.ws:
            self.ws.close()

    def release_capacity(self):
        gate=getattr(self.manager,'capacity',None)
        if gate is not None:gate.release(self.streamer['id'],getattr(self,'lease_owner',self))

    def renew_session(self):
        self.message_checkpoint={}
        self.message_checkpoint_key=None
        self.reconnect.set()
        if self.ws:
            self.ws.close()

    def run(self):
        """One leased login connection. Retry scheduling is shared, never a waiting room thread."""
        client=None;stage='room_metadata';capture_started=time.time();suspended=False;minimum_retry=0
        self.connection_started=None;self.update(status='connecting',status_text='礼物连接中')
        try:
            auth=self.manager.auth.status();self.connection_auth_generation=auth['generation']
            if auth['state'] in {'missing','expired','logging_in'}:return
            watcher=self.manager.live_status
            room=watcher.live_room(self.streamer['id'])
            if self.stop_event.is_set():return
            cookie,agent=self.manager.auth.credentials()
            if not cookie:return
            client=DouyinClient(cookie,agent);client.cancelled=self.stop_event.is_set
            http=getattr(self.manager,'http_data',None)
            if http:http.bind_account(client,'gift',self.streamer,generation=auth['generation'])
            token=None;cached=None
            if not room:
                stage='gift_status_check';token=watcher.target_token(self.streamer['id'])
                if token is None:return
                self.record_diagnostic(stage,'started',auth_generation=auth['generation'],session_kind='account')
                selected=http.selection() if http else None
                cached=(http.cached_room(selected,self.streamer['url'],self.streamer['anchor_id'],True)
                        if selected and selected.source=='account' else None)
                room=cached.room if cached else client.detect_live_status(dict(self.streamer))
                if cached:client.resolution=cached.trace
                if self.stop_event.is_set() or self.manager.auth.status()['generation']!=auth['generation']:return
                if room.get('status') not in {2,4}:raise RoomResolutionError('room_status_unknown')
                if str(room.get('anchor_id'))!=str(self.streamer['anchor_id']) or str(room.get('web_rid'))!=str(self.streamer['web_rid']):
                    raise RoomResolutionError('room_identity_mismatch')
                self.record_diagnostic(stage,'live' if room.get('status')==2 else 'offline',
                    auth_generation=auth['generation'],session_kind='account',trace=client.resolution,source='account_status')
                if room.get('status')==4:
                    if cached:watcher.accept_account_status(self.streamer['id'],room,token,observed_at=cached.at)
                    else:watcher.accept_account_status(self.streamer['id'],room,token)
                    self.update(status='offline',status_text='未开播',last_error=None,last_error_code=None,failure_stage=None)
                    return
            stage='room_metadata'
            self.collection_attempts+=1
            self.record_diagnostic(stage,'started',attempt=self.collection_attempts,auth_generation=auth['generation'])
            room=client.prepare_live_room(room);self.adopt_room(room)
            if self.stop_event.is_set() or self.manager.auth.status()['generation']!=auth['generation']:return
            public=getattr(self.manager,'public',None)
            if public:
                suspended=True
                public.suspend(self.streamer['id'],self.stop_event,self.streamer['anchor_id'])
            if self.stop_event.is_set() or self.manager.auth.status()['generation']!=auth['generation']:return
            if token is not None:
                accepted=(watcher.accept_account_status(self.streamer['id'],room,token,observed_at=cached.at)
                          if cached else watcher.accept_account_status(self.streamer['id'],room,token))
                if not accepted:return
            since=max(self.manager.db.open_session(self.streamer['id'],room['room_id'],capture_started),self.streamer.get('gift_started_at') or 0)
            self.update(monitor_since=since,last_error=None,last_error_code=None,failure_stage=None)
            key=(room['room_id'],auth['generation'],self.streamer.get('gift_started_at'))
            if self.message_checkpoint_key!=key:self.message_checkpoint={};self.message_checkpoint_key=key
            self.reconnect.clear();stage='message_connection'
            self.message_socket=MessageSocket(self,client,room,since,self.message_checkpoint)
            self.message_socket.run()
            if not self.stop_event.is_set() and self.state.get('status')!='offline':
                self.failures+=1
                self.update(status='reconnecting',status_text='礼物重连中',failure_stage=stage)
        except Exception as error:
            if not self.stop_event.is_set():
                minimum_retry=max(restriction_delay(error),getattr(error,'retry_seconds',0))
                self.record_failure(error,stage,client);self.failures+=1
                self.update(status='reconnecting',status_text='礼物重连中',last_error=type(error).__name__,
                    failure_stage=stage,last_error_code=getattr(error,'code',None))
        finally:
            try:
                if client:self.room_resolution=safe_trace(getattr(client,'resolution',{}))
                if self.message_socket:
                    self.message_statistics=self.message_socket.statistics()
                    minimum_retry=max(minimum_retry,getattr(self.message_socket,'close_details',{}).get('retry_after_seconds',0))
            except Exception:log.warning('Final collection diagnostics could not be recorded')
            finally:
                if self.public_feed:
                    public_row,feed_room,connection=self.public_feed
                    public_row.break_traffic(feed_room,source='gift_ws',connection=connection)
                    self.public_feed=None
                self.message_socket=None
            if client:
                try:client.close()
                except Exception:log.warning('Message HTTP session cleanup failed')
            # The platform socket has returned and HTTP resources are closed
            # before either ownership or the public counterpart is released.
            self.release_capacity()
            if suspended:self.manager.public.resume(self.streamer['id'])
            if self.connection_started is not None and time.monotonic()-self.connection_started>=60:self.failures=min(1,self.failures)
            self.retry_at=time.monotonic()+max(minimum_retry,min(120,5*2**min(max(0,self.failures-1),5))) if self.failures else 0.
            if not self.stop_event.is_set() and self.state.get('status')!='offline':
                self.record_diagnostic('collection_retry','waiting',retry_seconds=max(0,round(self.retry_at-time.monotonic())),attempt=self.collection_attempts)


    def opened(self):
        if self.stop_event.is_set():return
        public=getattr(self.manager,'public',None)
        public_row=public.row(self.streamer['id']) if public else None
        self.connection_started = time.monotonic()
        self.diagnostics.opened()
        watcher=getattr(self.manager,'live_status',None)
        if watcher:
            with self.lock:row=dict(self.state)
            room={'room_id':row['room_id'],'web_rid':self.streamer['web_rid'],
                'url':self.streamer['url'],'anchor_id':row['anchor_id'],'nickname':row['nickname'],
                'avatar':row.get('avatar',''),'title':row.get('title',''),'status':2}
            watcher.confirm_live(self.streamer['id'],room)
            if public_row and self.message_socket:
                if public_row.session_open_room != room['room_id']:
                    public_row.adopt_room(room)
                public_row.break_traffic(room['room_id'],opening=True,source='gift_ws',connection=self.message_socket)
                self.public_feed=(public_row,room['room_id'],self.message_socket)
        self.update(status='live',status_text='消息连接已建立',stream_status='live',stream_status_at=time.time(),last_error=None,last_error_code=None,failure_stage=None)
        self.record_diagnostic('message_connection','success',room_id=str(self.state['room_id']) if self.state.get('room_id') else None,
                               attempt=getattr(self,'collection_attempts',0))

    def consume(self, payload, room, since, acknowledge=None):
        # Offline frame replay has no physical peer or trusted frame clock.
        peer = getattr(self,'message_socket',None)
        response=consume_messages(self,payload,room,since,acknowledge,
            clock=getattr(peer,'feed_clock',None))
        if response and response.messages_list and not self.stop_event.is_set():
            public=getattr(self.manager,'public',None)
            row=public.row(self.streamer['id']) if public else None
            if row:row.observe_packet(room['room_id'],time.time(),'gift_ws')
        return response

    def log_diagnostics(self, error=None):
        now = time.time()
        if now-self.last_diagnostic_log >= 30:
            self.last_diagnostic_log = now
            log.info('Room %s transport=%s diagnostics=%s error_type=%s',self.streamer['web_rid'],self.transport,
                     json.dumps(self.diagnostics.snapshot(),ensure_ascii=True),error or '-')


    def process(self, event, room, since):
        if self.stop_event.is_set():
            return
        with self.lock:
            if self.state.get('room_id') and self.state['room_id']!=room['room_id']:return
        if hasattr(self.manager,'pk'):
            # The gift ledger's "since" survives reconnects. PK ordering needs
            # this socket's actual opening time, independent of that baseline.
            peer = getattr(self, 'message_socket', None)
            opened_at = self.diagnostics.connected_at if peer is not None else None
            self.manager.pk.consume(self.streamer, event, room, opened_at or since,
                                    getattr(peer, 'feed_clock', None))
        if event.method in ROOM_SIGNALS:
            public=getattr(self.manager,'public',None)
            row=public.row(self.streamer['id']) if public else None
            if not row or self.reconnect.is_set():
                return
            if row.room_signal(event,room,'gift_ws',self.message_socket) and event.method == 'WebcastControlMessage':
                self.record_diagnostic('lifecycle','offline',reason_code='normal_down',room_id=str(room['room_id']))
                self.update(status='offline',status_text='已下播',stream_status='offline',stream_status_at=time.time())
                if self.ws:self.ws.close()
        elif event.method in OBSERVED_INTERACTIONS:
            if hasattr(self.manager,'public'):
                public=self.manager.public.row(self.streamer['id'])
                if public and not self.reconnect.is_set():public.interaction(event,room,'gift_ws',self.message_socket)
        elif event.method == "WebcastGiftMessage":
            guard=getattr(self.manager,'settings_lock',None)
            waiting=time.perf_counter()
            with guard if guard is not None else nullcontext():
                self.diagnostics.timing('gift_settings_wait_ms',(time.perf_counter()-waiting)*1000)
                if self.stop_event.is_set() or not self.streamer.get('gift_enabled',True):return
                auth=getattr(self.manager,'auth',None)
                if auth:
                    current=auth.status()
                    if current['state'] in {'missing','expired'} or current.get('generation')!=getattr(self,'connection_auth_generation',current.get('generation')):return
                self.store_gift(event,room,since)
        elif event.method == 'WebcastLightGiftMessage':
            self.diagnostics.observe_light(event.payload,room)

    def store_gift(self,event,room,since):
            parsing=time.perf_counter()
            gift = GiftMessage().parse(event.payload)
            self.diagnostics.timing('gift_parse_ms',(time.perf_counter()-parsing)*1000)
            self.diagnostics.gift_observed('standard',standard_metadata(gift,room))
            with self.lock:
                scope = self.state.get('gift_scope','anchor')
            reason = gift_rejection(gift,room['room_id'],since,room['anchor_id'],scope)
            if reason:
                self.diagnostics.reject(reason)
                self.diagnostics.gift_outcome('filtered_'+reason,gift.gift_id or gift.gift.id)
                return
            payload_id = event.msg_id or gift.common.msg_id or hashlib.sha256(event.payload).hexdigest()
            storing=time.perf_counter()
            delta = self.manager.db.gift(self.streamer["id"], room["room_id"], gift, payload_id, since, room["anchor_id"],scope,self.streamer.get('gift_started_at'),project=True)
            self.diagnostics.timing('gift_store_ms',(time.perf_counter()-storing)*1000)
            pack = self.manager.db.last_gift_pack()
            if pack:
                self.diagnostics.gift_pack(gift.gift_id or gift.gift.id, *pack)
            if delta:
                signals=getattr(self.manager,"signals",None)
                if signals and gift.gift.is_set("diamond_count"):
                    signals.gift(self.streamer["id"],room["room_id"],delta*gift.gift.diamond_count)
                self.diagnostics.stored_gift(delta,gift.gift_id or gift.gift.id,gift.gift.name,
                    self.manager.db.last_gift_allocation_day(),day_key(time.time()),scope)
                board=getattr(self.manager,'profile_board',None)
                if board and board.enabled.get(self.streamer['id']) == str(self.streamer['anchor_id']):
                    native_id=event.msg_id or gift.common.msg_id
                    board.observe(self.streamer,room['room_id'],native_id,
                                  time.time(),events=gift_profile_events(gift))
                self.update(gift_at=time.time(), gift_delta={"name": gift.gift.name, "quantity": delta})
            else:
                reason=self.manager.db.last_gift_error()
                self.diagnostics.reject(reason if isinstance(reason,str) else 'duplicate_or_unchanged_combo')
                self.diagnostics.gift_outcome('rejected_or_unchanged',gift.gift_id or gift.gift.id)


@dataclass(slots=True)
class ViewCache:
    completed_at: float = 0
    view: dict | None = None

    def reusable(self, now):
        # A clock rollback or crossing an hour (including Beijing midnight)
        # must not extend a previous hour's board or previous day's gifts.
        return (self.view is not None and 0 <= now - self.completed_at < 1
                and now // 3600 == self.view['server_time'] // 3600)


class Monitor:
    @property
    def cache_at(self):
        return self._view_cache.completed_at

    @cache_at.setter
    def cache_at(self, stamp):
        # Collectors invalidate from several lock domains. Replace the slot
        # instead of locking them against a potentially slow page read.
        self._view_cache = ViewCache(stamp)

    def __init__(self, db):
        self.db = db
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.operations = TaskHealth()
        self.workers = {}
        self.retiring = []
        self.settings_lock = threading.RLock()
        self.recovery_budgets = {}
        self._collection_control = CollectionControl(self, RoomWorker)
        self.diagnostic_history=DiagnosticHistory(db.directory)
        self.capacity = CollectionCapacity(self.db.setting('collection',{}).get('max_rooms',5))
        self.auth = AuthManager(db.directory, self.auth_changed)
        self.auth_generation = self.auth.status()['generation']
        selected_source=self.db.setting('rank_source','guest')
        self.rank_source=selected_source if selected_source in ('guest','account') else 'guest'
        self.http_data=HTTPData(self.auth,self.rank_source,self.stop_event,
                                save_fan_club=db.save_fan_club_snapshot)
        self.auth.http_data=self.http_data
        self.guests=GuestAccess(db.directory,self.guest_changed,self.record_diagnostic)
        self.guests.http_data=self.http_data
        self.live_status=LiveStatusWatcher(self.live_status_changed,self.live_evidence,event_sink=self.record_diagnostic,
                                           client_factory=lambda:self.guest_client('status'),http_data=self.http_data)
        self.guests.bind_client=self.live_status.bind_public_client
        self.guests.coordinator=self.live_status
        self.boards = {"popularity": [], "top100": [], "updated_at": None, "error": None, "hour_start": None}
        self.hour_metrics=HourlyMetrics()
        self.rank_history=RankHistory(db)
        self.full = {"values": {}, "hour_start": None, "fetched_at": None}
        self.last_cleanup = None
        self.cache_at = 0
        self.workbench_data = ({},{})
        self.view_lock = threading.Lock()
        from .pk_monitor import PKMonitor
        self.pk_listeners=set()
        self.pk=PKMonitor(db,self.pk_changed)
        from .chat_board import ChatBoard
        from .entry_board import EntryBoard
        from .profile_board import ProfileBoard
        from .watch_signals import WatchSignals
        self.signals=WatchSignals(db)
        self.chat_board=ChatBoard(db)
        self.chat_board.signals=self.signals
        self.entry_board=EntryBoard(db)
        self.entry_board.signals=self.signals
        self.profile_board=ProfileBoard(db)
        self.profile_board.signals=self.signals
        self.profile_board.sync_enabled(self.entry_board.enabled)
        self.public=PublicMonitor(self)
        self.sync_live_status();self.public.start()
        members=[r['id'] for r in self.db.streamers() if r['enabled'] and r.get('gift_enabled')]
        self.db.start_capture_runtime(members)
        self.control.start_enabled()
        self.live_status.start()
        self.tasks=[PeriodicTask('gift-dispatch',1,self.control.reconcile,self.stop_event),
                    PeriodicTask('local-samples',10,self.sample,self.stop_event),
                    PeriodicTask('login-verifier',120,self.auth.verify,self.stop_event),
                    PeriodicTask('retention-maintenance',300,self.maintenance,self.stop_event)]
        for task in self.tasks:task.start()
        self.rank_wake=threading.Event()
        self.thread = threading.Thread(target=self.poll, daemon=True, name="rank-poller")
        self.thread.start()

    def pk_changed(self,critical=False):
        self.cache_at=0
        if critical:
            for callback in tuple(self.pk_listeners):callback()

    def auth_changed(self):
        snapshot = self.auth.status()
        if getattr(self,'http_data',None):
            self.http_data.wake()
            if hasattr(self,'live_status'):self.live_status.http_available()
        if getattr(self,'rank_source','guest')=='account' and hasattr(self,'rank_wake'):
            self.rank_wake.set()
        self.record_diagnostic(phase='lifecycle',outcome='success' if snapshot['state']=='valid' else 'failed' if snapshot['state'] in {'missing','expired'} else 'unknown',
                               reason_code='authentication_changed',auth_state=snapshot['state'],auth_generation=snapshot['generation'])
        with self.lock:
            self.cache_at = 0
            generation = snapshot['generation']
            if getattr(self, 'auth_generation', None) == generation:
                return
            self.auth_generation = generation
            workers = list(self.workers.values())
        for worker in workers:
            worker.renew_session()
            worker.close()
            worker.retry_at=0.;worker.failures=0
        # Guest tasks and evidence have no account generation.
        self.control.reconcile()

    def guest_client(self,role='public_message'):
        guests=getattr(self,'guests',None)
        client=guests.client() if guests else GuestDouyinClient()
        watcher=getattr(self,'live_status',None)
        if watcher:watcher.bind_public_client(client,{'id':'shared-guest'})
        if getattr(self,'http_data',None):self.http_data.bind_guest(client,role)
        return client

    def guest_changed(self):
        self.cache_at=0
        if self.guests.recovered_room:
            self.live_status.guest_recovered(self.guests.target,self.guests.recovered_room,self.guests.verified_at)
            if hasattr(self,'rank_wake'):self.rank_wake.set()
            if hasattr(self,'public'):self.public.guest_recovered()
        else:self.live_status.wake()

    def select_rank_source(self, source):
        with self.settings_lock,self.lock:
            changed=source!=self.rank_source
            if changed:
                self.db.set_setting('rank_source',source)
                self.rank_source=source
                self.http_data.select(source)
                self.cache_at=0
                self.rank_wake.set()
        if changed:self.live_status.http_available(selected_source=source)
        return {'source':source}

    def begin_guest_verification(self,text=''):
        rows=self.db.streamers()
        url=normalize_url(text) if text.strip() else getattr(self,'guest_target_hint',None)
        if not url and rows:url=rows[0]['url']
        if not url:raise ValueError('请填写要核验的抖音直播间链接；无需添加监控或登录账号')
        existing=next((r for r in rows if r['url']==url),None)
        target=existing or {'id':'guest-'+hashlib.sha256(url.encode()).hexdigest()[:16],'url':url}
        return self.guests.begin(target)

    def record_diagnostic(self,**event):
        history=getattr(self,'diagnostic_history',None)
        if history:
            try:history.record(**event)
            except Exception:log.warning('Safe diagnostic event could not be recorded')

    @property
    def control(self):
        # Laziness supports the small isolated adapters used by regression tests.
        if not hasattr(self, '_collection_control'):
            self._collection_control = CollectionControl(self, RoomWorker)
        return self._collection_control

    def live_evidence(self, identifier):
        with self.lock:worker=self.workers.get(identifier)
        if not worker or worker.stop_event.is_set():
            return self.public.evidence(identifier) if hasattr(self,'public') else None
        with worker.lock:row=dict(worker.state)
        packet=worker.diagnostics.snapshot().get('last_packet_at')
        socket=getattr(worker,'message_socket',None)
        current_socket=bool(socket and not socket.done.is_set() and 0<=time.monotonic()-socket.last_packet<=60)
        fresh_packet=bool(packet and 0<=time.time()-packet<=30)
        if row.get('status')!='live' or not (current_socket or fresh_packet):
            return self.public.evidence(identifier) if hasattr(self,'public') else None
        return {'room_id':row['room_id'],'web_rid':worker.streamer['web_rid'],'url':worker.streamer['url'],
                'anchor_id':row['anchor_id'],'nickname':row['nickname'],'avatar':row.get('avatar',''),
                'title':row.get('title',''),'status':2,
                '_packet_at':packet if fresh_packet else time.time()-(time.monotonic()-socket.last_packet)}

    def live_status_changed(self, identifier, snapshot, room):
        if snapshot['stream_status']=='offline' and hasattr(self,'pk'):self.pk.interrupt(identifier)
        if hasattr(self,'public'):self.public.changed(identifier,snapshot,room)
        with self.lock:
            worker=self.workers.get(identifier);self.cache_at=0
        if not worker or worker.stop_event.is_set():
            self.control.reconcile();return
        worker.update(**snapshot)
        if room and room.get('status')==2:
            if worker.state.get('room_id') and worker.state['room_id']!=room['room_id']:
                # Invalidate the old consumer before changing the scene it owns.
                worker.close();worker.retry_at=0
            elif worker.state.get('status')!='live':worker.adopt_room(room)
        if snapshot['stream_status']=='offline':
            worker.reconnect.set()
            if worker.ws:worker.ws.close()
            self.db.end_session(room['room_id'] if room else worker.state.get('room_id'))
        self.control.reconcile()

    def sync_live_status(self):
        watcher=getattr(self,'live_status',None)
        if watcher:
            aliases=self.control.aliases
            watcher.sync([{**s,'enabled':False} if s['id'] in aliases else s for s in self.db.streamers()])
            if hasattr(self,'public'):self.public.sync([s for s in self.db.streamers() if s['id'] not in aliases])
            if hasattr(self,'pk'):
                for s in self.db.streamers():
                    if not s['enabled']:self.pk.interrupt(s['id'])

    def check_live_status(self, identifier):
        watcher=getattr(self,'live_status',None)
        if not watcher:raise RuntimeError('开播检测尚未启动')
        result=watcher.request(identifier)
        with self.lock:self.cache_at=0
        return result

    def recovery_budget_for(self, streamer):
        """Logical anchor protection outlives gift workers and login/lease changes."""
        with self.settings_lock:
            budgets = self.__dict__.setdefault('recovery_budgets', {})
            anchor = str(streamer.get('anchor_id') or '')
            key = 'anchor:' + anchor if anchor and anchor != '0' else 'entry:' + str(streamer['id'])
            return budgets.setdefault(key, {'attempts': [], 'last_request_at': 0, 'created_at': time.time()})

    def reconnect_gifts(self,identifier,automatic=False):
        with self.settings_lock:
            with self.lock:worker=self.workers.get(identifier)
            if not worker or worker.transport!='message_ws' or worker.state.get('status')!='live':raise ValueError('当前没有可重连的轻量消息连接')
            now=time.time()
            budget = self.recovery_budget_for(getattr(worker, 'streamer', {'id': identifier}))
            attempts = budget['attempts']
            attempts[:] = [stamp for stamp in attempts if 0 <= now-stamp < 1800]
            pending = getattr(worker, 'reconnect', None)
            if pending is not None and pending.is_set() or now-budget['last_request_at']<10:
                raise ValueError('正在恢复消息连接，请稍后再试')
            if automatic and not recovery_due(worker.diagnostics.snapshot(), attempts, now):
                raise ValueError('自动恢复尚在观察、冷却或次数保护期')
            budget['last_request_at'] = now
            if automatic:
                attempts.append(now)
            worker.last_gift_recovery=now
            worker.diagnostics.recovery_requested(automatic)
            worker.record_diagnostic('lifecycle','started',reason_code='gift_recovery_requested',automatic=automatic)
            active_socket=getattr(worker,'message_socket',None)
            if active_socket:active_socket.finish_reason='gift_recovery_requested'
            worker.renew_session()
            self.cache_at=0
        return {'ok':True,'automatic':automatic}

    def begin_login(self, new_profile=False):
        if self.auth.login_thread and self.auth.login_thread.is_alive():
            return self.auth.begin_login()
        if new_profile:
            return self.auth.begin_login(new_profile=True)
        with self.lock:
            pending = next((w.streamer['url'] for w in self.workers.values()
                            if w.state.get('last_error_code') == 'room_verification_required'),None)
        if not pending:
            streamers=self.db.streamers()
            preferred=next((s for s in streamers if s['enabled']),streamers[0] if streamers else None)
            pending=preferred['url'] if preferred else None
        return self.auth.begin_login(normalize_url(pending) if pending else 'https://live.douyin.com/')

    def logout(self):
        result=self.auth.logout();self.cache_at=0
        return result

    def add(self, text):
        http=getattr(self,'http_data',None)
        selection=http.selection() if http else None
        mode=selection.source if selection else 'guest'
        client=None;trace={}
        url=normalize_url(text)
        if mode=='guest':self.guest_target_hint=url
        if http:
            with self.settings_lock:
                for saved in self.db.streamers():
                    if not saved['enabled'] or saved['url']!=url:continue
                    fresh=self.live_evidence(saved['id'])
                    if fresh and str(fresh['anchor_id'])==str(saved['anchor_id']):
                        self.record_diagnostic(phase='anchor_add',outcome='success',streamer_id=saved['id'],
                                               source='messages',trace={'http_requests':0})
                        return saved['id']
        identity={'id':'add-'+hashlib.sha256(url.encode()).hexdigest()[:16]}
        started=time.monotonic()
        try:
            if mode=='account':
                result=http.account_room(selection,'add',url)
                room,observed_at,trace=result.room,result.at,result.trace
            else:
                client=self.guest_client()
                if http:http.bind_guest(client,'add')
                self.live_status.bind_public_client(client,identity)
                room=client.public_room(text)
                trace=client.resolution;observed_at=time.time()
                if http:http.outcome('guest','add',at=observed_at)
        except Exception as error:
            if http and mode=='guest':http.outcome('guest','add',error=error)
            self.record_diagnostic(phase='anchor_add',outcome='failed',session_kind=mode,
                reason_code=http_error_code(error),error_type=type(error).__name__,
                trace=getattr(error,'http_trace',None) or (client.resolution if client else {}),
                elapsed_ms=round((time.monotonic()-started)*1000,1))
            raise
        finally:
            if client:client.close()
        with self.settings_lock:
            if self.stop_event.is_set():raise RuntimeError('程序正在退出')
            if selection is not None and not http.current(selection):raise AccountHTTPDeferred('http_source_changed')
            identifier = self.db.add_streamer(room)
            saved = next(row for row in self.db.streamers() if row['id'] == identifier)
            with self.lock:
                worker = self.workers.get(identifier)
                if worker:
                    if worker.state.get('room_id') and worker.state['room_id']!=room['room_id']:worker.close()
                    worker.streamer = saved
            if worker:worker.update(**{key:saved[key] for key in ['web_rid','url','nickname','avatar']})
            self.control.refresh_aliases()
            self.sync_live_status()
            self.live_status.confirm_discovery(identifier,room,observed_at,mode)
            self.control.start_enabled()
            self.cache_at = 0
        self.record_diagnostic(phase='anchor_add',outcome='success',session_kind=mode,streamer_id=identifier,
            source=trace.get('source'),trace=trace,elapsed_ms=round((time.monotonic()-started)*1000,1))
        return identifier


    def set_gift_scope(self, identifier, scope):
        self.db.set_gift_scope(identifier,scope)
        with self.lock:
            worker = self.workers.get(identifier)
            if worker:
                worker.update(gift_scope=scope)
            self.cache_at = 0

    def set_gift_enabled(self,identifier,enabled):
        return self.control.set_gift_enabled(identifier,enabled)

    def collection_settings(self):
        return self.control.snapshot()

    def configure_collection(self, max_rooms):
        return self.control.configure(max_rooms)

    def configure_valuation(self, values):
        values = normalize_valuation(values)
        self.db.set_setting('valuation', values)
        self.cache_at = 0
        return values

    def reorder(self, identifiers):
        self.db.reorder_streamers(identifiers)
        with self.lock:self.cache_at=0

    def diagnostics_report(self):
        with self.lock:
            workers = dict(self.workers)
        rooms = []
        streamers=self.db.streamers()
        history=getattr(self,'diagnostic_history',None)
        identities={}
        for streamer in streamers:
            if streamer.get('anchor_id') and streamer['anchor_id']!='0':identities.setdefault(streamer['anchor_id'],[]).append(streamer)
            worker = workers.get(streamer['id'])
            public=self.public.row(streamer['id']) if hasattr(self,'public') else None
            normal=public.view() if public else self.control.missing_status(streamer)
            gift_status,gift_text=self.control.gift_status(streamer)
            rooms.append({'nickname':streamer['nickname'],'enabled':bool(streamer['enabled']),
                'gift_enabled':bool(streamer.get('gift_enabled')),'gift_status':gift_status,'gift_status_text':gift_text,
                'normal_status':normal.get('status'),'normal_source':normal.get('normal_source'),
                'public_counters':public.diagnostics.snapshot() if public else None,
                'public_error_type':normal.get('last_error'),'public_error_code':normal.get('last_error_code'),
                'gift_scope':streamer.get('gift_scope','anchor'),
                'status':worker.state.get('status') if worker else normal.get('status'),
                'last_error_type':worker.state.get('last_error') if worker else None,
                'last_error_code':worker.state.get('last_error_code') if worker else None,
                'failure_stage':worker.state.get('failure_stage') if worker else None,
                'room_resolution':safe_trace(getattr(worker,'room_resolution',{})) if worker else None,
                'collection_attempts':getattr(worker,'collection_attempts',0) if worker else 0,
                'last_collection_failure':getattr(worker,'last_failure',None) if worker else None,
                'last_message_failure':getattr(worker,'last_message_failure',None) if worker else None,
                'recent_events':history.recent(streamer['id'],20) if history else [],
                'live_detection':self.live_status.snapshot(streamer['id'],include_trace=True) if getattr(self,'live_status',None) else None,
                'expected_room_id':normal.get('room_id') or (worker.state.get('room_id') if worker else None),
                'message_api':(worker.message_socket.statistics() if worker.message_socket else dict(worker.message_statistics)) if worker else None,
                'counters':worker.diagnostics.snapshot() if worker else None,
                'gift_recovery':worker.gift_recovery_view() if worker and worker.transport == 'message_ws' else None})
        from . import __version__
        auth=self.auth.status()
        from .paths import web_directory
        import json
        web=web_directory()
        try:build=json.loads((web/'build-info.json').read_text('utf-8')) if web else {}
        except (OSError,ValueError):build={}
        with self.lock:metric_statistics=self.metric_cache().statistics()
        return {'version':__version__,'diagnostic_schema_version':2,'captured_at':time.time(),'auth_state':auth['state'],
                'authentication':{k:auth.get(k) for k in ['state','generation','last_checked','has_saved_session']},
                'runtime':{**(history.context() if history else {}),'web_build_version':build.get('version'),'web_build_valid':build.get('version')==__version__},
                'status_scheduler':self.live_status.statistics() if getattr(self,'live_status',None) else None,
                'hourly_metrics':metric_statistics,
                'http_data': self.http_data.snapshot() if getattr(self,'http_data',None) else None,
                'guest_access':self.guests.status(include_trace=True) if getattr(self,'guests',None) else None,
                'duplicate_anchor_entries':[{'anchor_id':key,'streamer_ids':[s['id'] for s in rows],
                    'web_rids':[s['web_rid'] for s in rows],'enabled_count':sum(bool(s['enabled']) for s in rows)} for key,rows in identities.items() if len(rows)>1],
                'recent_events':history.recent(limit=100) if history else [],
                'rooms':rooms,'public_monitor':self.public.statistics() if hasattr(self,'public') else None,'pk':self.pk.statistics() if hasattr(self,'pk') else None,'collection':self.collection_settings(),
                'contains_cookies':False,'contains_message_bodies':False}

    def set_enabled(self, identifier, enabled):
        return self.control.set_enabled(identifier, enabled)

    def remove(self, identifier):
        self.set_enabled(identifier, False)
        if hasattr(self,'chat_board') and identifier in self.chat_board.enabled:
            self.chat_board.configure(identifier,False)
        if hasattr(self,'entry_board') and identifier in self.entry_board.enabled:
            self.entry_board.configure(identifier,False)
        if hasattr(self,'profile_board') and hasattr(self,'entry_board'):
            self.profile_board.sync_enabled(self.entry_board.enabled)
        self.db.remove_streamer(identifier)
        with self.settings_lock:
            self.control.refresh_aliases()
            self.control.start_enabled()
        self.sync_live_status()
        self.db.record_capture(identifier,None)
        self.cache_at = 0

    def state_changed(self, worker):
        if worker.stop_event.is_set() or not worker.streamer.get('gift_enabled',True):return
        row=worker.sampling_view()
        # Connecting is not recovery; keep an existing outage until opened().
        # First-time preparation alone is not counted as an interruption.
        if row.get('status')=='connecting':return
        if row.get('status')=='checking' and row.get('last_error')!='UnknownLiveStatus':return
        kinds={'reconnecting':'connection_error','checking':'state_unknown',
               'waiting_login':'login_required','waiting_capacity':'waiting_capacity'}
        self.control.capture(row['id'],kinds.get(row.get('status')),row.get('last_error_code') or row.get('last_error') or row.get('status_text',''))

    def sample(self):
        if not hasattr(self,'operations'):self.operations=TaskHealth()
        sample_monitor(self,self.operations.call)

    def flush_rank_history(self):
        history=getattr(self,'rank_history',None)
        if history:history.flush()

    def maintenance(self):
        self.last_cleanup=self.db.prune()
        if getattr(self,'rank_history',None):
            try:self.db.prune_rank_history()
            except sqlite3.Error:log.exception("Hourly rank history retention failed")
        if not self.stop_event.is_set():self.db.save_audience_donors(self.db.audience_closed_donors())
        for _ in range(8):
            if self.stop_event.is_set() or not self.db.compact_audience():break
        with self.settings_lock,self.lock:
            retained={id(w.recovery_budget) for w in [*self.workers.values(),*self.retiring]}
            for key,budget in list(self.recovery_budgets.items()):
                last=max([budget['created_at'],budget['last_request_at'],*budget['attempts']])
                if id(budget) not in retained and time.time()-last>=1800:
                    self.recovery_budgets.pop(key,None)

    def poll(self):
        return leaderboards.run(self,DouyinClient)

    def metric_cache(self):
        # Called under the existing Monitor lock, including old-test fixtures.
        if not hasattr(self,'hour_metrics'):self.hour_metrics=HourlyMetrics()
        return self.hour_metrics

    merge_metrics = leaderboards.merge_metrics

    update_boards = leaderboards.publish
    update_popularity = leaderboards.update_popularity

    def view(self):
        # Coalesce tabs/bootstrap/WS reads. Do not multiply large aggregate
        # queries or occupy both WAL readers with identical page snapshots.
        with self.lock:
            if not hasattr(self, 'view_lock'):
                self.view_lock = threading.Lock()
        with self.view_lock:
            return self._build_view()

    def _build_view(self):
        now = time.time()
        with self.lock:
            slot = self._view_cache
            if slot.reusable(now):
                return slot.view
            workers = dict(self.workers)
            boards = dict(self.boards)
            metrics=self.metric_cache().snapshot()
            followers,sessions=getattr(self,'workbench_data',({},{}))
        # Failed requests must not keep an exact board value looking fresh
        # after the same canonical value has expired in the monitor list.
        boards['popularity']=[dict(p) for p in boards.get('popularity',[])]
        boards['top100']=[dict(p) for p in boards.get('top100',[])]
        current_hour=int(now//3600)*3600
        for name,stamp in (('popularity','updated_at'),('top100','top100_updated_at')):
            latest=boards.get(stamp)
            board_hour=boards.get(name+'_hour_start')
            boards[name+'_historical']=board_hour is not None and board_hour!=current_hour
            boards[name+'_stale']=latest is not None and (boards[name+'_historical'] or now-latest>90)
            if boards[name+'_stale']:
                for entry in boards[name]:entry['rank_delta']=None
        for p in boards['popularity']:
            board_hour=boards.get('popularity_hour_start')
            accepted=hourly_fields(metrics,p['anchor_id'],p.get('room_id'),current_hour,now) if board_hour==current_hour else {}
            for metric,key,display in [('popularity','value','value_display'),('supporters','supporters','supporters_display')]:
                timestamp='popularity_value_at' if metric=='popularity' else 'supporters_at'
                if metric in accepted:
                    p[key]=accepted[metric]
                    p[key+'_approx']=accepted.get(metric+'_approx')
                    p[key+'_approx_at']=accepted.get(metric+'_approx_at')
                    p[key+'_at']=accepted.get(timestamp)
                    p[key+'_source']=accepted.get(metric+'_source')
                    p[key+'_delta']=accepted[metric+'_delta']
                    p[key+'_last']=accepted.get(metric+'_last_value');p[key+'_provider']=accepted.get(metric+'_provider')
                stale=boards['popularity_historical'] or accepted.get(metric+'_stale',boards['popularity_stale'])
                if stale:
                    if p.get(key) is not None:p[key+'_last']=p[key]
                    p[key]=None;p[key+'_delta']=None;p[display]=''
                p[key+'_stale']=stale
        ranked={p['rank']:p for p in boards['popularity'] if isinstance(p.get('rank'),int)}
        for p in boards['popularity']:
            for direction,offset in [('previous_gap',-1),('next_gap',1)]:
                neighbor=ranked.get(p.get('rank',0)+offset) if isinstance(p.get('rank'),int) else None
                if direction in p and neighbor:
                    p[direction]={**p[direction],**{key:p[key]-neighbor[key] if p[key] is not None and neighbor[key] is not None else None for key in ['value','supporters']}}
        shared_ranks={(p['anchor_id'],p.get('room_id')):p for p in boards['popularity']
                      if not boards['popularity_stale']}
        rows = []
        streamers=self.db.streamers()
        gift_views=self.db.today_gift_views([s['id'] for s in streamers],now)
        # Hold the same logical row references through selection and rendering.
        # An absent collector gets a historical label, never a fresh observation.
        public_rows = {s['id']: self.public.row(s['id']) for s in streamers} if hasattr(self, 'public') else {}
        inactive = [s['id'] for s in streamers if not public_rows.get(s['id']) and not workers.get(s['id'])]
        saved = self.db.latest_many(inactive) if inactive else {}
        for streamer in streamers:
            worker = workers.get(streamer["id"])
            public=public_rows.get(streamer['id'])
            if public:
                gift=worker.view(gift_views[streamer['id']]) if worker else gift_views[streamer['id']]
                # The normal row owns public freshness. Login/lease states are
                # exposed separately and cannot erase valid ordinary samples.
                row={**gift,**public.view(),**streamer}
                if (worker and not worker.stop_event.is_set() and gift.get('status')=='live'
                    and gift.get('stream_status')=='live' and gift.get('room_id')==row.get('room_id')):
                    row.update(normal_source='gift_ws',status='live',normal_status='live',status_text='直播中',
                               stream_status='live',stream_status_at=gift.get('stream_status_at'),status_check=gift.get('status_check',{}),
                               last_error=None,last_error_code=None,public_error_code=None)
            elif worker:
                row={**worker.view(gift_views[streamer['id']]),**streamer}
            else:
                latest = saved.get(streamer["id"], {})
                row = {**latest, **streamer, **self.control.missing_status(streamer), **gift_views[streamer['id']],"stream_status":"unknown"}
                row.update(last_sample={k:latest.get(k) for k in ['at','online','popularity','supporters']},
                    online=None,popularity=None,supporters=None,online_at=None,popularity_at=None,
                    online_delta=None,popularity_delta=None,supporters_delta=None,popularity_display='',supporters_display='')
                watcher=getattr(self,'live_status',None)
                if watcher:row.update(watcher.snapshot(streamer['id']))
            if streamer['enabled']:
                effective=hourly_fields(metrics,streamer.get('anchor_id'),row.get('room_id'),current_hour,now)
                if row.get('hour_start')!=current_hour:
                    row.update(popularity=None,supporters=None,popularity_display='',supporters_display='',
                               popularity_last_value=None,supporters_last_value=None,popularity_at=None,
                               supporters_approx=None,supporters_approx_at=None,popularity_approx=None,popularity_approx_at=None,
                               popularity_value_at=None,supporters_at=None,popularity_stale=False,supporters_stale=False)
                row.update(effective)
            shared=shared_ranks.get((str(streamer.get('anchor_id')),str(row.get('room_id'))))
            if shared and streamer['enabled']:
                row.update(rank=shared['rank'],popularity_display=shared['value_display'],supporters_display=shared['supporters_display'])
            row['gift_status'],row['gift_status_text']=self.control.gift_status(streamer)
            row['gift_error_type']=worker.state.get('last_error') if worker else None
            row['gift_error_code']=worker.state.get('last_error_code') if worker else None
            anchor,room=str(row.get('anchor_id')),str(row.get('room_id'))
            row['workbench_metrics']={**followers.get(anchor,{}),
                **(sessions.get((anchor,room),{}) if row.get('stream_status')=='live' else {})}
            if hasattr(self,'pk'):row['pk']=self.pk.snapshot(row,row.get('room_id'))
            if hasattr(self,'chat_board'):row.update(self.chat_board.flags(row))
            if hasattr(self,'entry_board'):row.update(self.entry_board.flags(row))
            if hasattr(self,'profile_board'):row.update(self.profile_board.flags(row))
            if getattr(self,'signals',None):row.update(self.signals.flags(row,now))
            rows.append(row)
        # Only accepted observations advance this clock, independent of service synchronization.
        marks = [getattr(self,'last_data_at',None)]
        for name,field in (('popularity','updated_at'),('top100','top100_updated_at')):
            if boards[name]:
                marks.append(boards.get(field))
        for row in rows:
            marks.extend(row.get(field) for field in (
                'online_at','popularity_value_at','popularity_approx_at','supporters_at','supporters_approx_at','session_likes_at','gift_at'))
            marks.append(row['workbench_metrics'].get('followers_at'))
            marks.append(((row.get('pk') or {}).get('current') or {}).get('updated_at'))
        self.last_data_at=max((at for at in marks if type(at) in (int,float) and 0<at<=now),default=None)
        result = {"streamers": rows, "boards": boards, 'monitor_groups':self.db.monitor_groups(streamers), "auth": self.auth.status(), 'guest_access':self.guests.status() if getattr(self,'guests',None) else None, "server_time": now, "last_data_at":self.last_data_at, "retention_days": 7, "retention_cutoff": self.last_cleanup,'collection':self.collection_settings(),'valuation':valuation_settings(self.db),'accounting':{'version':2,'legacy_through_day':self.db.setting('gift_accounting_legacy_through_day'),'unresolved_streamers':sum(bool(r.get('today_gifts',{}).get('review_reasons')) for r in rows)},'http_source':getattr(self,'rank_source','guest')}
        # In-flight invalidations have already detached this slot. Completing
        # a stale build cannot mask a newer PK boundary or a settings change.
        slot.view, slot.completed_at = result, time.time()
        return result

    def stop(self):
        from .signing import signer
        close=Shutdown()
        self.stop_event.set()
        http=getattr(self,'http_data',None)
        if http:close.step('http wake',http.wake)
        if hasattr(self,'rank_wake'):self.rank_wake.set()
        public=getattr(self,'public',None)
        if public:public.stopped=True
        guests=getattr(self,'guests',None)
        close.step('login cancel',self.auth.stop,wait=False)
        if guests:close.step('guest cancel',guests.stop,wait=False)
        with self.settings_lock,self.lock:
            workers=list(self.workers.values())+getattr(self,'retiring',[])
        for worker in workers:close.step('gift socket',worker.close)
        if getattr(self,'live_status',None):close.step('status',self.live_status.stop)
        for worker in workers:
            if worker.thread:close.join(worker.thread,20)
        close.join(self.thread,35)
        for task in getattr(self,'tasks',[]):close.join(task.thread,35)
        if public:close.step('public',public.stop)
        close.step('login',self.auth.stop)
        if guests:close.step('guest session',guests.stop)
        if http:close.step('http',http.close)
        if hasattr(self,'pk'):
            close.step('pk end',self.pk.interrupt)
            close.step('pk flush',self.pk.flush,now=time.time()+30)
        close.step('hour history',self.flush_rank_history)
        if hasattr(self,'chat_board'):close.step('chat board',self.chat_board.flush)
        if hasattr(self,'entry_board'):close.step('entry board',self.entry_board.flush)
        if hasattr(self,'profile_board'):close.step('profile board',self.profile_board.flush)
        close.step('gift minutes',self.db.commit_gift_minutes)
        close.step('signer',signer.close)
        now=time.time()
        rows=close.step('active list',self.db.streamers) or []
        for row in rows:close.step('close capture',self.db.record_capture,row['id'],None,at=now)
        if not close.errors:
            close.step('clean marker',self.db.capture_heartbeat,[r['id'] for r in rows if r['enabled'] and r.get('gift_enabled')],now=now,clean=True)
        close.finish()
