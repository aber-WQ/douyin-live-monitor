"""Message-only protocol, checkpoint and failure contracts; synthetic data only."""
import json
import gzip
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
from urllib.parse import parse_qs,urlsplit

import requests
import websocket

from live_monitor.collector import RoomWorker,Monitor
from live_monitor.database import Database
from live_monitor.diagnostics import RoomDiagnostics
from live_monitor.message_api import MessageAPI,MessageSocket,MessageAPIError,decode_body,retry_seconds,restriction_delay
from live_monitor.sources import viewer_id_from_html
from live_monitor.vendor.douyin_proto import Common,GiftMessage,GiftStruct,HeadersList,Message,PushFrame,Response,User


def http_response(body=b'',status=200,headers=None):
    response=requests.Response();response.status_code=status;response._content=body
    response.headers.update(headers or {})
    return response


def room():
    return {'room_id':'800','anchor_id':'900','web_rid':'100001','nickname':'合成主播','url':'https://live.douyin.com/100001'}


def client():
    session=requests.Session();session.headers['Cookie']='sessionid=synthetic-secret'
    session.head=Mock(return_value=http_response())
    return SimpleNamespace(session=session,user_agent='Mozilla/5.0 synthetic-browser',viewer_id='123456789')


class MessageAPIContracts(unittest.TestCase):
    def test_gzip_and_plain_decode_budget_preserves_valid_payload(self):
        payload=b'fixture'*40
        compressed=gzip.compress(payload)
        with patch('live_monitor.message_api.MAX_DECODED_BYTES',len(payload)):
            self.assertEqual(decode_body(payload),payload)
            self.assertEqual(decode_body(compressed),payload)
        with patch('live_monitor.message_api.MAX_DECODED_BYTES',len(payload)-1):
            for data in (payload,compressed):
                with self.assertRaisesRegex(ValueError,'decode budget'):
                    decode_body(data)

    def test_public_resolution_failure_does_not_use_login_or_launch_a_browser(self):
        monitor=Monitor.__new__(Monitor);monitor.auth=Mock();monitor.db=Mock()
        monitor.live_status=SimpleNamespace(bind_public_client=Mock())
        with patch('live_monitor.collector.GuestDouyinClient') as source:
            source.return_value.public_room.side_effect=ValueError('synthetic unavailable metadata')
            with self.assertRaises(ValueError):monitor.add('https://live.douyin.com/100001')
        monitor.auth.credentials.assert_not_called();monitor.db.add_streamer.assert_not_called()

    def test_identity_comes_from_viewer_odin_not_anchor(self):
        props={'state':{'userStore':{'odin':{'user_unique_id':'123456789'}},'roomStore':{'anchor':{'id':'999999'}}}}
        chunk=json.dumps([1,'a:'+json.dumps(['$','$L1',None,props])])
        html='<script>self.__pace_f.push('+chunk+')</script>'
        self.assertEqual(viewer_id_from_html(html),'123456789')
        self.assertIsNone(viewer_id_from_html('<html>no viewer metadata</html>'))
        with self.assertRaises(MessageAPIError):MessageAPI(SimpleNamespace(session=requests.Session(),user_agent='fixture'),room())


    def test_malformed_optional_identity_metadata_does_not_break_room_metadata(self):
        for props in [{'state':None,'odin':None},{'state':{'userStore':None}},
                      {'state':{'userStore':{'odin':[]}}}]:
            chunk=json.dumps([1,'a:'+json.dumps(['$','$L1',None,props])])
            self.assertIsNone(viewer_id_from_html('<script>self.__pace_f.push('+chunk+')</script>'))

    def test_invalid_retry_after_is_bounded_to_a_finite_default(self):
        for value in ['nan','inf','-inf','not-a-date',None]:
            self.assertEqual(retry_seconds(value),60)
            error=requests.HTTPError(response=http_response(status=429,headers={'Retry-After':value}));self.assertEqual(restriction_delay(error),60)





    def test_socket_resume_uses_real_checkpoint_and_rejects_foreign_push_origin(self):
        api=MessageAPI(client(),room());api.cursor='real-checkpoint';api.internal_ext='real-state'
        with patch('live_monitor.message_api.websocket_signature',return_value='synthetic-signature'):
            parsed=parse_qs(urlsplit(api.websocket_url()).query)
        self.assertEqual(parsed['cursor'],['real-checkpoint']);self.assertEqual(parsed['webcast_sdk_version'],['1.0.15'])
        bad_push=patch('live_monitor.message_api.DEFAULT_PUSH','wss://foreign.invalid/steal')
        with bad_push,patch('live_monitor.message_api.websocket_signature') as sign:
            with self.assertRaises(MessageAPIError):api.websocket_url()
        sign.assert_not_called()

    def test_cookie_jar_allows_updated_session_cookies_without_a_fixed_header(self):
        source=client();api=MessageAPI(source,room())
        source.session.cookies.set('sessionid','updated-synthetic',domain='.douyin.com',path='/')
        self.assertNotIn('Cookie',source.session.headers)
        self.assertIn('sessionid=updated-synthetic',api.websocket_cookie('wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/'))
        self.assertNotIn('sessionid',api.websocket_cookie('wss://foreign.invalid/'))

    def test_metadata_response_cookie_is_not_replaced_by_the_older_saved_header(self):
        source=client()
        # Resolve() may already have received a newer Set-Cookie from the site.
        source.session.cookies.set('sessionid','network-refreshed-synthetic',domain='.douyin.com',path='/')
        api=MessageAPI(source,room())
        header=api.websocket_cookie('wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/')
        self.assertIn('sessionid=network-refreshed-synthetic',header)
        self.assertNotIn('sessionid=synthetic-secret',header)

    def test_browser_cookie_order_survives_metadata_updates_and_reinitialization(self):
        source=client();source.session.headers['Cookie']+='; ttwid=older-synthetic'
        source.session.cookies.set('ttwid','network-refreshed',domain='.douyin.com',path='/')
        MessageAPI(source,room())
        api=MessageAPI(source,room())
        self.assertEqual(api.websocket_cookie('wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/'),
            'sessionid=synthetic-secret; ttwid=network-refreshed')




