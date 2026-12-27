"""Shared lightweight message protocol: HTTP bootstrap and WebSocket messages.

No browser dependency or automatic browser fallback. Protocol field names are
based on the site's observed SDK and the public dycast adapter. No sample
viewer identity, guessed cursor, or fabricated empty-success batch is used.
"""
from collections import Counter
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
import gzip
from io import BytesIO
import logging
import math
import sqlite3
import time
import threading
from urllib.parse import urlencode,urlsplit

import requests
import websocket

from .sources import websocket_signature
from .vendor.douyin_proto import PushFrame,Response

SDK_VERSION='1.0.15'
DEFAULT_PUSH='wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/'
MAX_DECODED_BYTES=64*1024**2


class FeedClock:
    """Map public observations to this PC's clock only for proven server lead.

    A slow delivery can make a server appear behind. Never advance old packets.
    Require both native clocks in distinct frames before applying a stable offset.
    """

    def __init__(self):
        self.received_at = None
        self._candidate = None
        self._stable = 0.0
        self.offset = 0.0

    def sample(self, header, server_ms, received):
        self.received_at = received
        # Missing or conflicting clocks never authorize extra time on this frame.
        self.offset = 0.0
        if not isinstance(header, str) or len(header) != 13 or not header.isascii() or not header.isdigit():
            return
        stamp = int(header)
        lead = stamp / 1000 - received
        if abs(stamp - server_ms) > 1500 or not 2 < lead <= 30:
            return
        if self._stable and abs(lead - self._stable) <= 1:
            self.offset = self._stable
            return
        previous = self._candidate
        if previous is not None:
            last, delta = previous
            if stamp <= last:
                return
            if stamp - last <= 30000 and abs(delta - lead) <= 1:
                if stamp - last < 200:
                    return
                self.offset = self._stable = max(lead, delta)
                self._candidate = None
                return
        self._candidate = stamp, lead


def decode_body(payload):
    if len(payload)>MAX_DECODED_BYTES:
        raise ValueError('Message payload exceeds decode budget')
    if not payload.startswith(b'\x1f\x8b'):
        return payload
    with gzip.GzipFile(fileobj=BytesIO(payload)) as compressed:
        body=compressed.read(MAX_DECODED_BYTES+1)
    if len(body)>MAX_DECODED_BYTES:
        raise ValueError('Decoded message exceeds decode budget')
    return body


def consume_messages(worker, payload, room, since, acknowledge=None, *, clock=None):
    received = time.time() if clock is not None else None
    worker.diagnostics.packet()
    decoding=time.perf_counter()
    try:
        frame = payload if isinstance(payload,PushFrame) else PushFrame().parse(payload)
        if not frame.payload:
            return
        body = decode_body(frame.payload)
        response = Response().parse(body)
        headers={}
        for header in frame.headers_list:headers.setdefault(header.key,header.value)
        if clock is not None:
            clock.sample(headers.get('im-now'), response.now, received)
        if 'im-cursor' in headers:response.cursor=headers['im-cursor']
        if 'im-internal_ext' in headers:response.internal_ext=headers['im-internal_ext']
        if response.need_ack and acknowledge:
            acknowledge(frame.log_id,response.internal_ext)
    except Exception as error:
        worker.diagnostics.count('parse_errors')
        worker.record_message_failure(error,'message_decode')
        worker.log_diagnostics(type(error).__name__)
        return
    decoded=time.perf_counter()
    for event in response.messages_list:
        worker.diagnostics.event(event.method)
        try:
            worker.process(event,room,since)
        except sqlite3.Error as error:
            worker.diagnostics.count('storage_errors')
            worker.record_message_failure(error,'message_storage',event.method)
            worker.log_diagnostics(type(error).__name__)
        except Exception as error:
            worker.diagnostics.count('parse_errors')
            worker.record_message_failure(error,'message_parse',event.method)
            worker.log_diagnostics(type(error).__name__)
    worker.diagnostics.processing_batch(len(response.messages_list),len(body),
        (decoded-decoding)*1000,(time.perf_counter()-decoded)*1000)
    worker.log_diagnostics()
    return response


