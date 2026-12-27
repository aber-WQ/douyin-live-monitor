"""Explicit human guest verification, with account-free lightweight continuation."""
import json
import math
import threading
import time
import uuid
from pathlib import Path

from .auth import protect
from .diagnostic_history import safe_trace
from .sources import GuestDouyinClient,USER_AGENT,normalize_url,RoomResolutionError
from .temporary_browser import interactive_browser,present_window

ACCOUNT_COOKIES={'sessionid','sessionid_ss','sid_tt','sid_guard','uid_tt','uid_tt_ss'}
ACTIVE_STATES={'waiting','waiting_backoff','checking','saving','resuming'}


def guest_cookies(cookies,now=None):
    now=time.time() if now is None else now
    if not isinstance(cookies,list) or len(cookies)>256:raise ValueError('游客资料格式无效')
    result=[]
    for cookie in cookies:
        if not isinstance(cookie,dict):raise ValueError('游客资料格式无效')
        domain=cookie.get('domain','')
        if not isinstance(domain,str) or not (domain.lstrip('.')=='douyin.com' or domain.endswith('.douyin.com')):continue
        name,value=cookie.get('name'),cookie.get('value')
        if not isinstance(name,str) or not isinstance(value,str) or not name or len(name)>256 or len(value)>16384:raise ValueError('游客资料格式无效')
        if name.lower() in ACCOUNT_COOKIES:raise ValueError('游客窗口出现账号会话，请勿在游客验证窗口扫码或登录账号')
        if any(ch in name+value for ch in '\r\n\x00'):raise ValueError('游客资料格式无效')
        expires=cookie.get('expires',-1)
        if type(expires) not in {int,float} or not math.isfinite(expires):raise ValueError('游客资料格式无效')
        if not isinstance(cookie.get('path','/'),str) or not cookie.get('path','/').startswith('/'):raise ValueError('游客资料格式无效')
        if expires>0 and expires<=now:continue
        result.append({'name':name,'value':value,'domain':domain,'path':cookie.get('path','/'),
                       'secure':bool(cookie.get('secure',False)),'expires':expires})
    return result


def seed_client(client,cookies,agent):
    """Only a validated anonymous seed; never accept account material."""
    cookies=guest_cookies(cookies)
    client.session.cookies.clear()
    for c in cookies:
        client.session.cookies.set(c['name'],c['value'],domain=c['domain'],path=c['path'],secure=c['secure'],
                                  expires=int(c['expires']) if c['expires']>0 else None)
    client.user_agent=agent;client.session.headers['User-Agent']=agent
    client._message_cookie_order=tuple(c['name'] for c in cookies)
    client.viewer_id=None;client._guest_bootstrapped=False