class MessageSocketContracts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=Database(self.temp.name)
        identifier=self.db.add_streamer(room());self.db.set_gift_scope(identifier,'room')
        since=self.db.open_session(identifier,'800')
        w=RoomWorker.__new__(RoomWorker);w.manager=SimpleNamespace(db=self.db);w.streamer={'id':identifier,'web_rid':'100001'}
        w.state={'gift_scope':'room'};w.lock=threading.RLock();w.stop_event=threading.Event();w.reconnect=threading.Event()
        w.diagnostics=RoomDiagnostics();w.last_diagnostic_log=time.time()+100000;w.transport='message-only-test';w.ws=None;w.browser_page=None
        self.worker=w;self.stream=MessageSocket(w,client(),room(),since);self.ws=Mock()

    def tearDown(self):
        self.stream.done.set();self.worker.close();self.db.close();self.temp.cleanup()

    def payload(self):
        gift=GiftMessage(common=Common(msg_id=1,room_id=800,create_time=int(time.time())+1),gift_id=7,
            gift=GiftStruct(id=7,name='合成礼物',type=4,diamond_count=100),user=User(id=42),to_user=User(id=900),total_count=2)
        response=Response(messages_list=[Message(method='WebcastGiftMessage',msg_id=1,payload=bytes(gift))],
            cursor='body-cursor',internal_ext='body-ack',need_ack=True)
        return bytes(PushFrame(log_id=77,payload_type='msg',payload=bytes(response),headers_list=[
            HeadersList(key='im-cursor',value='header-cursor'),HeadersList(key='im-internal_ext',value='header-ack')]))

    def test_binary_business_heartbeat_matches_native_wire_protocol(self):
        self.stream._send_heartbeat(self.ws)
        payload,opcode=self.ws.send.call_args.args
        self.assertEqual(opcode,websocket.ABNF.OPCODE_BINARY)
        self.assertEqual(PushFrame().parse(payload).payload_type,'hb')

    def test_successful_storage_precedes_ack_and_uses_frame_header_state(self):
        def inspect(payload,opcode):
            self.assertEqual(self.db.gift_summary(self.worker.streamer['id'],'800')[0]['quantity'],2)
        self.ws.send.side_effect=inspect
        self.stream._received(self.ws,self.payload())
        ack=PushFrame().parse(self.ws.send.call_args.args[0])
        self.assertEqual((ack.log_id,ack.payload_type,ack.payload),(77,'ack',b'header-ack'))
        self.assertEqual(self.stream.checkpoint,{'cursor':'header-cursor','internal_ext':'header-ack'})
        report=self.worker.diagnostics.snapshot()
        self.assertEqual(report['message_pipeline']['acks_sent'],1)
        self.assertEqual(report['message_pipeline']['events'],1)
        self.assertGreaterEqual(report['message_pipeline']['ack_ms_max'],0)
        self.assertEqual(report['gift_pipeline']['standard']['stored_quantity'],2)

    def test_storage_failure_does_not_ack_or_commit_and_replay_is_deduplicated(self):
        with patch.object(self.db,'gift',side_effect=sqlite3.OperationalError('synthetic storage failure')):
            self.stream._received(self.ws,self.payload())
        self.ws.send.assert_not_called();self.ws.close.assert_called_once();self.assertFalse(self.stream.checkpoint)
        self.assertNotIn('acks_sent',self.worker.diagnostics.snapshot()['message_pipeline'])
        self.stream._received(self.ws,self.payload());self.stream._received(self.ws,self.payload())
        self.assertEqual(self.db.gift_summary(self.worker.streamer['id'],'800')[0]['quantity'],2)

    def test_ack_send_failure_does_not_commit_checkpoint(self):
        self.ws.send.side_effect=OSError('synthetic disconnect')
        self.stream._received(self.ws,self.payload())
        self.ws.close.assert_called_once();self.assertFalse(self.stream.checkpoint)
        self.assertEqual(self.worker.diagnostics.snapshot()['message_pipeline']['ack_send_failures'],1)

    def test_optional_malformed_light_signal_cannot_reject_committed_standard_frame(self):
        frame=PushFrame().parse(self.payload());body=Response().parse(frame.payload)
        body.messages_list.append(Message(method='WebcastLightGiftMessage',payload=b'\x0a\x7fbroken'))
        frame.payload=bytes(body)
        with patch('live_monitor.gift_wire.light_metadata',side_effect=RuntimeError('optional decoder failure')):
            self.stream._received(self.ws,bytes(frame))
        report=self.worker.diagnostics.snapshot()
        self.assertEqual((report['parse_errors'],report['storage_errors']),(0,0))
        self.assertEqual(report['gift_pipeline']['light']['diagnostic_decode_failed'],1)
        self.assertEqual(report['stored_quantity'],2)
        self.assertEqual(report['message_pipeline']['acks_sent'],1)
        self.assertEqual(self.stream.checkpoint['cursor'],'header-cursor')

    def test_server_close_payload_ends_socket_without_decoding_it_as_a_gift(self):
        self.stream._received(self.ws,bytes(PushFrame(payload_type='close',payload=b'not-a-response')))
        self.ws.close.assert_called_once();self.ws.send.assert_not_called()
        self.assertEqual(self.worker.diagnostics.snapshot()['parse_errors'],0)

    def test_server_business_heartbeat_duration_is_in_seconds(self):
        payload=bytes(PushFrame(payload_type='msg',payload=bytes(Response(cursor='next',heartbeat_duration=30))))
        self.stream._received(self.ws,payload)
        self.assertEqual(self.stream.heartbeat_seconds,30)

    def test_shorter_server_heartbeat_interval_is_honored(self):
        payload=bytes(PushFrame(payload_type='msg',payload=bytes(Response(cursor='next',heartbeat_duration=5))))
        self.stream._received(self.ws,payload)
        self.assertEqual(self.stream.heartbeat_seconds,5)

    def test_session_renewal_during_signing_prevents_socket_creation(self):
        def changed_session():
            self.worker.reconnect.set()
            return 'wss://synthetic.invalid/not-sent'
        with patch.object(self.stream.api,'websocket_url',side_effect=changed_session),patch('live_monitor.message_api.websocket.WebSocketApp') as socket:
            self.stream.run()
        socket.assert_not_called()

    def test_cancelled_session_does_not_open_or_store_queued_frames(self):
        self.worker.reconnect.set()
        self.stream._opened(self.ws)
        self.stream._received(self.ws,self.payload())
        self.assertEqual(self.worker.diagnostics.snapshot()['connections'],0)
        self.assertEqual(self.db.gift_records(self.worker.streamer['id'])['total'],0)
        self.assertIsNone(self.stream.heartbeat_thread)
        self.ws.send.assert_not_called()

    def test_recovery_reopens_empty_checkpoint_and_counts_only_new_combo_progress(self):
        worker=self.worker
        worker.transport='message_ws';worker.state.update(status='live',room_id='800')
        worker.message_checkpoint=self.stream.checkpoint;worker.message_checkpoint_key=('800',0)
        worker.message_socket=self.stream;worker.ws=self.ws
        worker.diagnostics.opened()
        def progress(n,msg):
            frame=PushFrame().parse(self.payload());response=Response().parse(frame.payload)
            event=response.messages_list[0];gift=GiftMessage().parse(event.payload)
            gift.group_id=77;gift.total_count=n;gift.common.msg_id=msg
            event.msg_id=msg;event.payload=bytes(gift);frame.payload=bytes(response)
            return bytes(frame)
        first=progress(2,1)
        self.stream._received(self.ws,first)
        monitor=Monitor.__new__(Monitor);monitor.lock=threading.RLock();monitor.settings_lock=threading.RLock()
        monitor.workers={worker.streamer['id']:worker};monitor.cache_at=1
        # Automatic entry now enforces the same existing quiet/grace budget as
        # the scheduler. This protocol test starts from an eligible observation.
        counters = dict(worker.diagnostics.snapshot(), connected_at=time.time()-200,
                        last_gift_message_at=time.time()-200, last_packet_at=time.time())
        with patch.object(worker.diagnostics, 'snapshot', return_value=counters):
            monitor.reconnect_gifts(worker.streamer['id'],automatic=True)
        self.assertEqual(worker.message_checkpoint,{})
        self.assertEqual(self.stream.finish_reason,'gift_recovery_requested')
        self.stream._received(self.ws,progress(9,3))
        self.assertEqual(self.db.gift_totals(worker.streamer['id'],'800')['quantity'],2)
        worker.reconnect.clear()
        stream=MessageSocket(worker,client(),room(),self.stream.since,worker.message_checkpoint)
        self.assertEqual((stream.api.cursor,stream.api.internal_ext),('',''))
        worker.diagnostics.opened()
        stream._received(self.ws,first)
        last=worker.diagnostics.recovery_snapshot()['last_request']
        self.assertIn('first_standard_gift_at',last)
        self.assertNotIn('first_stored_gift_at',last)
        stream._received(self.ws,progress(3,2))
        self.assertEqual(self.db.gift_totals(worker.streamer['id'],'800')['quantity'],3)
        self.assertIn('first_stored_gift_at',worker.diagnostics.recovery_snapshot()['last_request'])


if __name__=='__main__':unittest.main()
