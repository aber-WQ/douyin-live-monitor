"""Failure provenance, restart history and credential-free support exports."""
import json,logging,tempfile,threading,time,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

import requests
import websocket

from live_monitor.auth import AuthManager
from live_monitor.collector import Monitor
from live_monitor.database import Database
from live_monitor.diagnostic_history import DiagnosticHistory,PREFIX,safe_trace,safe_event
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.message_api import MessageSocket
from live_monitor.sources import DouyinClient,RoomResolutionError
from test_room_resolution import response,html_room,enter
from test_live_status import target,live_room
from test_message_api import client as message_client


SECRET='sessionid=synthetic-private-cookie&signature=synthetic-signed-query'


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.c=DouyinClient(SECRET,'fixture')
        self.sign=patch('live_monitor.sources.signed_params',side_effect=lambda p,ua:{**p,'a_bogus':SECRET});self.sign.start()
    def tearDown(self):self.sign.stop();self.c.close()

    def test_empty_api_and_missing_page_keep_two_distinct_safe_failures(self):
        self.c.session.get=Mock(side_effect=[response(''),response('<html>'+SECRET+'</html>')])
        with self.assertRaises(RoomResolutionError) as error:self.c.detect_live_status(target())
        self.assertEqual(error.exception.code,'room_metadata_unavailable')
        trace=safe_trace(self.c.resolution)
        self.assertEqual(trace['requests'][0]['parse'],'empty_body')
        self.assertEqual(trace['requests'][1]['parse'],'metadata_missing')
        self.assertEqual([r['http_status'] for r in trace['requests']],[200,200])
        self.assertEqual(trace['requests'][1]['body_kind'],'html')
        self.assertNotIn(SECRET,json.dumps(trace));self.assertNotIn('a_bogus',json.dumps(trace))
        self.assertEqual(len(trace['trace_id']),12)

    def test_verification_and_rate_limit_are_distinguishable_without_body(self):
        self.c.session.get=Mock(side_effect=[response(''),response('<title>验证码中间页</title>'+SECRET)])
        with self.assertRaises(RoomResolutionError):self.c.detect_live_status(target())
        self.assertEqual(safe_trace(self.c.resolution)['requests'][-1]['parse'],'verification_page')
        self.c.session.get=Mock(return_value=response(SECRET,429,{'Retry-After':'180','Set-Cookie':SECRET}))
        with self.assertRaises(requests.HTTPError):self.c.detect_live_status(target())
        trace=safe_trace(self.c.resolution)
        self.assertEqual(trace['primary_reason'],'http_429');self.assertEqual(trace['requests'][0]['http_status'],429)
        self.assertEqual(self.c.session.get.call_count,1);self.assertNotIn(SECRET,json.dumps(trace))

    def test_network_timeout_and_signature_failure_show_their_stage(self):
        self.c.session.get=Mock(side_effect=requests.ReadTimeout(SECRET))
        with self.assertRaises(requests.ReadTimeout):self.c.detect_live_status(target())
        trace=safe_trace(self.c.resolution)
        self.assertTrue(all(r['error_type']=='ReadTimeout' for r in trace['requests']))
        self.assertNotIn(SECRET,json.dumps(trace))
        with patch('live_monitor.sources.signed_params',side_effect=RuntimeError(SECRET)):
            with self.assertRaises(RuntimeError):self.c.detect_live_status(target())
        trace=safe_trace(self.c.resolution)
        self.assertEqual(trace['stage'],'status_signature');self.assertEqual(trace['requests'],[])

    def test_resolution_share_token_and_cookie_are_never_exported(self):
        self.c.session.get=Mock(side_effect=[response('',302,{'Location':'https://live.douyin.com/100001?token='+SECRET}),response(html_room())])
        self.c.resolve('https://v.douyin.com/private-share-token/')
        trace=json.dumps(safe_trace(self.c.resolution))
        self.assertNotIn(SECRET,trace);self.assertNotIn('private-share-token',trace);self.assertNotIn('token=',trace)
        self.assertIn('fixed_room',trace)


