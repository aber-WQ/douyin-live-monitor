"""Credential-free fixtures for metadata recovery, current streams and safe errors."""
import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from live_monitor.collector import RoomWorker, Monitor
from live_monitor.database import Database
from live_monitor.sources import DouyinClient, RoomResolutionError, room_from_enter
from live_monitor.vendor.douyin_proto import Common, GiftMessage, GiftStruct, Message, PushFrame, Response, User
import time


URL = 'https://live.douyin.com/100001'


@contextmanager
def fixture_db():
    with tempfile.TemporaryDirectory() as directory:
        db=Database(directory)
        db.set_setting('collection',{'transport':'message_ws','max_rooms':5})
        try:yield db
        finally:db.close()


def hydration(props):
    chunk=json.dumps([1,'a:'+json.dumps(['$','$L1',None,props])])
    return '<script>self.__pace_f.push('+chunk+')</script>'


def html_room(room_id='801',status=2,anchor='900',viewer=True):
    props={'state':{'roomStore':{'roomInfo':{'roomId':room_id,'web_rid':'100001',
           'room':{'status':status},'anchor':{'id_str':anchor,'nickname':'合成主播'}}}}}
    if viewer:props['odin']={'user_unique_id':'123456789'}
    return hydration(props)


def enter(room_id='801',status=2,anchor='900'):
    return {'status_code':0,'data':{'room_status':0,'user':{'id_str':anchor,'nickname':'合成主播'},
            'data':[{'id_str':room_id,'status':status,'title':'fixture','owner':{'id_str':anchor},
                     'user_count_str':'1.1万'}]}}


def response(body,status=200,headers=None):
    result=requests.Response();result.status_code=status
    result._content=(json.dumps(body) if isinstance(body,dict) else body).encode()
    result.headers.update(headers or {})
    return result


class RoomResolutionTests(unittest.TestCase):
    def setUp(self):
        self.client=DouyinClient('sessionid=synthetic-private','fixture')
        self.sign=patch('live_monitor.sources.signed_params',side_effect=lambda p,ua:p)
        self.sign.start()

    def tearDown(self):
        self.sign.stop();self.client.close()

    def test_normal_page_adds_no_requests_and_uses_current_room(self):
        self.client.session.get=Mock(return_value=response(html_room()))
        room=self.client.resolve(URL,expected_anchor_id='900')
        self.assertEqual(room['room_id'],'801')
        self.assertEqual(self.client.viewer_id,'123456789')
        self.assertEqual(self.client.session.get.call_count,1)
        self.assertEqual(self.client.resolution['source'],'room_page')

    def test_stale_mobile_share_follows_stable_host_instead_of_old_stream(self):
        mobile=hydration({'data':{'room':{'idStr':'800','status':4,
                         'owner':{'idStr':'900','webRid':'100001','nickname':'合成主播'}}}})
        self.client.session.get=Mock(side_effect=[response(mobile),response(html_room('801'))])
        room=self.client.resolve('https://webcast.amemv.com/douyin/webcast/reflow/800')
        self.assertEqual((room['room_id'],room['url'],room['status']),('801',URL,2))
        self.assertEqual(self.client.session.get.call_args_list[1].args[0],URL)
        self.assertEqual(self.client.viewer_id,'123456789')

    def test_metadata_failure_recovers_once_with_json_and_real_viewer_identity(self):
        viewer=hydration({'odin':{'user_unique_id':'123456789'}})
        self.client.session.get=Mock(side_effect=[response('<html>changed layout</html>'),response(enter()),response(viewer)])
        room=self.client.resolve(URL,expected_anchor_id='900')
        self.assertEqual((room['room_id'],room['online']),('801',None))
        expected={'stage':'ready','http_requests':3,'source':'room_enter','has_viewer':True,'http_status':200,'room_status':2}
        self.assertEqual({k:self.client.resolution[k] for k in expected},expected)
        self.assertEqual(len(self.client.resolution['requests']),3)
        self.assertEqual(self.client.resolution['requests'][0]['parse'],'metadata_missing')
        self.assertEqual(self.client.viewer_id,'123456789')
        self.assertEqual(self.client.session.get.call_args_list[1].kwargs['params']['web_rid'],'100001')
        self.assertNotIn('room_id_str',self.client.session.get.call_args_list[1].kwargs['params'])

    def test_fallback_reuses_identity_already_in_the_page(self):
        self.client.session.get=Mock(side_effect=[response(hydration({'odin':{'user_unique_id':'123456789'}})),response(enter())])
        self.client.resolve(URL)
        self.assertEqual(self.client.session.get.call_count,2)

    def test_offline_requires_explicit_room_status_not_empty_or_recommendations(self):
        self.client.session.get=Mock(side_effect=[response('<html>empty</html>'),response(enter(status=4))])
        self.assertEqual(self.client.resolve(URL)['status'],4)
        self.assertEqual(self.client.session.get.call_count,2)
        for body in [None,{}, {'status_code':0,'data':{'similar_rooms':[{'id_str':'999'}],'room_status':2}}]:
            with self.assertRaises(RoomResolutionError):room_from_enter(body,'100001')
        self.assertIsNone(room_from_enter(enter(status=None),'100001')['status'])

    def test_unknown_identity_or_cross_anchor_is_not_used(self):
        for body in [enter(anchor='901'),enter()]:
            self.client.session.get=Mock(side_effect=[response('<html>empty</html>'),response(body),response('<html>no viewer</html>')])
            with self.assertRaises(RoomResolutionError) as error:self.client.resolve(URL,expected_anchor_id='900')
            self.assertEqual(error.exception.code,'room_identity_mismatch' if body['data']['user']['id_str']=='901' else 'viewer_identity_unavailable')
        self.assertIsNone(self.client.viewer_id)

    def test_verification_and_http_errors_do_not_start_fallback_or_retry_loop(self):
        self.client.session.get=Mock(return_value=response('<title>验证码中间页</title>'))
        with self.assertRaises(RoomResolutionError) as error:self.client.resolve(URL)
        self.assertEqual(error.exception.code,'room_verification_required')
        self.assertEqual(self.client.session.get.call_count,1)
        self.client.session.get=Mock(return_value=response('rate limited',429))
        with self.assertRaises(requests.HTTPError):self.client.resolve(URL)
        self.assertEqual(self.client.session.get.call_count,1)

    def test_empty_fallback_is_unknown_and_diagnostic_never_contains_response(self):
        self.client.session.get=Mock(side_effect=[response('<html>synthetic-private</html>'),response('synthetic-private')])
        with self.assertRaises(RoomResolutionError) as error:self.client.resolve(URL)
        self.assertEqual(error.exception.code,'room_metadata_unavailable')
        self.assertEqual(self.client.resolution['stage'],'room_enter')
        self.assertNotIn('synthetic-private',json.dumps(self.client.resolution)+str(error.exception))
        self.assertEqual(self.client.session.get.call_count,2)

    def test_cancellation_stops_before_next_request_and_redirect_stays_on_douyin(self):
        self.client.cancelled=lambda:True
        self.client.session.get=Mock()
        with self.assertRaises(RuntimeError):self.client.resolve(URL)
        self.client.session.get.assert_not_called()
        self.client.cancelled=lambda:False
        self.client.session.get=Mock(return_value=response('',302,{'Location':'https://foreign.invalid/secret'}))
        with self.assertRaises(ValueError):self.client.resolve(URL)
        self.assertEqual(self.client.session.get.call_count,1)

    def test_retry_does_not_reuse_stale_identity(self):
        self.client.session.get=Mock(return_value=response(html_room()))
        self.client.resolve(URL)
        self.client.session.get=Mock(side_effect=[response('<html>empty</html>'),response(enter()),response('<html>no viewer</html>')])
        with self.assertRaises(RoomResolutionError):self.client.resolve(URL)
        self.assertIsNone(self.client.viewer_id)


