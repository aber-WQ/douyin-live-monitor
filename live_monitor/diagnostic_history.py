"""Bounded, schema-filtered diagnostics. Never retain URLs, headers or bodies."""
from collections import deque
from datetime import datetime,timedelta,timezone
import hashlib,json,logging,math,os,re,threading,time,uuid

PREFIX='DIAG_EVENT '
REASONS={'room_metadata_unavailable','room_identity_mismatch','room_verification_required','offline_unconfirmed',
         'room_status_unknown','room_changed_during_preparation','viewer_identity_unavailable','login_required',
         'http_rate_limited','unknown','none','packet_idle','consumer_failure','ack_error','server_control',
         'heartbeat_error','socket_error','stop_requested','remote_close','normal_down'}
REASONS.update({'stale_response','user_paused','user_removed','collection_changed','authentication_changed'})
REASONS.update({'message_decode_failed','message_parse_failed','message_storage_failed'})
REASONS.add('room_response_empty')
REASONS.add('gift_recovery_requested')
REASONS.update({'guest_verification_required','guest_access_limited','room_interface_error','public_access_recovered'})
REASONS.update({'account_http_unavailable','account_http_busy','account_http_limited','http_source_changed','anchor_profile_unavailable'})
PHASES={'status_check','room_metadata','message_initialization','message_connection','collection_retry','lifecycle','update_upload','update_validation'}
PHASES.update({'message_decode','message_parse','message_storage'})
PHASES.update({'anchor_add','public_access'})
PHASES.update({'guest_verification','gift_status_check'})
STAGES={'status_api','status_signature','status_page','room_page','canonical_room_page','room_enter','room_signature','viewer_identity','ready'}
STAGES.update({'rank_query','auth_check','anchor_profile'})
PUBLIC_ENDPOINTS={'fixed_room','share','reflow','room_enter','home','rank_full','rank_hour','rank_top','anchor_profile'}
SOURCES={'messages','connection','control','room_enter','room_enter_offline','room_page','room_page_offline','confirmed_offline','live_status','guest_ws','guest_home'}
SOURCES.add('account_status')
SOURCES.update({'guest_verification','anchor_add'})
REASONS.update({'public_message_failed','public_task_failed'})

def member(value,allowed):return isinstance(value,str) and value in allowed


def number(value,minimum=0,maximum=10**15):
    return value if type(value) in {int,float} and minimum<=value<=maximum and math.isfinite(value) else None


def reason(value):
    if member(value,REASONS):return value
    if isinstance(value,str) and re.fullmatch(r'http_[1-5]\d{2}',value):return value
    return 'unknown' if value else None


def error_type(value):
    known={'ValueError','TypeError','RuntimeError','OSError','PermissionError','FileNotFoundError','TimeoutError',
           'ReadTimeout','ConnectTimeout','ConnectionError','HTTPError','JSONDecodeError','RoomResolutionError',
           'MessageAPIError','WebSocketException','WebSocketConnectionClosedException','WebSocketTimeoutException',
           'WebSocketBadStatusException','BrowserVerificationRequired','CalledProcessError','TimeoutExpired','Error',
           'OperationalError','DatabaseError','IntegrityError','ProgrammingError','EOFError','BadGzipFile','DecodeError',
           'InvalidStatus','ConnectionClosedError','ConnectionClosedOK','ConcurrencyError'}
    known.update({'GuestAccessDeferred','AccountHTTPDeferred'})
    return value if member(value,known) else 'Error' if value else None