class MessageAPIError(RuntimeError):
    """Only categorical details escape, never a signed URL or response body."""
    def __init__(self,category,code=None):
        self.category,self.code=category,code
        super().__init__('消息接口暂不可用：'+category)






def retry_seconds(value,now=None):
    try:
        seconds=float(value)
        if math.isfinite(seconds):return max(1,seconds)
        return 60
    except (ValueError,TypeError):pass
    try:
        deadline=parsedate_to_datetime(value)
        if deadline.tzinfo is None:deadline=deadline.replace(tzinfo=timezone.utc)
        return max(1,(deadline-(now or datetime.now(timezone.utc))).total_seconds())
    except (ValueError,TypeError,OverflowError):return 60


def restriction_delay(error):
    """Platform restrictions outlive ordinary reconnect backoff."""
    response=getattr(error,'response',None)
    code=vars(error).get('code')
    status=getattr(response,'status_code',None) or getattr(error,'status_code',None) or code
    if status==429:
        headers=getattr(response,'headers',None) or getattr(error,'resp_headers',None) or {}
        return max(60,retry_seconds(headers.get('Retry-After') or headers.get('retry-after')))
    if status in {401,403} or code=='room_verification_required':return 120
    return 0




class MessageAPI:
    def __init__(self,client,room,viewer_id=None):
        self.http=client.session
        self.user_agent=client.user_agent
        self.room=dict(room)
        self.viewer_id=viewer_id or getattr(client,'viewer_id',None)
        if not self.viewer_id or not str(self.viewer_id).isdigit():
            raise MessageAPIError('未取得直播消息所需的网页身份')
        self.viewer_id=str(self.viewer_id)
        self.http.headers['Referer']=self.room['url']
        self.cursor='';self.internal_ext=''
        self.cursor_changes=0
        # A fixed Cookie header suppresses Session's newly returned cookies.
        # Preserve the supplied session while allowing ordinary Set-Cookie updates.
        header=self.http.headers.pop('Cookie','')
        order=[piece.strip().partition('=')[0] for piece in header.split(';') if '=' in piece]
        if order:client._message_cookie_order=tuple(order)
        self.cookie_order=tuple(getattr(client,'_message_cookie_order',()))
        received={(cookie.domain,cookie.path,cookie.name) for cookie in self.http.cookies}
        for piece in header.split(';'):
            name,separator,value=piece.strip().partition('=')
            # Resolve() may already have received a fresher value. Seed only
            # missing scopes from the older saved header, never overwrite it.
            if separator and name and ('.douyin.com','/',name) not in received:
                self.http.cookies.set(name,value,domain='.douyin.com',path='/')



    def parameters(self):
        browser_version=self.user_agent.removeprefix('Mozilla/')
        return {'aid':'6383','app_name':'douyin_web','browser_language':'zh-CN','browser_name':'Mozilla',
            'browser_online':'true','browser_platform':'Win32','browser_version':browser_version,
            'cookie_enabled':'true','cursor':self.cursor,'device_platform':'web','did_rule':'3',
            'endpoint':'live_pc','identity':'audience','insert_task_id':'','internal_ext':self.internal_ext,
            'live_id':'1','live_reason':'','need_persist_msg_count':'15',
            'screen_height':'1080','screen_width':'1920','support_wrds':'1','tz_name':'Asia/Shanghai',
            'version_code':'180800','room_id':self.room['room_id'],'user_unique_id':self.viewer_id}



    def websocket_url(self):
        push=DEFAULT_PUSH
        parsed=urlsplit(push)
        if parsed.scheme!='wss' or not (parsed.hostname or '').endswith('.douyin.com') or not parsed.path.startswith('/webcast/im/push/') or parsed.username or parsed.query or parsed.fragment:
            raise MessageAPIError('推送地址不受支持')
        params=self.parameters()
        params.update(webcast_sdk_version=SDK_VERSION,update_version_code=SDK_VERSION,compress='gzip',
            host='https://live.douyin.com',im_path='/webcast/im/fetch/',heartbeatDuration='0',
            cursor=self.cursor,internal_ext=self.internal_ext)
        params.pop('signature',None)
        url=push+'?'+urlencode(params)
        return url+'&signature='+websocket_signature(url)

    def websocket_cookie(self,url):
        parsed=urlsplit(url)
        request=self.http.prepare_request(requests.Request('GET','https://'+parsed.netloc+parsed.path))
        header=request.headers.get('Cookie','')
        if not self.cookie_order:return header
        order={}
        for index,name in enumerate(self.cookie_order):order.setdefault(name,index)
        pieces=[piece.strip() for piece in header.split(';') if piece.strip()]
        # Keep scoped, refreshed values from the jar, while preserving the
        # browser's saved ordering. No permanent Cookie header suppresses later
        # Set-Cookie updates; this header is rebuilt for each request.
        pieces.sort(key=lambda piece:order.get(piece.partition('=')[0],len(order)))
        return '; '.join(pieces)

    def statistics(self):
        return {'cursor_changes':self.cursor_changes,'has_cursor':bool(self.cursor),'has_internal_ext':bool(self.internal_ext)}