class RoomWorkerRecoveryTests(unittest.TestCase):
    def test_failed_metadata_is_retried_by_shared_dispatch_then_stores_gift(self):
        from monitor_fixture import fixture_monitor,confirm,until,ROOM
        with fixture_monitor() as (m,key):
            confirm(m,key);source=Mock(resolution={'stage':'room_enter'})
            source.prepare_live_room.side_effect=[RoomResolutionError('room_metadata_unavailable'),ROOM]
            def receive():
                worker=m.workers[key];worker.opened()
                gift=GiftMessage(common=Common(room_id=801,msg_id=1,create_time=int(time.time())+1),gift_id=10,
                    gift=GiftStruct(id=10,name='合成礼物',diamond_count=100),total_count=2,user=User(id=1),to_user=User(id=900))
                worker.process(Message(method='WebcastGiftMessage',payload=bytes(gift)),ROOM,worker.state['monitor_since'])
                worker.stop_event.set()
            socket=Mock();socket.run.side_effect=receive
            with patch('live_monitor.collector.DouyinClient',return_value=source),patch('live_monitor.collector.MessageSocket',return_value=socket):
                m.control.reconcile();self.assertTrue(until(lambda:m.capacity.count()==0))
                worker=m.workers[key];self.assertEqual(worker.state['last_error_code'],'room_metadata_unavailable')
                m.control.reconcile();self.assertEqual(source.prepare_live_room.call_count,1)
                worker.retry_at=0;m.control.reconcile();self.assertTrue(until(lambda:m.capacity.count()==0))
            self.assertEqual(m.db.today_totals(key)['quantity'],2)
            self.assertEqual(source.close.call_count,2);self.assertIsNone(worker.state['last_error'])

    def test_confirmed_offline_clears_current_error_and_preserves_failure_history(self):
        from monitor_fixture import fixture_monitor,confirm,until
        with fixture_monitor() as (m,key):
            confirm(m,key);source=Mock(resolution={});source.prepare_live_room.side_effect=RoomResolutionError('room_metadata_unavailable')
            with patch('live_monitor.collector.DouyinClient',return_value=source):
                m.control.reconcile();self.assertTrue(until(lambda:m.capacity.count()==0))
            worker=m.workers[key];m.live_status.mark_ended(key);m.control.reconcile()
            self.assertEqual(worker.state['status'],'offline');self.assertIsNone(worker.state['last_error_code'])
            self.assertEqual(worker.last_failure['reason_code'],'room_metadata_unavailable')

    def test_failed_stage_and_reason_are_safe_and_do_not_clear_public_data(self):
        from monitor_fixture import fixture_monitor,confirm,until
        with fixture_monitor() as (m,key):
            confirm(m,key);m.public.row(key).online(31,'guest_ws','801')
            source=Mock(resolution={'stage':'room_enter','http_requests':2,'has_viewer':False})
            source.prepare_live_room.side_effect=RoomResolutionError('room_metadata_unavailable')
            with patch('live_monitor.collector.DouyinClient',return_value=source):
                m.control.reconcile();self.assertTrue(until(lambda:m.capacity.count()==0))
            result=m.diagnostics_report()['rooms'][0]
            self.assertEqual((result['failure_stage'],result['last_error_code']),('room_metadata','room_metadata_unavailable'))
            self.assertEqual(result['normal_status'],'live');self.assertEqual(m.public.row(key).view()['online'],31)
            self.assertEqual(result['counters']['connections'],0)
            self.assertNotIn('synthetic-private',json.dumps(result))


if __name__=='__main__':unittest.main()