def safe_trace(value):
    if not isinstance(value,dict):return {}
    result={}
    if member(value.get('stage'),STAGES):result['stage']=value['stage']
    if member(value.get('source'),SOURCES):result['source']=value['source']
    for field in ['http_requests','http_status','room_status','primary_room_status','started_at','signature_ms','total_elapsed_ms','retry_seconds','local_wait_seconds']:
        n=number(value.get(field))
        if n is not None:result[field]=n
    if isinstance(value.get('trace_id'),str) and re.fullmatch(r'[0-9a-f]{12}',value['trace_id']):result['trace_id']=value['trace_id']
    if type(value.get('has_viewer')) is bool:result['has_viewer']=value['has_viewer']
    for field in ['primary_identity_verified','primary_status_explicit']:
        if type(value.get(field)) is bool:result[field]=value[field]
    if member(value.get('session_kind'),{'guest','account'}):result['session_kind']=value['session_kind']
    if member(value.get('deferred_endpoint'),PUBLIC_ENDPOINTS):result['deferred_endpoint']=value['deferred_endpoint']
    if member(value.get('deferred_reason'),{'shared_backoff','manual_verification','probe_busy'}):result['deferred_reason']=value['deferred_reason']
    if value.get('primary_error'):result['primary_error']=error_type(value.get('primary_error'))
    if value.get('primary_reason'):result['primary_reason']=reason(value.get('primary_reason'))
    if value.get('secondary_error'):result['secondary_error']=error_type(value.get('secondary_error'))
    if value.get('secondary_reason'):result['secondary_reason']=reason(value.get('secondary_reason'))
    steps=[]
    for step in value.get('requests',[])[:10] if isinstance(value.get('requests'),list) else []:
        if not isinstance(step,dict):continue
        row={}
        if member(step.get('stage'),STAGES):row['stage']=step['stage']
        if member(step.get('host'),{'live.douyin.com','v.douyin.com','webcast.amemv.com','creator.douyin.com','other_douyin'}):row['host']=step['host']
        if member(step.get('endpoint'),PUBLIC_ENDPOINTS|{'other'}):row['endpoint']=step['endpoint']
        if member(step.get('body_kind'),{'json','html','empty','other'}):row['body_kind']=step['body_kind']
        if member(step.get('parse'),{'ok','empty_body','invalid_json','metadata_missing','verification_page','identity_mismatch','status_unknown'}):row['parse']=step['parse']
        for field in ['http_status','body_bytes','elapsed_ms','platform_status_code','cookie_updates']:
            n=number(step.get(field))
            if n is not None:row[field]=n
        if type(step.get('challenge_cookie_received')) is bool:row['challenge_cookie_received']=step['challenge_cookie_received']
        if step.get('error_type'):row['error_type']=error_type(step['error_type'])
        steps.append(row)
    if 'requests' in value:result['requests']=steps
    return result


