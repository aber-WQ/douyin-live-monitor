"""Capture pipeline, voice-room scope and credential-free diagnostic regressions."""
import base64
import gzip
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import websocket
from unittest.mock import Mock, patch

from live_monitor.auth import AuthManager
from live_monitor.collector import RoomWorker
from live_monitor.collector import Monitor
from live_monitor.database import Database
from live_monitor.diagnostics import RoomDiagnostics
from live_monitor.sources import room_from_html
from live_monitor.vendor.douyin_proto import Common, GiftMessage, GiftStruct, Message, PushFrame, Response, User


class CollectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(self.temp.name)
        self.identifier = self.db.add_streamer(dict(web_rid='100001',anchor_id='900',nickname='测试语音厅',url='https://live.douyin.com/100001'))
        self.since = self.db.open_session(self.identifier,'800')

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def gift(self, key, recipient=900, quantity=1, price=100):
        gift = GiftStruct(id=10,name='测试礼物',type=4)
        if price is not None:
            gift.diamond_count = price
        return GiftMessage(common=Common(room_id=800,msg_id=key,create_time=int(time.time())+1),gift_id=10,gift=gift,
                           user=User(id=1,nick_name='synthetic_sender_never_in_diagnostics'),
                           to_user=User(id=recipient,nick_name='合成收礼对象' if recipient else ''),total_count=quantity)

    def test_saved_login_does_not_close_a_room_verification_page(self):
        manager = AuthManager(self.temp.name,lambda:None)
        channel = Mock()
        state = {'request':{},'targets':0}
        def send(raw):
            state['request'] = json.loads(raw)
        def receive():
            request = state['request']
            if request['method'] == 'Target.getTargets':
                state['targets'] += 1
                result = {'targetInfos':[{'type':'page','title':'验证码中间页' if state['targets'] < 3 else '直播间',
                                          'url':'https://live.douyin.com/100001'}]}
            else:
                result = {'cookies':[{'name':'sessionid','value':'synthetic','domain':'.douyin.com','expires':-1}]}
            return json.dumps({'id':request['id'],'result':result})
        channel.send.side_effect = send
        channel.recv.side_effect = receive
        manager.cancel_login = Mock(is_set=Mock(return_value=False),wait=Mock(return_value=False))
        clock = iter(range(1000))
        with patch('live_monitor.auth.time.monotonic',side_effect=lambda:next(clock)), \
             patch('live_monitor.temporary_browser.browser_executable',return_value='synthetic-browser'), \
             patch('live_monitor.temporary_browser.subprocess.Popen') as popen, \
             patch('live_monitor.temporary_browser.BrowserJob'), \
             patch('live_monitor.temporary_browser.requests.Session.get') as get, \
             patch('live_monitor.temporary_browser.websocket.create_connection',return_value=channel), \
             patch('live_monitor.auth.DouyinClient.session_valid',return_value=True) as verify:
            get.return_value.json.return_value = {'webSocketDebuggerUrl':'ws://127.0.0.1/fixture','User-Agent':'fixture'}
            manager._login('https://live.douyin.com/100001')
        self.assertEqual(state['targets'],3)
        verify.assert_called_once()
        self.assertEqual(manager.state,'valid')
        self.assertEqual(popen.call_args.args[0][-1],'https://live.douyin.com/100001')

    def test_stop_waits_for_the_login_thread_to_release_its_browser(self):
        manager=AuthManager(self.temp.name,lambda:None)
        released=threading.Event()
        def login_cleanup():
            manager.cancel_login.wait()
            released.set()
        manager.login_thread=threading.Thread(target=login_cleanup,daemon=True)
        manager.login_thread.start()
        manager.stop()
        self.assertTrue(released.is_set())
        self.assertFalse(manager.login_thread.is_alive())

    def test_present_login_window_restores_bounds_before_activating_only_its_target(self):
        command=Mock(side_effect=[{'windowId':12},{},{},{},{'bounds':{'left':40,'top':40,'width':1000,'height':700,'windowState':'normal'}}])
        bounds=AuthManager.present_login_window(command,'owned-login-target')
        self.assertEqual(bounds['windowState'],'normal')
        self.assertEqual(command.call_args_list[1].args,('Browser.setWindowBounds',{'windowId':12,'bounds':{'windowState':'normal'}}))
        self.assertEqual(command.call_args_list[3].args,('Target.activateTarget',{'targetId':'owned-login-target'}))

    def test_reopening_login_requests_its_existing_window_without_starting_another_browser(self):
        manager=AuthManager(self.temp.name,lambda:None)
        manager.login_thread=Mock(is_alive=Mock(return_value=True))
        manager.state='logging_in'
        manager.begin_login()
        self.assertTrue(manager.show_login.is_set())
        manager.login_thread.start.assert_not_called()

    def test_login_opens_the_monitored_room_even_when_it_is_paused(self):
        monitor=Monitor.__new__(Monitor)
        monitor.lock=threading.RLock();monitor.workers={};monitor.db=self.db
        self.db.set_enabled(self.identifier,False)
        monitor.auth=SimpleNamespace(login_thread=None,begin_login=Mock(return_value={'state':'logging_in'}))
        monitor.browser=SimpleNamespace(pause=Mock())
        self.assertEqual(monitor.begin_login()['state'],'logging_in')
        monitor.auth.begin_login.assert_called_once_with('https://live.douyin.com/100001')

    def test_new_account_login_waits_for_success_before_changing_the_active_profile(self):
        manager=AuthManager(self.temp.name,lambda:None)
        manager.save([dict(name='sessionid',value='old',domain='.douyin.com',expires=-1)],'fixture')
        before=manager.browser_profile()
        with patch('live_monitor.auth.threading.Thread') as thread:
            manager.begin_login(new_profile=True)
        arguments=thread.call_args.kwargs['args']
        self.assertEqual(arguments[0],'https://live.douyin.com/')
        self.assertEqual(len(arguments[1]),32)
        self.assertEqual(manager.browser_profile(),before)
        self.assertNotEqual(manager._profile_for_id(arguments[1]),before)

    def test_account_switch_opens_login_without_pausing_public_capture(self):
        monitor=Monitor.__new__(Monitor)
        monitor.lock=threading.RLock();monitor.workers={};monitor.db=self.db
        monitor.auth=SimpleNamespace(login_thread=None,begin_login=Mock(return_value={'state':'logging_in'}))
        monitor.browser=SimpleNamespace(pause=Mock())
        monitor.begin_login(new_profile=True)
        monitor.browser.pause.assert_not_called()
        monitor.auth.begin_login.assert_called_once_with(new_profile=True)

    def worker(self,scope='anchor'):
        worker = RoomWorker.__new__(RoomWorker)
        worker.manager = SimpleNamespace(db=self.db)
        worker.streamer = {'id':self.identifier,'web_rid':'100001'}
        worker.state = {'gift_scope':scope}
        worker.lock = threading.RLock()
        worker.stop_event = threading.Event()
        worker.diagnostics = RoomDiagnostics()
        worker.transport = 'message_ws'
        worker.last_diagnostic_log = time.time()
        return worker

    def packet(self,events):
        return bytes(PushFrame(payload=gzip.compress(bytes(Response(messages_list=events)))))

    def test_voice_room_scope_records_guest_and_retains_recipient_metadata(self):
        gift = self.gift(1,recipient=901,quantity=3)
        self.assertEqual(self.db.gift(self.identifier,'800',gift,1,self.since,'900'),0)
        self.db.set_gift_scope(self.identifier,'room')
        self.assertEqual(self.db.gift(self.identifier,'800',gift,1,self.since,'900','room'),3)
        history = self.db.gift_records(self.identifier)
        self.assertEqual(history['summary']['known_diamonds'],300)
        self.assertEqual(history['items'][0]['recipient_name'],'合成收礼对象')
        self.assertEqual(history['items'][0]['recipient_id'],'901')

    def test_scope_switch_filters_totals_and_history_without_deleting_observations(self):
        self.db.set_gift_scope(self.identifier,'room')
        for key,recipient,quantity in [(1,900,2),(2,901,3),(3,0,1)]:
            self.db.gift(self.identifier,'800',self.gift(key,recipient,quantity),key,self.since,'900','room')
        self.assertEqual(self.db.gift_totals(self.identifier,'800')['quantity'],6)
        self.db.set_gift_scope(self.identifier,'anchor')
        self.assertEqual(self.db.gift_totals(self.identifier,'800')['quantity'],2)
        self.assertEqual(self.db.gift_summary(self.identifier,'800')[0]['quantity'],2)
        self.assertEqual(self.db.detail(self.identifier,1,'800')['gift_totals']['quantity'],2)
        self.assertEqual(self.db.gift_records(self.identifier)['total'],1)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],3)
        self.db.set_gift_scope(self.identifier,'room')
        self.assertEqual(self.db.gift_records(self.identifier)['total'],3)

    def test_room_scope_still_rejects_other_rooms_and_historical_messages(self):
        message = self.gift(1,recipient=901)
        message.common.room_id = 999
        self.assertEqual(self.db.gift(self.identifier,'800',message,1,self.since,'900','room'),0)
        message.common.room_id = 800
        message.common.create_time = int(self.since)-10
        self.assertEqual(self.db.gift(self.identifier,'800',message,1,self.since,'900','room'),0)

    def test_bad_gift_does_not_drop_the_following_gift_in_the_same_frame(self):
        worker = self.worker()
        packet = self.packet([Message(method='WebcastGiftMessage',payload=b'\xff'),
                              Message(method='WebcastGiftMessage',payload=bytes(self.gift(2,quantity=2)))])
        worker.consume(packet,{'room_id':'800','anchor_id':'900'},self.since)
        counters = worker.diagnostics.snapshot()
        self.assertEqual(counters['methods']['WebcastGiftMessage'],2)
        self.assertEqual(counters['parse_errors'],1)
        self.assertEqual(counters['stored_quantity'],2)
        self.assertEqual(self.db.gift_totals(self.identifier,'800')['quantity'],2)
        self.assertNotIn('synthetic_sender',json.dumps(counters))

    def test_diagnostics_distinguish_filtered_and_replayed_gifts(self):
        worker = self.worker()
        events=[Message(method='WebcastGiftMessage',payload=bytes(self.gift(1,recipient=901))),
                Message(method='WebcastGiftMessage',payload=bytes(self.gift(2))),
                Message(method='WebcastGiftMessage',payload=bytes(self.gift(2)))]
        worker.consume(self.packet(events),{'room_id':'800','anchor_id':'900'},self.since)
        counters=worker.diagnostics.snapshot()
        self.assertEqual(counters['gift_ignored'],{'other_recipient':1,'duplicate_or_unchanged_combo':1})
        self.assertEqual(counters['stored_quantity'],1)

    def test_diagnostics_do_not_treat_light_gifts_as_priced_standard_gifts(self):
        worker=self.worker()
        worker.consume(self.packet([Message(method='WebcastLightGiftMessage',payload=b'unknown')]),{'room_id':'800','anchor_id':'900'},self.since)
        self.assertEqual(worker.diagnostics.snapshot()['methods']['WebcastLightGiftMessage'],1)
        self.assertEqual(self.db.gift_records(self.identifier)['total'],0)





    def test_legacy_encrypted_header_can_be_restored_without_new_login(self):

        auth=AuthManager(self.temp.name,lambda:None)
        auth.save([dict(name='sessionid',value='synthetic',domain='.douyin.com',expires=-1,httpOnly=True,path='/',secure=True)],'test')
        self.assertIn('sessionid=synthetic',auth.credentials()[0])
        self.assertTrue(auth.material['browser_cookies'][0]['httpOnly'])
        self.assertGreater(auth.status()['generation'],0)
        auth.state='expired'
        self.assertEqual(auth.credentials()[0],'')















if __name__ == '__main__':
    unittest.main()