class HistoryTests(unittest.TestCase):
    def test_strict_schema_drops_raw_secrets_and_bounds_steps(self):
        trace=safe_trace({'stage':'status_api','Cookie':SECRET,'response':SECRET,'requests':[
            {'stage':'status_page','http_status':200,'body_bytes':12,'body':SECRET,'url':SECRET,'parse':'metadata_missing'}]*100})
        self.assertEqual(len(trace['requests']),10)
        event=safe_event({'phase':'status_check','outcome':'failed','reason_code':SECRET,'message':SECRET,'trace':trace,'at':float('nan')})
        self.assertNotIn(SECRET,json.dumps(event));self.assertNotIn('at',event)
        self.assertIsNone(safe_event({'phase':[],'outcome':'failed'}))
        self.assertEqual(safe_trace({'stage':[],'source':{},'requests':[None,{'host':[]}]}),{'requests':[{}]})
        self.assertEqual(safe_trace({'started_at':10**1000,'http_requests':float('inf')}),{})

    def test_event_ring_and_repeat_logging_are_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            h=DiagnosticHistory(directory);h.logger=Mock()
            for _ in range(100):h.record(phase='status_check',outcome='unknown',streamer_id='a',reason_code='room_metadata_unavailable')
            self.assertEqual(len(h.events),1);self.assertEqual(h.recent()[0]['repeat_count'],100)
            self.assertEqual(h.logger.info.call_count,1)
            for n in range(300):h.record(phase='lifecycle',outcome='started',streamer_id='room_'+str(n))
            self.assertEqual(len(h.events),200)

    def test_failure_recovery_failure_keeps_transition_order(self):
        with tempfile.TemporaryDirectory() as directory:
            h=DiagnosticHistory(directory);h.logger=Mock()
            for outcome in ['unknown','live','unknown']:
                h.record(phase='status_check',outcome=outcome,streamer_id='a',reason_code='room_metadata_unavailable' if outcome=='unknown' else None)
            self.assertEqual([e['outcome'] for e in h.recent()],['unknown','live','unknown'])
            self.assertEqual(h.logger.info.call_count,3)

    def test_different_failure_evidence_is_not_coalesced(self):
        with tempfile.TemporaryDirectory() as directory:
            h=DiagnosticHistory(directory);h.logger=Mock()
            for parse in ['empty_body','invalid_json','invalid_json']:
                h.record(phase='status_check',outcome='unknown',streamer_id='a',reason_code='room_metadata_unavailable',
                         trace={'stage':'status_api','requests':[{'http_status':200,'parse':parse}]})
            events=h.recent()
            self.assertEqual(len(events),2)
            self.assertEqual([e['repeat_count'] for e in events],[1,2])
            self.assertEqual(h.logger.info.call_count,2)

    def test_restart_loads_only_safe_recent_structured_lines_not_raw_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)/'logs';folder.mkdir()
            now=time.time()
            lines=['raw Cookie: '+SECRET,
                PREFIX+json.dumps({'phase':'status_check','outcome':'unknown','at':now-9*86400,'last_at':now,'streamer_id':'a','message':SECRET,'reason_code':'room_metadata_unavailable'}),
                PREFIX+json.dumps({'phase':'status_check','outcome':'unknown','at':now-10*86400,'last_at':now-9*86400,'streamer_id':'expired'}),
                PREFIX+json.dumps({'phase':[],'outcome':'unknown','at':now})]
            (folder/'monitor.log').write_text('\n'.join(lines),'utf-8')
            h=DiagnosticHistory(directory);events=h.recent()
            self.assertEqual(len(events),1);self.assertEqual(events[0]['streamer_id'],'a')
            self.assertNotIn(SECRET,json.dumps(events))

    def test_authentication_transitions_and_new_generations_are_not_coalesced(self):
        with tempfile.TemporaryDirectory() as directory:
            h=DiagnosticHistory(directory);h.logger=Mock()
            for state,generation in [('checking',1),('unknown',1),('valid',1),('valid',2)]:
                h.record(phase='lifecycle',outcome='unknown' if state!='valid' else 'success',
                         reason_code='authentication_changed',auth_state=state,auth_generation=generation)
            self.assertEqual([(e['auth_state'],e['auth_generation']) for e in h.recent()],
                             [('checking',1),('unknown',1),('valid',1),('valid',2)])

    def test_diagnostic_sink_failure_does_not_stop_collection_logic(self):
        with tempfile.TemporaryDirectory() as directory:
            h=DiagnosticHistory(directory);h.logger=Mock();h.logger.info.side_effect=OSError('synthetic disk failure')
            h.record(phase='message_connection',outcome='closed',reason_code='remote_close')
            self.assertEqual(len(h.recent()),1);self.assertEqual(h.context()['diagnostic_sink_errors'],1)