def safe_event(event):
    if not isinstance(event,dict) or not member(event.get('phase'),PHASES):return None
    out={'phase':event['phase']}
    if member(event.get('outcome'),{'started','live','offline','unknown','success','failed','waiting','closed','discarded'}):out['outcome']=event['outcome']
    else:return None
    for field in ['at','last_at','elapsed_ms','retry_seconds','auth_generation','attempt','repeat_count','http_status','close_code','errno','winerror','sqlite_code']:
        n=number(event.get(field))
        if n is not None:out[field]=n
    for field in ['streamer_id','runtime_id']:
        value=event.get(field)
        if isinstance(value,str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',value):out[field]=value
    if event.get('error_type'):out['error_type']=error_type(event['error_type'])
    if event.get('reason_code'):out['reason_code']=reason(event['reason_code'])
    if type(event.get('using_last_confirmation')) is bool:out['using_last_confirmation']=event['using_last_confirmation']
    if type(event.get('automatic')) is bool:out['automatic']=event['automatic']
    if member(event.get('source'),SOURCES):out['source']=event['source']
    if member(event.get('method'),{'WebcastGiftMessage','WebcastControlMessage','WebcastRoomUserSeqMessage','frame','other'}):out['method']=event['method']
    if member(event.get('auth_state'),{'missing','expired','valid','unknown','checking','logging_in'}):out['auth_state']=event['auth_state']
    if member(event.get('session_kind'),{'guest','account'}):out['session_kind']=event['session_kind']
    if member(event.get('endpoint'),PUBLIC_ENDPOINTS):out['endpoint']=event['endpoint']
    for field in ['room_id','previous_room_id']:
        value=event.get(field)
        if isinstance(value,str) and re.fullmatch(r'\d{1,24}',value):out[field]=value
    if event.get('trace'):out['trace']=safe_trace(event['trace'])
    return out


class DiagnosticHistory:
    def __init__(self,directory):
        from pathlib import Path
        self.directory=Path(directory).resolve();self.lock=threading.RLock()
        self.runtime_id=uuid.uuid4().hex;self.started_at=time.time();self.started_monotonic=time.monotonic()
        self.events=deque(maxlen=200);self.last_logged={}
        self.sink_errors=0
        self.logger=logging.getLogger(__name__)
        self._load()

    def _load(self):
        folder=self.directory/'logs'
        if not folder.is_dir():return
        cutoff=(datetime.now(timezone(timedelta(hours=8))).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=6)).timestamp()
        files=sorted(folder.glob('monitor.log.*'))[-6:]+[folder/'monitor.log']
        for path in files:
            if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):continue
            try:
                with path.open('rb') as stream:
                    start=max(0,path.stat().st_size-128*1024);stream.seek(start);block=stream.read(128*1024)
                lines=block.splitlines()[1:] if start else block.splitlines()
                for line in lines:
                    raw=line.partition(PREFIX.encode())[2]
                    if not raw:continue
                    try:event=safe_event(json.loads(raw))
                    except (ValueError,TypeError):continue
                    if event and cutoff<=event.get('last_at',event.get('at',0))<=time.time()+5:self.events.append(event)
            except OSError:continue

    def record(self,**values):
        now=time.time();event=safe_event({**values,'at':now,'last_at':now,'runtime_id':self.runtime_id,'repeat_count':1})
        if not event:return
        def event_key(e):
            trace=e.get('trace',{})
            request_results=tuple(tuple(step.get(k) for k in ['stage','endpoint','http_status','parse','error_type','cookie_updates','challenge_cookie_received'])
                                  for step in trace.get('requests',[]))
            return (e.get('streamer_id'),e['phase'],e['outcome'],e.get('reason_code'),e.get('room_id'),e.get('source'),
                    e.get('error_type'),e.get('method'),e.get('sqlite_code'),e.get('http_status'),e.get('close_code'),
                    e.get('auth_state'),e.get('auth_generation'),e.get('previous_room_id'),e.get('using_last_confirmation'),e.get('automatic'),e.get('session_kind'),e.get('endpoint'),
                    trace.get('stage'),trace.get('primary_error'),trace.get('primary_reason'),request_results)
        key=event_key(event)
        with self.lock:
            previous=next((e for e in reversed(self.events) if e.get('streamer_id')==event.get('streamer_id') and e['phase']==event['phase'] and e.get('runtime_id')==self.runtime_id),None)
            if previous and event_key(previous)==key and now-previous['last_at']<60:
                previous.update(last_at=now,repeat_count=previous.get('repeat_count',1)+1)
                if 'trace' in event:previous['trace']=event['trace']
                for field in ['elapsed_ms','retry_seconds']:
                    if field in event:previous[field]=event[field]
                if now-self.last_logged.get(key,0)<60:return
                event={**event,'at':previous['at'],'repeat_count':previous['repeat_count']}
            else:self.events.append(event)
            # Bound rate-limit bookkeeping as well as the event ring.
            if len(self.last_logged)>400:self.last_logged={}
            self.last_logged[key]=now
            try:self.logger.info('%s%s',PREFIX,json.dumps(event,ensure_ascii=True,separators=(',',':')))
            except Exception:self.sink_errors+=1

    def recent(self,identifier=None,limit=30):
        with self.lock:
            rows=[dict(e) for e in self.events if identifier is None or e.get('streamer_id')==identifier][-min(200,limit):]
            return json.loads(json.dumps(rows))

    def context(self):
        from . import __version__
        import sys
        return {'instance_id':self.runtime_id,'pid':os.getpid(),'started_at':self.started_at,
                'uptime_seconds':round(time.monotonic()-self.started_monotonic,1),'backend_version':__version__,
                'diagnostic_sink_errors':self.sink_errors,
                'frozen':bool(getattr(sys,'frozen',False)),
                'data_id':hashlib.sha256(str(self.directory).encode()).hexdigest()[:16]}
