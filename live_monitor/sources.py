"""Read-only adapters for the public endpoints verified in probes/."""

import hashlib
import os
import json
import re
import subprocess
import time
import uuid
import math
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import requests

from .paths import ASSETS, node_executable


USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RANK_ENDPOINTS = {'/webcast/ranklist/popularity/':'rank_hour',
                  '/webcast/ranklist/hour_detail/':'rank_top',
                  '/janus/douyin/creator/data/billboard/list':'rank_full'}
FAN_CLUB_PATH = '/webcast/fansclub/homepage/'


class RankPeriodMismatch(ValueError):
    """A source is between hourly periods, not permission to relabel its data."""


class RankSourceError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def rank_observation(response, body, requested, received):
    # Response clocks order replies from the SAME source. They do not establish
    # when a cached counter was generated, or prove why an upstream value fell.
    native=(body.get('extra') or {}).get('now')
    clock=native/1000 if type(native) in (int,float) and native>10**12 else native
    if type(clock) not in (int,float) or not math.isfinite(clock) or abs(clock-received)>300:clock=None
    if clock is None:
        try:clock=parsedate_to_datetime(response.headers.get('Date','')).timestamp()
        except (ValueError,TypeError,OverflowError):pass
    result={'requested_at':requested,'received_at':received,'response_at':clock}
    delta=(body.get('data') or {}).get('delta_time')
    if type(native) in (int,float) and math.isfinite(native) and type(delta) in (int,float) and clock is not None and 0<=delta<=3600:
        end=round((clock+delta)/3600)*3600
        if abs(clock+delta-end)<=5:result['stat_hour']=end-3600
    # Without an explicit native period, never attribute a request crossing an
    # hour boundary to the new hour merely because the HTTP reply arrived then.
    if int(requested//3600)!=int(received//3600) and 'stat_hour' not in result:
        raise RankPeriodMismatch('榜单正在换小时')
    return result


def valid_url(url):
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        return (parsed.scheme == "https" and not parsed.username and not parsed.password
                and parsed.port in (None, 443)
                and any(host == domain or host.endswith("." + domain) for domain in ["douyin.com", "amemv.com"]))
    except ValueError:
        return False


class SecureDouyinSession(requests.Session):
    """Enforce the boundary for every prepared request, including redirects."""

    def send(self, request, **kwargs):
        if not valid_url(request.url):
            raise ValueError("直播请求只允许抖音 HTTPS 地址，已阻止不安全跳转")
        return super().send(request, **kwargs)


def normalize_url(text):
    text = text.strip()
    if re.fullmatch(r"\d{5,20}", text):
        return f"https://live.douyin.com/{text}"
    match = re.search(r"https?://[^\s<>\[\]（）]+", text)
    if not match:
        raise ValueError("请输入抖音直播间链接、分享口令或房间号")
    url = match.group(0).rstrip("),。；;）")
    try:
        parsed = urlsplit(url)
        if parsed.scheme == 'http' and not parsed.username and not parsed.password and parsed.port in (None, 80):
            url = parsed._replace(scheme='https', netloc=parsed.hostname or '').geturl()
    except ValueError:
        raise ValueError("直播链接地址无效") from None
    if not valid_url(url):
        raise ValueError("请使用抖音的直播间链接")
    return url


def sign(mode, value, user_agent=USER_AGENT):
    if os.environ.get('DOUYIN_MONITOR_SIGNER')!='oneshot':
        from .signing import signer
        try:return signer.calculate(mode,value,user_agent)
        except RuntimeError:pass
    script = "a_bogus.js" if mode == "query" else "sign.js"
    result = subprocess.run(
        [node_executable(), str(ASSETS / "sign.js"), mode, str(ASSETS / "vendor" / script), value, user_agent],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=12,
        creationflags=CREATE_NO_WINDOW,
    )
    return result.stdout.strip()


def signed_params(params, user_agent=USER_AGENT):
    return {**params, "a_bogus": sign("query", urlencode(params), user_agent)}


def websocket_signature(url):
    keys = "live_id,aid,version_code,webcast_sdk_version,room_id,sub_room_id,sub_channel_id,did_rule,user_unique_id,device_platform,device_type,ac,identity".split(",")
    params = parse_qs(urlsplit(url).query, keep_blank_values=True)
    value = ",".join(f"{key}={params.get(key, [''])[0]}" for key in keys)
    return sign("websocket", hashlib.md5(value.encode()).hexdigest())


def hydrated_props(html):
    for raw in re.findall(r"self\.(?:__pace_f|__rsc_f)\.push\((\[.*?\])\)</script>", html, re.S):
        try:
            chunk = json.loads(raw)
            payload = chunk[1]
            if not isinstance(payload, str) or ":" not in payload:
                continue
            body = payload.partition(":")[2]
            if body.startswith("["):
                props = json.loads(body)[3]
                if isinstance(props, dict):
                    yield props
        except (ValueError, IndexError, TypeError):
            continue


def first_image(value):
    if not isinstance(value, dict):
        return ""
    urls = value.get("url_list") or value.get("urlList") or []
    return urls[0] if urls and str(urls[0]).startswith("https://") else ""


def live_status(value):
    if type(value) is int:return value
    if isinstance(value,str) and value.isdigit():return int(value)
    return None


def viewer_id_from_html(html):
    """Read the web client's own identity; never substitute a sample user ID."""
    for props in hydrated_props(html):
        state=props.get('state',props.get('initialState',{}))
        state=state if isinstance(state,dict) else {}
        store=state.get('userStore',{})
        store=store if isinstance(store,dict) else {}
        candidates=[props.get('odin',{}),store.get('odin',{})]
        for odin in candidates:
            if not isinstance(odin,dict):continue
            value=odin.get('user_unique_id')
            if isinstance(value,(str,int)) and not isinstance(value,bool) and re.fullmatch(r'\d{5,24}',str(value)):
                return str(value)
    return None


def room_from_html(html):
    for props in hydrated_props(html):
        data = props.get('data') or {}
        state = props.get('state') or {}
        if not isinstance(data,dict) or not isinstance(state,dict):continue
        mobile = data.get('room') or {}
        store = state.get('roomStore') or {}
        if not isinstance(mobile,dict) or not isinstance(store,dict):continue
        info = store.get('roomInfo') or {}
        if not isinstance(info,dict):continue
        room = mobile or info.get('room',{})
        owner = mobile.get('owner',{}) if mobile else info.get('anchor',{})
        if not isinstance(room,dict) or not isinstance(owner,dict):continue
        room_id = room.get('idStr') or info.get('roomId') or room.get('id_str')
        web_rid = owner.get('webRid') or info.get('web_rid')
        if not room_id or not web_rid:
            continue
        display = room.get('user_count_str')
        online = room.get('userCount')
        if online is None and display and str(display).isdigit():
            online = int(display)
        return {'room_id':str(room_id),'web_rid':str(web_rid),
                'anchor_id':str(owner.get('idStr') or owner.get('id_str') or room.get('ownerUserId') or ''),
                'nickname':owner.get('nickname') or '未知主播','avatar':first_image(owner.get('avatarThumb') or owner.get('avatar_thumb')),
                'status':live_status(room.get('status')),'title':room.get('title',''),'online':online,'online_display':display,
                'url':f'https://live.douyin.com/{web_rid}'}
    raise ValueError('暂时无法读取直播间信息，请检查链接或稍后重试')


class RoomResolutionError(ValueError):
    """Fixed, credential-free reason codes for room preparation failures."""
    def __init__(self, code):
        self.code = code
        super().__init__({'room_metadata_unavailable':'暂时无法读取直播间资料',
                          'room_identity_mismatch':'直播间资料与已添加主播不一致',
                          'room_verification_required':'直播页面需要手动验证，请通过登录窗口完成',
                          'guest_verification_required':'游客访问需要平台验证，暂无法查询；请稍后重试',
                          'guest_access_limited':'游客访问处于平台限制退避期，请稍后重试',
                          'room_interface_error':'平台直播资料接口返回异常，请稍后重试',
                          'offline_unconfirmed':'暂时无法独立确认未开播状态',
                          'room_response_empty':'接口与网页均暂未返回房间资料',
                          'room_status_unknown':'直播状态暂时无法确认',
                          'room_changed_during_preparation':'场次资料正在变化，重新检查后连接',
                          'viewer_identity_unavailable':'暂时无法读取当前会话的消息身份',
                          'account_http_unavailable':'账号 HTTP 等待有效登录，可在数据源设置选择游客',
                          'account_http_busy':'账号资料查询正在排队，请稍后再试',
                          'anchor_profile_unavailable':'暂未取得可核验的主播粉丝资料',
                          'anchor_profile_wait':'等待主播资料查询间隔',
                          'fan_club_unavailable':'平台暂未返回可确认的粉丝团统计',
                          'fan_club_access_denied':'平台当前限制读取粉丝团数据，请稍后再试',
                          'account_http_limited':'账号接口正在退避，请稍后再试',
                          'http_source_changed':'HTTP 数据源或登录会话已变化，请重试'}.get(code,'直播间资料读取失败'))


class GuestAccessDeferred(RoomResolutionError):
    def __init__(self, seconds,wait_reason='shared_backoff'):
        self.retry_seconds=max(1,seconds)
        self.wait_reason=wait_reason
        super().__init__('guest_access_limited')
        if wait_reason=='manual_verification':self.args=('正在等待本地独立游客核验完成，请稍后重试',)


class AccountHTTPDeferred(RoomResolutionError):
    def __init__(self, code, seconds=2, restriction=None):
        self.retry_seconds=max(1,seconds)
        self.restriction=restriction
        super().__init__(code)


def web_room_id(url):
    parsed = urlsplit(url)
    if parsed.hostname == 'live.douyin.com' and re.fullmatch(r'/\d{5,20}/?',parsed.path):
        return parsed.path.strip('/')
    return None


def room_from_enter(body, web_rid):
    """Parse only the requested room, never similar/recommended live rooms."""
    if not isinstance(body,dict) or type(body.get('status_code')) is not int or body['status_code'] != 0:
        raise RoomResolutionError('room_metadata_unavailable')
    data = body.get('data')
    if not isinstance(data,dict):raise RoomResolutionError('room_metadata_unavailable')
    rooms = data.get('data')
    if not isinstance(rooms,list) or len(rooms)!=1 or not isinstance(rooms[0],dict):
        raise RoomResolutionError('room_metadata_unavailable')
    room = rooms[0]
    owner = data.get('user') or room.get('owner') or {}
    if not isinstance(owner,dict):raise RoomResolutionError('room_metadata_unavailable')
    anchor_id = owner.get('id_str') or room.get('owner_user_id_str')
    room_id = room.get('id_str')
    if not room_id or not anchor_id:raise RoomResolutionError('room_metadata_unavailable')
    room_owner = room.get('owner') or {}
    if not isinstance(room_owner,dict):raise RoomResolutionError('room_metadata_unavailable')
    owners=[owner.get('id_str'),room_owner.get('id_str'),room.get('owner_user_id_str'),room.get('owner_user_id')]
    if not any(value is not None and str(value) not in {'','0'} for value in owners[1:]):
        raise RoomResolutionError('room_metadata_unavailable')
    if any(str(value)!=str(anchor_id) for value in owners if value is not None and str(value) not in {'','0'}):
        raise RoomResolutionError('room_identity_mismatch')
    if not all(re.fullmatch(r'[1-9]\d{0,23}',str(value)) for value in [anchor_id,room_id]):
        raise RoomResolutionError('room_metadata_unavailable')
    if any(str(value)!=str(web_rid) for value in [owner.get('web_rid'),room_owner.get('web_rid'),room.get('web_rid')]
           if value is not None and str(value) not in {'','0'}):
        raise RoomResolutionError('room_identity_mismatch')
    display = room.get('user_count_str')
    return {'room_id':str(room_id),'web_rid':str(web_rid),'anchor_id':str(anchor_id),
            'nickname':owner.get('nickname') or '未知主播','avatar':first_image(owner.get('avatar_thumb')),
            'status':live_status(room.get('status')),'title':room.get('title') or '',
            'online':int(display) if isinstance(display,str) and display.isdigit() else None,
            'online_display':display,'url':f'https://live.douyin.com/{web_rid}'}


class DouyinClient:
    def __init__(self, cookie="", user_agent=USER_AGENT):
        self.session = SecureDouyinSession()
        self.user_agent = user_agent or USER_AGENT
        self.viewer_id = None
        self.resolution = {}
        self.cancelled=lambda:False
        self.session_kind='account'
        self.access_before=self.access_result=None
        self.request_observer=None
        self.session.headers.update({"User-Agent": self.user_agent, "Referer": "https://live.douyin.com/"})
        cookie=cookie or ''
        self._message_cookie_order=tuple(piece.strip().partition('=')[0] for piece in cookie.split(';') if '=' in piece)
        # A permanent Cookie header hides ordinary Set-Cookie refreshes. Keep
        # the same seed/order as MessageAPI, scoped to the platform's domain.
        for piece in cookie.split(';'):
            name,separator,value=piece.strip().partition('=')
            if separator and name:self.session.cookies.set(name,value,domain='.douyin.com',path='/')

    def close(self):self.session.close()

    def _start_resolution(self,stage,**fields):
        self.resolution={'stage':stage,'http_requests':0,'source':None,'session_kind':self.session_kind,'trace_id':uuid.uuid4().hex[:12],
                         'started_at':time.time(),'requests':[],**fields}

    def _metadata_get(self,url,**kwargs):
        """Record categorical response facts, never a URL query or response body."""
        parsed=urlsplit(url)
        host=parsed.hostname if parsed.hostname in {'live.douyin.com','v.douyin.com','webcast.amemv.com','creator.douyin.com'} else 'other_douyin'
        endpoint='share' if host=='v.douyin.com' else 'room_enter' if parsed.path=='/webcast/room/web/enter/' else \
            'reflow' if parsed.path.startswith('/douyin/webcast/reflow/') else 'fixed_room' if web_room_id(url) else 'home' if parsed.path=='/' else 'other'
        endpoint='anchor_profile' if parsed.path=='/webcast/user/' else RANK_ENDPOINTS.get(parsed.path,endpoint)
        if parsed.path==FAN_CLUB_PATH:endpoint='fan_club'
        if self.access_before:
            while True:
                try:self.access_before(endpoint);break
                except GuestAccessDeferred as error:
                    self.resolution.update(deferred_endpoint=endpoint,retry_seconds=error.retry_seconds,deferred_reason=error.wait_reason)
                    wait=getattr(self,'access_wait',None)
                    if wait is None:raise
                    started_wait=time.monotonic();wait(endpoint,error.retry_seconds)
                    self.access_waited_seconds=getattr(self,'access_waited_seconds',0)+time.monotonic()-started_wait
                    self.resolution['local_wait_seconds']=self.resolution.get('local_wait_seconds',0)+time.monotonic()-started_wait
        self.resolution['http_requests']=self.resolution.get('http_requests',0)+1
        step={'stage':self.resolution.get('stage'),'host':host,'endpoint':endpoint}
        self.resolution.setdefault('requests',[]).append(step)
        started=time.monotonic()
        try:
            r=self.session.get(url,**kwargs)
            step.update(http_status=r.status_code,body_bytes=len(r.content))
            step['cookie_updates']=len(r.cookies)
            step['challenge_cookie_received']=any(c.name in {'__ac_nonce','__ac_signature'} for c in r.cookies)
            prefix=r.content.lstrip()[:1]
            step['body_kind']='empty' if not r.content else 'html' if prefix==b'<' else 'json' if prefix in {b'{',b'['} else 'other'
            if r.status_code in {401,403,429} and self.access_result:
                from .message_api import retry_seconds
                self.access_result(endpoint,f'http_{r.status_code}',retry_seconds(r.headers.get('Retry-After')) if r.status_code==429 else 0)
            if 200<=r.status_code<300 and step['body_kind']=='html' and re.search(r'<title>\s*验证码中间页\s*</title>',r.content.decode('utf-8','replace')):
                step['parse']='verification_page'
                code='guest_verification_required' if self.session_kind=='guest' else 'room_verification_required'
                if self.access_result:self.access_result(endpoint,code,0)
                raise RoomResolutionError(code)
            return r
        except requests.RequestException as error:
            step['error_type']=type(error).__name__
            raise
        finally:
            step['elapsed_ms']=round((time.monotonic()-started)*1000,1)
            if self.access_result:self.access_result(endpoint,'finished',0)
            if self.request_observer:self.request_observer(endpoint,step.get('http_status'))

    def _parse_note(self,note):
        if self.resolution.get('requests'):
            step=self.resolution['requests'][-1];step['parse']=note
            if note=='ok' and self.access_result:self.access_result(step['endpoint'],'ok',0)

    def _room_signature(self,params,stage):
        previous=self.resolution['stage'];self.resolution['stage']=stage
        started=time.monotonic()
        try:
            protected=signed_params(params,self.user_agent)
            self.resolution['stage']=previous
            return protected
        finally:self.resolution['signature_ms']=round((time.monotonic()-started)*1000,1)

    def detect_live_status(self, streamer):
        """Small JSON query first, bounded fixed-page confirmation/fallback.

        No viewer bootstrap or browser is needed merely to check a live state.
        Either identity-matched source may provide an explicit offline state.
        Missing/unknown metadata alone can never establish an offline state.
        A validated offline API result survives an unavailable page cross-check;
        a current live page still wins over an old offline API response.
        """
        deadline=time.monotonic()+16
        self._start_resolution('status_api')
        def get(url,**kwargs):
            if self.cancelled():raise RuntimeError('请求已取消')
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('开播检查超时')
            r=self._metadata_get(url,timeout=min(6,remaining),allow_redirects=False,**kwargs)
            self.resolution['http_status']=r.status_code
            r.raise_for_status()
            if r.is_redirect:raise RoomResolutionError('room_verification_required' if self.session_kind=='account' else 'room_metadata_unavailable')
            return r
        def validate(room):
            if not room.get('anchor_id') or str(room['anchor_id'])!=str(streamer['anchor_id']):
                raise RoomResolutionError('room_identity_mismatch')
            if room.get('status') not in {2,4}:raise RoomResolutionError('room_status_unknown')
            return room
        primary=None
        params={'aid':'6383','app_name':'douyin_web','live_id':'1','device_platform':'web','language':'zh-CN',
                'enter_from':'page_refresh','cookie_enabled':'true','browser_language':'zh-CN',
                'browser_platform':'Win32','browser_name':'Chrome','browser_version':'145.0.0.0',
                'web_rid':streamer['web_rid'],'is_need_double_stream':'false'}
        try:
            r=get('https://live.douyin.com/webcast/room/web/enter/',params=self._room_signature(params,'status_signature'))
            try:body=r.json()
            except ValueError:
                self._parse_note('empty_body' if not r.content else 'invalid_json')
                if not r.content:self.resolution['primary_reason']='room_response_empty'
                raise
            if isinstance(body,dict) and type(body.get('status_code')) is int:
                self.resolution['requests'][-1]['platform_status_code']=body['status_code']
                if body['status_code']!=0:raise RoomResolutionError('room_interface_error')
            primary=validate(room_from_enter(body,streamer['web_rid']))
            if type(body['data']['data'][0].get('status')) is not int:raise RoomResolutionError('room_status_unknown')
            self.resolution.update(primary_room_status=primary['status'],primary_identity_verified=True,primary_status_explicit=True)
            self._parse_note('ok')
        except requests.HTTPError as error:
            self.resolution['primary_error']=type(error).__name__
            self.resolution['primary_reason']=f'http_{error.response.status_code}' if error.response is not None else 'unknown'
            if error.response is not None and error.response.status_code in {401,403,429}:raise
        except AccountHTTPDeferred:
            raise
        except RoomResolutionError as error:
            primary=None
            self.resolution.update(primary_error=type(error).__name__,primary_reason=error.code)
            if error.code not in {'room_verification_required','guest_verification_required','guest_access_limited'}:
                self._parse_note('identity_mismatch' if error.code=='room_identity_mismatch' else 'status_unknown' if error.code=='room_status_unknown' else 'metadata_missing')
            if error.code in {'room_identity_mismatch','room_verification_required','guest_verification_required','guest_access_limited','room_interface_error'}:raise
        except (requests.RequestException,ValueError,TypeError) as error:
            self.resolution.update(primary_error=type(error).__name__)
        if primary and primary['status']==2:
            self.resolution.update(stage='ready',source='room_enter',room_status=2)
            return primary
        if primary and not getattr(self,'confirm_offline_page',True):
            self.resolution.update(stage='ready',source='room_enter_offline',room_status=4)
            return primary
        self.resolution['stage']='status_page'
        try:
            r=get(f"https://live.douyin.com/{streamer['web_rid']}")
            html=r.content.decode('utf-8','replace')
            if re.search(r'<title>\s*验证码中间页\s*</title>',html):
                self._parse_note('verification_page');raise RoomResolutionError('room_verification_required')
            try:room=validate(room_from_html(html))
            except RoomResolutionError:raise
            except ValueError:
                self._parse_note('metadata_missing');raise RoomResolutionError('room_metadata_unavailable') from None
        except AccountHTTPDeferred:
            raise
        except (requests.RequestException,ValueError,TypeError,TimeoutError) as error:
            code=getattr(error,'code',None)
            http_code=error.response.status_code if isinstance(error,requests.HTTPError) and error.response is not None else None
            self.resolution.update(secondary_error=type(error).__name__,secondary_reason=code or (f'http_{http_code}' if http_code else None))
            steps=self.resolution['requests']
            if not primary and len(steps)==2 and all(s.get('http_status')==200 and s.get('body_bytes')==0 for s in steps):
                self.resolution['secondary_reason']='room_response_empty'
                raise RoomResolutionError('room_response_empty') from None
            # A challenged alternate page supplies no contrary room evidence.
            # Preserve only the independently verified guest API result; account
            # access and identity conflicts retain their original hard failures.
            if (not primary or primary['status']!=4 or code=='room_identity_mismatch'
                    or (self.session_kind!='guest' and (code=='room_verification_required' or http_code in {401,403,429}))):raise
            self.resolution.update(stage='ready',source='room_enter_offline',room_status=4)
            return primary
        self._parse_note('ok')
        source=('confirmed_offline' if primary else 'room_page_offline') if room['status']==4 else 'room_page'
        self.resolution.update(stage='ready',source=source,room_status=room['status'])
        return room

    def prepare_live_room(self, room):
        """Bootstrap the genuine viewer for a separately verified current room."""
        self.viewer_id=None
        self._start_resolution('viewer_identity',source='live_status',has_viewer=False)
        for url in [room['url'],'https://live.douyin.com/']:
            if self.cancelled():raise RuntimeError('请求已取消')
            r=self._metadata_get(url,timeout=8,allow_redirects=False)
            self.resolution['http_status']=r.status_code
            r.raise_for_status()
            if r.is_redirect:raise RoomResolutionError('room_metadata_unavailable')
            html=r.content.decode('utf-8','replace')
            if re.search(r'<title>\s*验证码中间页\s*</title>',html):
                self._parse_note('verification_page');raise RoomResolutionError('room_verification_required')
            try:page_room=room_from_html(html)
            except ValueError:page_room=None
            if page_room:
                if page_room['anchor_id']!=room['anchor_id']:raise RoomResolutionError('room_identity_mismatch')
                if page_room['status']==2 and page_room['room_id']!=room['room_id']:
                    raise RoomResolutionError('room_changed_during_preparation')
            self.viewer_id=viewer_id_from_html(html)
            self._parse_note('ok' if self.viewer_id else 'metadata_missing')
            if self.viewer_id:
                self.resolution.update(stage='ready',has_viewer=True,room_status=room['status'])
                return room
        raise RoomResolutionError('viewer_identity_unavailable')

    def resolve(self, text, expected_anchor_id=None,require_viewer=True,_api_tried=False):
        url = normalize_url(text)
        deadline=time.monotonic()+35
        self.viewer_id = None
        if _api_tried:self.resolution.update(stage='room_page',has_viewer=False)
        else:self._start_resolution('room_page',has_viewer=False)
        seen = set()

        budget_start=getattr(self,'access_waited_seconds',0)
        def request(target, **kwargs):
            if self.cancelled():raise RuntimeError('请求已取消')
            remaining=deadline-time.monotonic()+getattr(self,'access_waited_seconds',0)-budget_start
            if remaining<=0:raise TimeoutError('直播间资料读取超时')
            if not valid_url(target):
                raise ValueError("直播链接跳转到了不支持的网站")
            response=self._metadata_get(target,timeout=min(18,remaining),allow_redirects=False,**kwargs)
            self.resolution['http_status']=response.status_code
            response.raise_for_status()
            return response

        def read_html(response):
            html=response.content.decode('utf-8','replace')
            if re.search(r'<title>\s*验证码中间页\s*</title>',html):
                self._parse_note('verification_page')
                raise RoomResolutionError('room_verification_required')
            viewer=viewer_id_from_html(html)
            if viewer:self.viewer_id=viewer
            self.resolution['has_viewer']=bool(self.viewer_id)
            return html

        def finish(room, source):
            if expected_anchor_id and str(room['anchor_id'])!=str(expected_anchor_id):
                raise RoomResolutionError('room_identity_mismatch')
            if require_viewer and room.get('status')==2 and not self.viewer_id:
                self.resolution['stage']='viewer_identity'
                read_html(request('https://live.douyin.com/'))
                if not self.viewer_id:raise RoomResolutionError('viewer_identity_unavailable')
            self.resolution.update(stage='ready',source=source,has_viewer=bool(self.viewer_id),room_status=room.get('status'))
            return room

        for _ in range(8):
            if url in seen:raise RoomResolutionError('room_metadata_unavailable')
            seen.add(url)
            response = request(url)
            if response.is_redirect:
                url = urljoin(url, response.headers["Location"])
                continue
            html=read_html(response)
            try:
                room=room_from_html(html)
                self._parse_note('ok')
            except ValueError:
                self._parse_note('metadata_missing')
                rid=web_room_id(url)
                if not rid:raise RoomResolutionError('room_metadata_unavailable') from None
                if _api_tried:
                    raise RoomResolutionError('room_response_empty' if not response.content and self.resolution.get('primary_reason')=='room_response_empty' else 'room_metadata_unavailable')
                # One fallback per attempt; retain the normal outer retry/backoff.
                self.resolution['stage']='room_enter'
                params={'aid':'6383','app_name':'douyin_web','live_id':'1','device_platform':'web',
                        'language':'zh-CN','enter_from':'page_refresh','cookie_enabled':'true',
                        'browser_language':'zh-CN','browser_platform':'Win32','browser_name':'Chrome',
                        'browser_version':'145.0.0.0','web_rid':rid,'is_need_double_stream':'false'}
                protected=self._room_signature(params,'room_signature')
                response=request('https://live.douyin.com/webcast/room/web/enter/',params=protected)
                try:room=room_from_enter(response.json(),rid)
                except (ValueError,TypeError) as error:
                    if isinstance(error,RoomResolutionError):raise
                    raise RoomResolutionError('room_metadata_unavailable') from None
                if expected_anchor_id and str(room['anchor_id'])!=str(expected_anchor_id):
                    raise RoomResolutionError('room_identity_mismatch')
                return finish(room,'room_enter')
            if expected_anchor_id and str(room['anchor_id'])!=str(expected_anchor_id):
                raise RoomResolutionError('room_identity_mismatch')
            # A mobile share binds to one stream. Follow its stable host address
            # to get the current stream and the web client's own message identity.
            if web_room_id(url) != room['web_rid']:
                expected_anchor_id=room['anchor_id']
                self.resolution['stage']='canonical_room_page'
                url=room['url']
                continue
            return finish(room,'room_page')
        raise ValueError("直播链接跳转次数过多")

    def public_room(self,text,expected_anchor_id=None):
        """Public identity/status discovery does not require an IM viewer ID."""
        url=normalize_url(text);rid=web_room_id(url)
        if not rid:return self.resolve(text,expected_anchor_id,require_viewer=False)
        self._start_resolution('room_enter')
        params={'aid':'6383','app_name':'douyin_web','live_id':'1','device_platform':'web','language':'zh-CN',
            'enter_from':'page_refresh','cookie_enabled':'true','browser_language':'zh-CN','browser_platform':'Win32',
            'browser_name':'Chrome','browser_version':'145.0.0.0','web_rid':rid,'is_need_double_stream':'false'}
        r=self._metadata_get('https://live.douyin.com/webcast/room/web/enter/',
            params=self._room_signature(params,'room_signature'),timeout=8,allow_redirects=False)
        r.raise_for_status()
        if r.is_redirect:raise RoomResolutionError('room_interface_error' if self.session_kind=='guest' else 'room_verification_required')
        try:
            body=r.json()
            if isinstance(body,dict) and type(body.get('status_code')) is int:
                self.resolution['requests'][-1]['platform_status_code']=body['status_code']
                if body['status_code']!=0:raise RoomResolutionError('room_interface_error')
            room=room_from_enter(body,rid)
        except (ValueError,TypeError) as error:
            self.resolution.update(primary_error=type(error).__name__,primary_reason=getattr(error,'code',None) or ('room_response_empty' if not r.content else None))
            if isinstance(error,RoomResolutionError) and error.code in {'room_identity_mismatch','room_interface_error'}:raise
            self._parse_note('empty_body' if not r.content else 'invalid_json' if not isinstance(error,RoomResolutionError) else 'metadata_missing')
            # The normal page is a bounded alternate metadata source. It never
            # imports account cookies or treats a challenge as an offline room.
            return self.resolve(url,expected_anchor_id,require_viewer=False,_api_tried=True)
        if expected_anchor_id and str(room['anchor_id'])!=str(expected_anchor_id):
            raise RoomResolutionError('room_identity_mismatch')
        self._parse_note('ok')
        self.resolution.update(stage='ready',source='room_enter',room_status=room.get('status'))
        return room

    def fan_club_stats(self, room):
        anchor, room_id = str(room.get('anchor_id') or ''), str(room.get('room_id') or '')
        if self.session_kind != 'account' or not all(re.fullmatch(r'[1-9][0-9]{0,31}', key) for key in (anchor, room_id)):
            raise RoomResolutionError('fan_club_unavailable')
        self._start_resolution('fan_club')
        params = {'aid':'6383', 'app_name':'douyin_web', 'live_id':'1', 'device_platform':'web',
                  'language':'zh-CN', 'anchor_id':anchor, 'room_id':room_id, 'current_room_id':room_id, 'source':'3'}
        response = self._metadata_get('https://live.douyin.com'+FAN_CLUB_PATH,
            params=self._room_signature(params,'room_signature'),timeout=8,allow_redirects=False)
        response.raise_for_status()
        if response.is_redirect:
            if self.access_result:self.access_result('fan_club','fan_club_access_denied',0)
            raise RoomResolutionError('fan_club_access_denied')
        try:
            body = response.json()
        except ValueError:
            raise RoomResolutionError('fan_club_unavailable') from None
        code = body.get('status_code') if isinstance(body,dict) else None
        if type(code) is int:self.resolution['requests'][-1]['platform_status_code']=code
        if code==20003:
            if self.access_result:self.access_result('fan_club','fan_club_access_denied',0)
            raise RoomResolutionError('fan_club_access_denied')
        if type(code) is not int or code!=0:
            raise RoomResolutionError('fan_club_unavailable')
        data = body.get('data')
        club = data.get('club_info') if isinstance(data,dict) else None
        if not isinstance(club,dict):raise RoomResolutionError('fan_club_unavailable')
        if str(club.get('anchor_id'))!=anchor:raise RoomResolutionError('room_identity_mismatch')
        total, lit = club.get('total_fans_count'), club.get('active_fans_count')
        if any(type(value) is not int or not 0<=value<=2**53-1 for value in (total,lit)) or lit>total:
            raise RoomResolutionError('fan_club_unavailable')
        self._parse_note('ok')
        return {'total_members':total, 'lit_members':lit, 'observed_at':time.time()}

    def rank(self, room, kind):
        path = "popularity" if kind == "popularity" else "hour_detail"
        params = {
            "aid": "6383", "app_name": "douyin_web", "live_id": "1", "device_platform": "web",
            "room_id": room["room_id"], "anchor_id": room["anchor_id"], "web_rid": room["web_rid"],
            "ranklist_type": "3" if kind == "popularity" else "0", "language": "zh-CN",
            "browser_name": "Chrome", "browser_version": "145.0.0.0", "browser_platform": "Win32",
            "cookie_enabled": "true", "count": "100", "offset": "0",
        }
        if self.cancelled():raise RuntimeError('请求已取消')
        protected=signed_params(params,self.user_agent)
        if self.cancelled():raise RuntimeError('请求已取消')
        self._start_resolution("rank_query")
        requested=time.time()
        response = self._metadata_get(f"https://live.douyin.com/webcast/ranklist/{path}/", params=protected,
                                      timeout=getattr(self,'request_timeout',18),allow_redirects=False)
        body = self._rank_json(response)
        if body.get("status_code") != 0 or not isinstance(body.get("data"), dict):
            raise RankSourceError('rank_platform_response')
        data=body['data']
        if not isinstance(data.get('ranks'),list):
            raise RankSourceError('rank_invalid_response')
        if data.get('anchor_info') is not None and not isinstance(data['anchor_info'],dict):
            raise RankSourceError('rank_invalid_response')
        data['_observation']=rank_observation(response,body,requested,time.time())
        data['_observation']['session_kind']=self.session_kind
        data['_fetched_at']=data['_observation']['received_at']
        self._parse_note('ok')
        return data

    def full_values(self):
        self._start_resolution("rank_query")
        requested=time.time()
        response = self._metadata_get(
            "https://creator.douyin.com/janus/douyin/creator/data/billboard/list",
            params={"aid": "2906", "page_num": "1", "page_size": "200", "type": "10"},
            timeout=getattr(self,'request_timeout',18),allow_redirects=False,
        )
        body = self._rank_json(response)
        if body.get("status_code") != 0:
            raise RankSourceError('rank_platform_response')
        period = body.get("base_info")
        if not isinstance(period,dict) or not isinstance(body.get('elem_list'),list):
            raise RankSourceError('rank_invalid_response')
        start, end = period.get("start_time"), period.get("end_time")
        timestamp = time.time()
        if not isinstance(start, int) or not isinstance(end, int) or end - start != 3600 or not start <= timestamp < end:
            raise RankPeriodMismatch("人气值来源正在换榜，请稍后重试")
        values = {}
        for row in body["elem_list"]:
            if not isinstance(row,dict):continue
            base,stat=row.get("base_info"),row.get("statistic_info")
            if not isinstance(base,dict) or not isinstance(stat,dict):continue
            room_id,value=base.get("id"),stat.get("hot_value")
            if str(room_id).isdigit() and str(room_id).strip("0") and type(value) is int and value >= 0:
                values[str(room_id)] = value
        if body["elem_list"] and not values:raise RankSourceError('rank_invalid_response')
        self._parse_note('ok')
        observation=rank_observation(response,body,requested,timestamp)
        observation['stat_hour']=start
        observation['session_kind']=self.session_kind
        return {"hour_start": start, "hour_end": end, "values": values, "_invalid_rows": len(body["elem_list"])-len(values), "fetched_at": timestamp,'_observation':observation}

    def _rank_json(self, response):
        response.raise_for_status()
        if not response.content.strip():
            raise RankSourceError('rank_empty_response')
        if response.is_redirect:
            raise RankSourceError('rank_unexpected_redirect')
        try:
            body = response.json()
        except ValueError:
            raise RankSourceError('rank_invalid_response') from None
        if not isinstance(body, dict):
            raise RankSourceError('rank_invalid_response')
        return body

    def session_valid(self):
        self._start_resolution('auth_check')
        response = self._metadata_get("https://live.douyin.com/", timeout=15,allow_redirects=False)
        if response.status_code != 200:
            return None
        for props in hydrated_props(response.content.decode("utf-8", "replace")):
            odin = props.get("odin", {})
            if "user_is_login" in odin:
                self._parse_note('ok')
                return bool(odin["user_is_login"])
            user = props.get("initialState", props.get("state", {})).get("userStore", {}).get("headerUserInfo", {})
            if "isLogin" in user:
                self._parse_note('ok')
                return bool(user["isLogin"])
        return None


class GuestDouyinClient(DouyinClient):
    """A fresh public-only jar. No credential/material argument is accepted."""
    def __init__(self,*,provider=None):
        super().__init__()
        self.session_kind='guest'
        self.guest_provider=provider
        self._guest_bootstrapped=False
        self.request_timeout=8

    def bootstrap(self):
        if self.guest_provider:self.guest_provider.synchronize(self)
        if self._guest_bootstrapped:return
        self._start_resolution('viewer_identity',source='guest_home')
        response=self._metadata_get('https://live.douyin.com/',timeout=8,allow_redirects=False)
        response.raise_for_status()
        if response.is_redirect:raise RoomResolutionError('room_interface_error')
        html=response.content.decode('utf-8','replace')
        if re.search(r'<title>\s*验证码中间页\s*</title>',html):
            raise RoomResolutionError('room_verification_required')
        self.viewer_id=viewer_id_from_html(html)
        self._parse_note('ok' if self.viewer_id else 'metadata_missing')
        self._guest_bootstrapped=True

    def public_room(self,text,expected_anchor_id=None):
        if self.guest_provider:self.guest_provider.synchronize(self)
        return super().public_room(text,expected_anchor_id)

    def detect_live_status(self,streamer):
        if self.guest_provider:self.guest_provider.synchronize(self)
        return super().detect_live_status(streamer)

    def prepare_live_room(self,room):
        self.bootstrap()
        if self.viewer_id:return dict(room)
        return super().prepare_live_room(room)

    def rank(self,room,kind):
        if self.guest_provider:self.guest_provider.synchronize(self)
        return super().rank(room,kind)

    def full_values(self):
        if self.guest_provider:self.guest_provider.synchronize(self)
        return super().full_values()


def exact_supporters(text):
    match = re.fullmatch(r"(\d+)人助力", text) if isinstance(text, str) else None
    return int(match[1]) if match else None


def approximate_supporters(text):
    if isinstance(text, str) and len(text) <= 32 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[万亿]\+?人助力", text):
        return text
    return None


def exact_display_value(text):
    match = re.fullmatch(r"当前(\d+)人气值", text) if isinstance(text, str) else None
    return int(match[1]) if match else None


def approximate_popularity(text):
    if isinstance(text, str) and len(text) <= 32 and re.fullmatch(r"当前[0-9]+(?:\.[0-9]+)?[万亿]\+?人气值|100万\+", text):
        return text
    return None