class WatcherSupportTests(unittest.TestCase):
    def setUp(self):
        self.auth=SimpleNamespace(status=lambda:{'state':'valid','generation':1},credentials=lambda:(SECRET,'fixture'))
        self.events=[]
        self.w=LiveStatusWatcher(Mock(),lambda _:None,spacing=0,event_sink=lambda **e:self.events.append(e))
        self.w.sync([target()])
    def tearDown(self):self.w.stop()

    def test_failure_trace_survives_recovery_but_is_not_in_routine_state(self):
        source=Mock();source.resolution={'stage':'status_page','http_requests':2,'requests':[{'http_status':200,'body_bytes':0,'body':SECRET}]}
        source.detect_live_status.side_effect=RoomResolutionError('room_metadata_unavailable')
        with patch('live_monitor.live_status.GuestDouyinClient',return_value=source):self.w.check(self.w.take())
        self.w.entries['a']['due']=0
        source.detect_live_status.side_effect=None;source.detect_live_status.return_value=live_room();source.resolution={'stage':'ready','source':'room_enter'}
        with patch('live_monitor.live_status.GuestDouyinClient',return_value=source):self.w.check(self.w.take())
        current=self.w.snapshot('a');full=self.w.snapshot('a',include_trace=True)
        self.assertEqual(current['stream_status'],'live');self.assertNotIn('last_failure',current)
        self.assertEqual(full['last_failure']['reason_code'],'room_metadata_unavailable')
        self.assertEqual(full['last_failure']['trace']['requests'][0]['body_bytes'],0)
        self.assertEqual(self.w.statistics()['checks_started'],2);self.assertEqual(self.w.statistics()['checks_finished'],2)
        self.assertEqual(self.w.statistics()['checks_failed'],1);self.assertNotIn(SECRET,json.dumps(full))

    def test_discarded_result_is_counted_and_not_applied(self):
        job=self.w.take();self.w.mark_ended('a')
        source=Mock(resolution={'stage':'ready','source':'room_enter'});source.detect_live_status.return_value=live_room()
        with patch('live_monitor.live_status.GuestDouyinClient',return_value=source):self.w.check(job)
        self.assertEqual(self.w.statistics()['responses_discarded'],1)
        self.assertEqual(self.events[-1]['outcome'],'discarded');self.assertEqual(self.w.snapshot('a')['stream_status'],'offline')


class SocketSupportTests(unittest.TestCase):
    def test_message_failure_reports_method_and_sqlite_code_without_row_contents(self):
        import sqlite3
        from live_monitor.collector import RoomWorker
        w=RoomWorker.__new__(RoomWorker);w.manager=SimpleNamespace(record_diagnostic=Mock());w.streamer={'id':'a'};w.state={'room_id':'801'}
        error=sqlite3.OperationalError(SECRET);error.sqlite_errorcode=sqlite3.SQLITE_BUSY
        for _ in range(100):w.record_message_failure(error,'message_storage','WebcastGiftMessage')
        self.assertEqual(w.last_message_failure['sqlite_code'],sqlite3.SQLITE_BUSY)
        self.assertEqual(w.last_message_failure['method'],'WebcastGiftMessage')
        w.manager.record_diagnostic.assert_called_once();self.assertNotIn(SECRET,json.dumps(w.last_message_failure))
        error.sqlite_errorcode=sqlite3.SQLITE_FULL
        w.record_message_failure(error,'message_storage','WebcastGiftMessage')
        self.assertEqual(w.manager.record_diagnostic.call_count,2)
        self.assertEqual(w.manager.record_diagnostic.call_args.kwargs['sqlite_code'],sqlite3.SQLITE_FULL)

    def test_frame_decode_failure_is_categorized_and_does_not_escape_consumer(self):
        from live_monitor.collector import RoomWorker
        from live_monitor.diagnostics import RoomDiagnostics
        from live_monitor.vendor.douyin_proto import PushFrame
        w=RoomWorker.__new__(RoomWorker);w.manager=SimpleNamespace(record_diagnostic=Mock());w.streamer={'id':'a'};w.state={'room_id':'801'}
        w.diagnostics=RoomDiagnostics();w.log_diagnostics=Mock()
        w.consume(bytes(PushFrame(payload=b'\x1f\x8bmalformed synthetic data')),live_room(),time.time())
        self.assertEqual(w.diagnostics.snapshot()['parse_errors'],1)
        self.assertEqual(w.last_message_failure['phase'],'message_decode')

    def test_close_code_and_http_error_are_kept_without_remote_reason(self):
        worker=SimpleNamespace(stop_event=threading.Event(),reconnect=threading.Event(),update=Mock(),record_diagnostic=Mock(),ws=None)
        stream=MessageSocket(worker,message_client(),live_room(),time.time())
        def create(*args,**kwargs):
            socket=Mock()
            def run(**unused):
                kwargs['on_error'](socket,websocket.WebSocketBadStatusException(SECRET,status_code=403))
                kwargs['on_close'](socket,1008,SECRET)
            socket.run_forever.side_effect=run;return socket
        with patch.object(stream.api,'websocket_url',return_value='wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/'),patch('live_monitor.message_api.websocket.WebSocketApp',side_effect=create):stream.run()
        wire=stream.statistics()['wire']
        self.assertEqual(wire['last_close_code'],1008);self.assertEqual(wire['last_http_status'],403)
        self.assertEqual(wire['last_close_reason_code'],'socket_error')
        self.assertNotIn(SECRET,json.dumps(wire));worker.record_diagnostic.assert_called_once();self.assertIsNone(worker.ws)