class MessageSocket:
    """Message-only WebSocket, real page identity and native binary heartbeats.

    An empty initial cursor is an explicit start state, never a made-up cursor.
    Subsequent reconnects can resume only real, successfully stored checkpoints.
    """
    def __init__(self,worker,client,room,since,checkpoint=None):
        self.worker,self.room,self.since=worker,room,since
        self.feed_clock = getattr(worker, 'feed_clock', None) or FeedClock()
        self.api=MessageAPI(client,room)
        self.checkpoint=checkpoint if checkpoint is not None else {}
        self.api.cursor=self.checkpoint.get('cursor','')
        self.api.internal_ext=self.checkpoint.get('internal_ext','')
        self.done=threading.Event();self.heartbeat_thread=None
        self.heartbeat_seconds=10.0;self.last_packet=time.monotonic()
        self.counters=Counter();self.socket=None
        self.close_details={'last_close_code':None,'last_close_reason_code':None,'last_error_type':None,'last_http_status':None}
        self.finish_reason=None;self.closed_recorded=False

    def statistics(self):
        return {**self.api.statistics(),'sdk_version':SDK_VERSION,'heartbeat_seconds':self.heartbeat_seconds,
            'wire':{**dict(self.counters),**self.close_details},'resumable_checkpoint':bool(self.checkpoint.get('cursor'))}

    def _close(self,ws,reason):
        if self.finish_reason != 'gift_recovery_requested':self.finish_reason=reason
        ws.close()

    def _record_closed(self,code=None):
        if self.closed_recorded:return
        self.closed_recorded=True
        if type(code) is int and 1000<=code<=4999:self.close_details['last_close_code']=code
        self.close_details['last_close_reason_code']=self.finish_reason or ('stop_requested' if self._cancelled() else 'remote_close')
        callback=getattr(self.worker,'record_diagnostic',None)
        if callback:
            try:
                callback('message_connection','closed',reason_code=self.close_details['last_close_reason_code'],
                         close_code=self.close_details['last_close_code'],http_status=self.close_details['last_http_status'],
                         error_type=self.close_details['last_error_type'],room_id=str(self.room['room_id']))
            except Exception:logging.getLogger(__name__).warning('Socket diagnostic event could not be recorded')

    def _cancelled(self):
        return self.worker.stop_event.is_set() or self.worker.reconnect.is_set()

    def _send_heartbeat(self,ws):
        ws.send(bytes(PushFrame(payload_type='hb')),websocket.ABNF.OPCODE_BINARY)
        self.counters['business_heartbeats_sent']+=1

    def _heartbeat(self,ws):
        while not self.done.wait(self.heartbeat_seconds) and not self._cancelled():
            try:
                if time.monotonic()-self.last_packet>max(60,2*self.heartbeat_seconds):
                    self.counters['packet_idle_closes']+=1;self._close(ws,'packet_idle');return
                self._send_heartbeat(ws)
            except (OSError,websocket.WebSocketException):
                self.counters['heartbeat_send_errors']+=1;self._close(ws,'heartbeat_error');return

    def _opened(self,ws):
        if self._cancelled():self._close(ws,'stop_requested');return
        self.last_packet=time.monotonic();self.worker.opened();self.counters['connections']+=1
        try:self._send_heartbeat(ws)
        except (OSError,websocket.WebSocketException):
            self.counters['heartbeat_send_errors']+=1;self._close(ws,'heartbeat_error');return
        self.heartbeat_thread=threading.Thread(target=self._heartbeat,args=(ws,),daemon=True,name='message-heartbeat')
        self.heartbeat_thread.start()

    def _received(self,ws,payload):
        received=time.perf_counter()
        if self._cancelled():
            self.counters['cancelled_frames']+=1;self._close(ws,'stop_requested');return
        self.last_packet=time.monotonic();self.counters['frames_received']+=1
        if len(payload)>MAX_DECODED_BYTES:
            self.counters['frame_decode_errors']+=1;self._close(ws,'frame_too_large');return
        try:frame=PushFrame().parse(payload)
        except Exception:
            self.counters['frame_decode_errors']+=1;return
        if frame.payload_type in {'close','reconnect'}:
            self.counters['server_control_closes']+=1;self._close(ws,'server_control');return
        if frame.payload_type not in {'','msg','hb','ack'}:
            self.counters['unknown_payload_types']+=1;return
        if not frame.payload:return
        pending=[]
        before=self.worker.diagnostics.error_counts()
        response=self.worker.consume(frame,self.room,self.since,lambda log_id,ext:pending.append((log_id,ext)))
        after=self.worker.diagnostics.error_counts()
        if response is None or after[0]>before[0] or after[1]>before[1]:
            self.counters['consumer_failures']+=1;self._close(ws,'consumer_failure');return
        # Acknowledgement follows successful storage; partial writes are safe to
        # replay through the existing combo/message deduplication rules.
        for log_id,ext in pending:
            if getattr(self.worker,'state',{}).get('status')=='offline':
                self._close(ws,'normal_down');return
            try:ws.send(bytes(PushFrame(log_id=log_id,payload_type='ack',payload=ext.encode())),websocket.ABNF.OPCODE_BINARY)
            except (OSError,websocket.WebSocketException):
                self.worker.diagnostics.acknowledgement((time.perf_counter()-received)*1000,False)
                self.counters['acknowledgement_send_errors']+=1;self._close(ws,'ack_error');return
            self.counters['acknowledgements_sent']+=1
            self.worker.diagnostics.acknowledgement((time.perf_counter()-received)*1000,True)
        if response.cursor:
            if response.cursor!=self.api.cursor:self.api.cursor_changes+=1
            self.api.cursor=response.cursor;self.checkpoint['cursor']=response.cursor
        if response.internal_ext:
            self.api.internal_ext=response.internal_ext;self.checkpoint['internal_ext']=response.internal_ext
        if response.heartbeat_duration:self.heartbeat_seconds=max(1,response.heartbeat_duration)

    def run(self):
        if self._cancelled():self.done.set();return
        url=self.api.websocket_url()
        if self._cancelled():self.done.set();return
        def failed(ws,error):
            from .diagnostic_history import error_type
            self.counters['socket_errors']+=1
            self.finish_reason='socket_error';self.close_details['last_error_type']=error_type(type(error).__name__)
            code=getattr(error,'status_code',None)
            if type(code) is int and 100<=code<=599:self.close_details['last_http_status']=code
            delay=restriction_delay(error)
            if delay:self.close_details['retry_after_seconds']=delay
            self.worker.update(last_error=type(error).__name__)
        def closed(ws,code,message):self._record_closed(code)
        self.socket=websocket.WebSocketApp(url,header={'cookie':self.api.websocket_cookie(url),'user-agent':self.api.user_agent},
            on_open=self._opened,on_message=self._received,on_error=failed,on_close=closed)
        self.worker.ws=self.socket
        try:
            if self._cancelled():self.socket.close();return
            self.socket.run_forever(origin='https://live.douyin.com',ping_interval=0)
        finally:
            self.done.set()
            self.socket.close()
            self._record_closed()
            if self.heartbeat_thread:self.heartbeat_thread.join(2)
            if self.worker.ws is self.socket:self.worker.ws=None