class GuestAccess:
    def __init__(self,directory,on_changed=None,event_sink=None):
        self.directory=Path(directory)/'guest';self.path=self.directory/'session.bin'
        self.lock=threading.RLock();self.cancelled=threading.Event();self.confirmed=threading.Event();self.show=threading.Event()
        self.thread=None;self.closed=False;self.state='unknown';self.message='游客访问与抖音账号登录相互独立'
        self.seed=[];self.agent=USER_AGENT;self.generation=0;self.verified_at=None;self.last_checked=None
        self.run_id=None;self.manual_confirmed_at=None;self.started_at=None;self.retry_until=0.;self.last_confirm=0.
        self.pid=None;self.launches=0;self.last_pid=None;self.window=None;self.browser_finished_at=None
        self.proof={};self.blocked=False;self.limited_endpoints=set()
        self.endpoint_limits={}
        self.on_changed=on_changed;self.event_sink=event_sink;self.bind_client=None
        self.coordinator=None;self.target=None;self.stage_history=[];self.error_kind=None
        self.recovered_room=None;self.verification_timeout=600
        if self.path.exists():
            try:
                material=json.loads(protect(self.path.read_bytes(),decrypt=True))
                self.seed=guest_cookies(material['cookies']);self.agent=material.get('user_agent',USER_AGENT)
                if not isinstance(self.agent,str) or not self.agent or len(self.agent)>1024:raise ValueError('游客资料无效')
                self.verified_at=material.get('verified_at');self.generation=1
                self.state='saved' if self.seed or not material['cookies'] else 'expired'
                self.message='已保存独立游客资料，访问结果仍需实际核验' if self.state=='saved' else '保存的游客资料已过期，请重新核验'
            except (OSError,ValueError,KeyError,TypeError,RuntimeError):
                self.seed=[];self.state='expired';self.message='游客资料不可用，请重新核验'

    def status(self,include_trace=False):
        with self.lock:
            return {'state':self.state,'message':self.message,'generation':self.generation,'verified_at':self.verified_at,
                'restricted_endpoints':dict(self.endpoint_limits),
                'last_checked':self.last_checked,'verification_id':self.run_id,'started_at':self.started_at,
                'manual_confirmed_at':self.manual_confirmed_at,'retry_after':max(0,round(self.retry_until-time.time())) if self.limited_endpoints or self.state=='waiting_backoff' else 0,
                'browser_pid':self.pid,'browser_launches':self.launches,'browser_finished_at':self.browser_finished_at,
                'window':self.window,'platform_verification_visible':self.blocked,
                'target_id':self.target.get('id') if self.target else None,'error_kind':self.error_kind,
                'stage_history':[dict(s) for s in self.stage_history],
                'can_confirm':self.state=='waiting' and self.pid is not None,
                'proof':{k:v for k,v in self.proof.items() if include_trace or k!='trace'}}

    def synchronize(self,client):
        with self.lock:
            filtered=guest_cookies(self.seed)
            if self.seed and not filtered:
                self.seed=[];self.generation+=1;self.state='expired';self.message='保存的游客资料已过期，请重新核验'
            if getattr(client,'guest_generation',None)==self.generation:return
            seed,agent,generation=list(self.seed),self.agent,self.generation
        seed_client(client,seed,agent);client.guest_generation=generation

    def client(self):
        client=GuestDouyinClient(provider=self)
        client.guest_access_result=self.observe;client.access_result=self.observe
        return client

    def observe(self,endpoint,outcome,retry,*,scope='shared',actor=None,generation=None):
        with self.lock:
            if generation is not None and generation!=self.generation:return
            if scope=='room':return
            if outcome in {'guest_verification_required','http_401','http_403','http_429'}:
                self.limited_endpoints.add(endpoint)
                self.endpoint_limits[endpoint]=outcome
                self.retry_until=max(self.retry_until,time.time()+max(60,retry))
                if self.state not in ACTIVE_STATES:
                    self.state='restricted'
                    self.message=('游客会话需要人工验证，请使用右上角游客访问入口' if outcome=='guest_verification_required'
                                  else '部分游客接口访问受限，将按平台要求退避后重试')
            elif outcome=='ok':
                self.limited_endpoints.discard(endpoint)
                self.endpoint_limits.pop(endpoint,None)
                if not self.limited_endpoints and self.state not in ACTIVE_STATES|{'verified'}:
                    self.state='available';self.message='游客接口最近可访问，具体直播间仍按实际结果判断'

    def _event(self,outcome,**fields):
        if self.event_sink:
            try:self.event_sink(phase='guest_verification',outcome=outcome,session_kind='guest',**fields)
            except Exception:pass

    def _stage(self,state,message):
        with self.lock:
            self.state=state;self.message=message
            if not self.stage_history or self.stage_history[-1]['stage']!=state:
                self.stage_history.append({'stage':state,'at':time.time()});self.stage_history=self.stage_history[-24:]

    def _wait_budget(self,target,deadline,endpoint=None,minimum_wait=0,pump=None):
        announced=False
        local_until=time.time()+minimum_wait
        while True:
            if self.cancelled.is_set() or self.closed:raise RuntimeError('游客验证已取消')
            if time.monotonic()>=deadline:raise TimeoutError('等待轻量访问核验超时，未保存新的游客资料')
            delay,_blocked=self.coordinator.verification_delay(self.run_id,target,endpoint) if self.coordinator else (0,None)
            delay=max(delay,local_until-time.time())
            if not self.coordinator:
                with self.lock:
                    if self.limited_endpoints:delay=max(delay,self.retry_until-time.time())
            if delay<=0:break
            if pump:pump()
            self._stage('waiting_backoff','人工确认已收到，正在等待在途请求和访问退避结束；随后只核验本次游客资料')
            with self.lock:self.retry_until=max(self.retry_until,time.time()+delay)
            if not announced:self._event('waiting',reason_code='guest_access_limited',retry_seconds=delay);announced=True
            # Cancellable, bounded wait, using the existing scheduler condition.
            if self.coordinator:
                with self.coordinator.condition:self.coordinator.condition.wait(min(.5,delay))
            else:self.cancelled.wait(min(.5,delay))
        self._stage('checking','正在使用独立轻量客户端核验身份与直播状态')

    def begin(self,target):
        with self.lock:
            if self.closed:raise RuntimeError('程序正在退出')
            if self.thread and self.thread.is_alive():self.show.set();return self.status()
            url=normalize_url(target.get('url',''))
            self.cancelled.clear();self.confirmed.clear();self.show.set();self.run_id=uuid.uuid4().hex
            self.started_at=time.time();self.manual_confirmed_at=None;self.proof={};self.blocked=False
            self.target=dict(target);self.stage_history=[];self.error_kind=None;self.recovered_room=None
            self._stage('waiting','请在独立游客窗口完成人工验证，然后核验轻量访问；无需扫码登录')
            self.thread=threading.Thread(target=self._run,args=({**target,'url':url},),daemon=True,name='guest-verification')
            self.thread.start()
        self._event('started');return self.status()

    def confirm(self):
        with self.lock:
            if self.state!='waiting' or not self.pid:raise RuntimeError('游客验证窗口尚未就绪')
            now=time.time()
            if now-self.last_confirm<10:raise RuntimeError('请稍后再核验')
            self.last_confirm=now;self.manual_confirmed_at=now;self.confirmed.set()
            self._stage('waiting_backoff' if self.retry_until>now else 'checking',
                        '人工确认已收到，轻量核验将遵守现有退避，不会清除或缩短限制')
        return self.status()

    def cancel(self,wait=False):
        with self.lock:self.cancelled.set()
        thread=self.thread
        if wait and thread and thread is not threading.current_thread():thread.join(35)
        with self.lock:
            if self.state in ACTIVE_STATES:self._stage('cancelled','游客验证已取消，原有账号登录和监控配置保留')
        if self.coordinator:
            with self.coordinator.condition:self.coordinator.condition.notify_all()
        return self.status()

    def _run(self,target):
        if self.cancelled.is_set() or self.closed:return
        candidate=None;success=None
        def started(pid):
            with self.lock:self.pid=pid;self.last_pid=pid;self.launches+=1;self.browser_finished_at=None
        def finished():
            with self.lock:self.pid=None;self.browser_finished_at=time.time()
        try:
            profile=self.directory/'browser'/'anonymous'
            with interactive_browser(profile,target['url'],self.cancelled,started,finished) as (command,version):
                deadline=time.monotonic()+self.verification_timeout
                def inspect_window():
                    try:pages=[p for p in command('Target.getTargets').get('targetInfos',[]) if p.get('type')=='page']
                    except Exception:
                        self.error_kind='browser';raise RuntimeError('临时游客验证窗口异常或已关闭') from None
                    with self.lock:self.blocked=any('验证码' in p.get('title','') or '安全验证' in p.get('title','') for p in pages)
                    if self.show.is_set() and pages:
                        self.show.clear()
                        try:bounds=present_window(command,pages[0]['targetId'])
                        except Exception:
                            self.error_kind='browser';raise RuntimeError('临时游客验证窗口异常或已关闭') from None
                        with self.lock:self.window=bounds
                while not self.cancelled.wait(.5) and time.monotonic()<deadline:
                    inspect_window()
                    if not self.confirmed.is_set():continue
                    self.confirmed.clear()
                    cookies=guest_cookies(command('Storage.getCookies').get('cookies',[]))
                    agent=version.get('User-Agent',USER_AGENT)
                    candidate=GuestDouyinClient();seed_client(candidate,cookies,agent)
                    if getattr(self,'http_data',None):self.http_data.bind_guest(candidate,'guest_verification')
                    candidate.cancelled=self.cancelled.is_set;candidate.access_result=self.observe;candidate.guest_access_result=self.observe
                    candidate.verification_id=self.run_id
                    if self.coordinator:self.coordinator.reserve_verification(self.run_id)
                    if self.bind_client:self.bind_client(candidate,target)
                    self._wait_budget(target,deadline,pump=inspect_window)
                    # Read the same browser's current anonymous material after waiting;
                    # no HTTP has run yet and no session/profile is switched.
                    seed_client(candidate,guest_cookies(command('Storage.getCookies').get('cookies',[])),agent)
                    candidate.access_wait=lambda endpoint,retry:self._wait_budget(target,deadline,endpoint,retry,inspect_window)
                    room=candidate.public_room(target['url'],expected_anchor_id=target.get('anchor_id'))
                    if room.get('status') not in {2,4}:raise ValueError('轻量客户端尚不能确认直播状态')
                    if any(s.get('parse')=='verification_page' or s.get('http_status') in {401,403,429}
                           for s in candidate.resolution.get('requests',[])):
                        raise RoomResolutionError('guest_verification_required')
                    if self.cancelled.is_set():return
                    continuation=guest_cookies([{'name':c.name,'value':c.value,'domain':c.domain,'path':c.path,
                        'secure':c.secure,'expires':c.expires if c.expires is not None else -1} for c in candidate.session.cookies])
                    success={'cookies':continuation,'user_agent':agent,'verified_at':time.time()}
                    with self.lock:self.proof={'session_kind':'guest','room_status':room['status'],
                        'identity_verified':True,'trace':safe_trace(candidate.resolution)}
                    self.recovered_room=dict(room)
                    self._stage('saving','轻量身份与状态核验已通过，正在关闭临时浏览器并保存独立游客资料')
                    break
                if success is None and not self.cancelled.is_set():raise TimeoutError('游客人工验证等待超时')
            # Publication happens only after the owned browser/job has fully closed.
            if success and not self.cancelled.is_set():
                with self.lock:
                    if self.closed or self.cancelled.is_set():return
                    self.directory.mkdir(parents=True,exist_ok=True)
                    temporary=self.path.with_suffix('.tmp');temporary.write_bytes(protect(json.dumps(success).encode()));temporary.replace(self.path)
                    self.seed=success['cookies'];self.agent=success['user_agent'];self.verified_at=success['verified_at'];self.generation+=1
                    self._stage('resuming','游客资料已保存，正在协调受影响主播恢复监控')
                if self.coordinator:self.coordinator.release_verification(self.run_id)
                self._event('success',trace=self.proof.get('trace'))
                notified=True
                if self.on_changed:
                    try:self.on_changed()
                    except Exception:
                        notified=False;self.error_kind='recovery';self._event('failed',reason_code='unknown',error_type='GuestNotificationError')
                self._stage('verified','浏览器已关闭，轻量HTTP身份及状态核验通过，已安排监控恢复；实时采集以实际供数为准' if notified else '轻量核验通过且资料已保存，但恢复监控通知失败，请查看诊断')
        except Exception as error:
            with self.lock:
                if self.cancelled.is_set():self.error_kind=None;self._stage('cancelled','游客验证已取消')
                else:
                    self.retry_until=max(self.retry_until,time.time()+getattr(error,'retry_seconds',0))
                    code=getattr(error,'code',None)
                    status=getattr(getattr(error,'response',None),'status_code',None)
                    self.error_kind='platform_verification' if code in {'guest_verification_required','room_verification_required'} else 'identity' if code in {'room_identity_mismatch','viewer_identity_unavailable'} else 'timeout' if isinstance(error,TimeoutError) else 'save' if self.state=='saving' else 'browser' if candidate is None or self.error_kind=='browser' else 'platform_limit' if code in {'guest_access_limited','http_rate_limited'} or status in {401,403,429} else 'lightweight'
                    self._stage('restricted' if self.error_kind in {'platform_verification','platform_limit'} else 'failed',
                        str(error) if isinstance(error,(ValueError,RuntimeError,TimeoutError)) else '游客验证窗口异常' if self.error_kind=='browser' else '游客资料保存失败' if self.error_kind=='save' else '游客轻量访问核验未通过，请稍后重试')
                    if candidate:self.proof={'session_kind':'guest','trace':safe_trace(candidate.resolution)}
            self._event('failed',reason_code=getattr(error,'code','unknown'),error_type=type(error).__name__,trace=self.proof.get('trace'))
        finally:
            if candidate:candidate.close()
            if self.coordinator:self.coordinator.release_verification(self.run_id)
            with self.lock:
                self.last_checked=time.time()
                if self.state in ACTIVE_STATES:self._stage('cancelled','游客验证已取消')

    def stop(self,wait=True):
        self.closed=True;self.cancel(wait=wait)