class ReportAndRecoveryTests(unittest.TestCase):
    def test_report_distinguishes_client_build_from_backend_and_omitted_old_clients(self):
        from fastapi.testclient import TestClient
        from live_monitor.app import create_app
        from live_monitor import __version__
        with tempfile.TemporaryDirectory() as directory:
            with patch('live_monitor.app.Monitor') as m:
                m.return_value.diagnostics_report.side_effect=lambda:{'version':__version__,'runtime':{}}
                with TestClient(create_app(directory,18830)) as client:
                    headers={'Host':'127.0.0.1'}
                    report=client.get('/api/diagnostics?client_version=0.2.7',headers=headers).json()
                    self.assertFalse(report['runtime']['client_build_matches_backend'])
                    self.assertEqual(report['runtime']['server_port'],18830)
                    self.assertIsNone(client.get('/api/diagnostics',headers=headers).json()['runtime']['client_build_matches_backend'])
                    self.assertEqual(client.get('/api/diagnostics?client_version=bad',headers=headers).status_code,422)

    def test_duplicate_aliases_are_reported_and_database_is_not_merged(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(directory)
            try:
                first=db.add_streamer({**target(),'web_rid':'100001','url':'https://live.douyin.com/100001'})
                with db.connection:
                    db.connection.execute("INSERT INTO streamers(id,web_rid,anchor_id,nickname,url,created_at) VALUES ('legacy-alias','100002',?,'legacy','https://live.douyin.com/100002',?)",(target()['anchor_id'],time.time()+1))
                ids=[first,'legacy-alias']
                m=Monitor.__new__(Monitor);m.db=db;m.workers={};m.lock=threading.RLock();m.auth=SimpleNamespace(status=lambda:{'state':'valid','generation':1})
                m.browser=SimpleNamespace(statistics=lambda:{'process_launches':0});m.collection_settings=lambda:{'max_rooms':5}
                m.diagnostic_history=DiagnosticHistory(directory)
                report=m.diagnostics_report()
                self.assertEqual(report['diagnostic_schema_version'],2)
                self.assertEqual(set(report['duplicate_anchor_entries'][0]['streamer_ids']),set(ids))
                self.assertEqual(len(db.streamers()),2);self.assertNotIn(SECRET,json.dumps(report))
            finally:db.close()

    def test_guest_verification_does_not_steer_account_login_but_account_failure_does(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(directory)
            try:
                ids=[db.add_streamer({**target(),'anchor_id':str(index+900),'web_rid':rid,'url':'https://live.douyin.com/'+rid}) for index,rid in enumerate(['100001','100002'])]
                m=Monitor.__new__(Monitor);m.db=db;m.lock=threading.RLock();m.cache_at=0
                m.auth=SimpleNamespace(login_thread=None,status=lambda:{'state':'valid','generation':1},begin_login=Mock())
                m.browser=Mock();m.workers={s['id']:SimpleNamespace(streamer=s,state={}) for s in db.streamers()}
                m.live_status=LiveStatusWatcher(Mock(),lambda _:None);m.live_status.sync(db.streamers())
                m.live_status.entries[ids[1]]['check']['error_code']='guest_verification_required'
                m.begin_login()
                m.auth.begin_login.assert_called_once_with('https://live.douyin.com/100001')
                m.auth.begin_login.reset_mock();m.workers[ids[1]].state['last_error_code']='room_verification_required'
                m.begin_login();m.auth.begin_login.assert_called_once_with('https://live.douyin.com/100002');m.live_status.stop()
            finally:db.close()


if __name__=='__main__':unittest.main()
