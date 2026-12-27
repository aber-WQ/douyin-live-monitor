import threading,time,unittest,tempfile,json
from types import SimpleNamespace
from unittest.mock import Mock,patch
import requests
from live_monitor.collector import Monitor
from live_monitor.sources import GuestAccessDeferred, RankSourceError, RoomResolutionError
from live_monitor.sources import DouyinClient
from live_monitor.guest_access import GuestAccess
from live_monitor.rank_poll import RankSchedule


class RankRefreshTests(unittest.TestCase):
    def bare(self):
        m=Monitor.__new__(Monitor);m.lock=threading.RLock();m.stop_event=threading.Event();m.boards={'popularity':[],'top100':[],'hour_start':None};m.public=SimpleNamespace(rows={});return m

    def test_monitor_and_board_share_global_values_even_for_the_context_room(self):
        m=self.bare();state={'room_id':'1','anchor_id':'10','popularity':1,'supporters':1}
        w=SimpleNamespace(state=state,lock=threading.RLock(),stop_event=threading.Event());w.update=lambda **v:state.update(v)
        full={'hour_start':0,'hour_end':3600,'values':{'1':300},'fetched_at':110}
        row={'rank':1,'contributor_text':'100人助力','user':{'id_str':'10','own_room':{'room_ids_str':['1']}}}
        source={'_fetched_at':120,'anchor_info':{'contributor_text':'7人助力'},'ranks':[row]}
        client=Mock();m.update_boards(source,{},full);m.update_popularity(w,client,full,source,state,False,row)
        board=m.boards['popularity'][0]
        self.assertEqual((state['popularity'],state['supporters']),(board['value'],board['supporters']))
        self.assertEqual((state['popularity_value_at'],state['supporters_at']),(board['value_at'],board['supporters_at']))
        self.assertEqual(state['supporters'],100);client.rank.assert_not_called()

    def test_single_context_and_secondary_budget_survive_fast_refreshes(self):
        m=self.bare();clock=[0.];ticks=[];m.update_boards=Mock()
        def wait(delay):
            ticks.append(delay);clock[0]+=delay
            if clock[0]>=24:m.stop_event.set()
        m.stop_event.wait=wait
        source=Mock();source.full_values.side_effect=lambda:{'hour_start':int(time.time()//3600)*3600,'hour_end':int(time.time()//3600)*3600+3600,'values':{},'fetched_at':time.time()}
        source.public_room.return_value={'room_id':'1','anchor_id':'10','web_rid':'123'}
        source.rank.side_effect=lambda room,kind:{'ranks':[]}
        with patch.object(m,'guest_client',return_value=source),patch('live_monitor.collector.time.monotonic',side_effect=lambda:clock[0]):m.poll()
        self.assertEqual(source.public_room.call_count,1)
        self.assertEqual(sum(c.args[1]=='top100' for c in source.rank.call_args_list),2)
        self.assertEqual(sum(c.args[1]=='popularity' for c in source.rank.call_args_list),4)
        self.assertEqual(ticks,[3,3,6,3,9])

    def test_full_restriction_preserves_retry_after_and_hourly_keeps_updating(self):
        response=requests.Response();response.status_code=429;response.headers['Retry-After']='75'
        for error,minimum in [(requests.HTTPError(response=response),75),(RoomResolutionError('guest_verification_required'),120)]:
            m=self.bare();waits=[];clock=[0.]
            def wait(delay):
                waits.append(delay);clock[0]+=delay
                if len(waits)==4:m.stop_event.set()
            m.stop_event.wait=wait;source=Mock();source.full_values.side_effect=error
            source.public_room.return_value={'room_id':'1','anchor_id':'2'}
            source.rank.side_effect=lambda *args:{'ranks':[]}
            with patch.object(m,'guest_client',return_value=source),patch('live_monitor.collector.time.monotonic',lambda:clock[0]):m.poll()
            self.assertLess(clock[0],minimum)
            source.full_values.assert_called_once()
            self.assertEqual(sum(c.args[1]=='popularity' for c in source.rank.call_args_list),4)

    def test_rank_recovery_clears_only_its_confirmed_endpoint_restriction(self):
        with tempfile.TemporaryDirectory() as directory:
            guest=GuestAccess(directory);client=DouyinClient();client.session_kind='guest';client.access_result=guest.observe
            blocked=requests.Response();blocked.status_code=200;blocked._content='<title>验证码中间页</title>'.encode('utf-8')
            ok=requests.Response();ok.status_code=200;ok._content=json.dumps({'status_code':0,'data':{'ranks':[]}}).encode()
            client.session.get=Mock(side_effect=[blocked,ok])
            with patch('live_monitor.sources.signed_params',return_value={}):
                room={'room_id':'1','anchor_id':'2','web_rid':'3'}
                with self.assertRaises(RoomResolutionError):client.rank(room,'popularity')
                self.assertIn('rank_hour',guest.limited_endpoints)
                client.rank(room,'popularity');self.assertNotIn('rank_hour',guest.limited_endpoints)
            client.close();guest.stop()

    def test_verification_wakes_rank_without_shortening_remote_cooldown(self):
        for error,expected in [(GuestAccessDeferred(15,'manual_verification'),2),
                               (RoomResolutionError('guest_verification_required'),1)]:
            with self.subTest(error=error):
                m=self.bare();m.rank_wake=threading.Event();clock=[0.];ticks=[]
                client=Mock()
                hour=int(time.time()//3600)*3600
                client.full_values.side_effect=[error,{'hour_start':hour,'hour_end':hour+3600,'values':{}}]
                client.public_room.return_value={'room_id':'1','anchor_id':'2'}
                client.rank.side_effect=lambda *args:{'ranks':[]}
                def wait(delay):
                    ticks.append(delay);clock[0]+=delay
                    if len(ticks)==1:m.rank_wake.set()
                    else:m.stop_event.set()
                m.rank_wake.wait=wait
                with patch.object(m,'guest_client',return_value=client),patch('live_monitor.collector.time.monotonic',lambda:clock[0]):
                    m.poll()
                self.assertEqual(client.full_values.call_count,expected)

    def test_account_source_uses_one_client_and_no_guest_fallback(self):
        m=self.bare();m.rank_source='account';m.auth=Mock()
        m.auth.status.return_value={'state':'valid','generation':7}
        m.auth.credentials.return_value=('test-cookie','test-agent')
        m.stop_event.wait=lambda seconds:m.stop_event.set()
        source=Mock();hour=int(time.time()//3600)*3600
        source.full_values.return_value={'hour_start':hour,'hour_end':hour+3600,'values':{}}
        source.public_room.return_value={'room_id':'1','anchor_id':'2','web_rid':'3'}
        source.rank.side_effect=lambda *args:{'ranks':[]}
        with patch('live_monitor.collector.DouyinClient',return_value=source) as auth,patch.object(m,'guest_client') as guest:
            m.poll()
        auth.assert_called_once_with('test-cookie','test-agent');guest.assert_not_called()
        self.assertEqual([call.args[1] for call in source.rank.call_args_list],['popularity','top100'])
        self.assertEqual(m.boards['rank_source'],'account')
        self.assertEqual(m.rank_health['provider'],'account')
        m.stop_event.clear();m.auth.status.return_value={'state':'expired','generation':8}
        with patch('live_monitor.collector.DouyinClient') as auth,patch.object(m,'guest_client') as guest:m.poll()
        auth.assert_not_called();guest.assert_not_called()
        self.assertEqual(m.rank_health['provider_state'],'account_unavailable')

    def test_repeated_empty_response_backoff_does_not_mark_manual_recovery(self):
        schedule=RankSchedule(); error=RankSourceError('rank_empty_response')
        self.assertEqual([schedule.failure('hour',9,error)[1] for _ in range(5)],[10,20,40,60,60])
        schedule.verification_finished(10)
        self.assertEqual(schedule.due['hour'],69)
        self.assertEqual(schedule.success('hour',70,'new'),3)
        self.assertEqual(schedule.failure('hour',75,error),('rank_empty_response',10))

    def test_top_new_hour_does_not_overwrite_unavailable_hour_board(self):
        m=self.bare()
        row={'rank':1,'contributor_text':'100人助力','user':{'id_str':'10','own_room':{'room_ids_str':['1']}}}
        m.update_boards({'_fetched_at':10,'ranks':[row]}, {}, {'hour_start':0,'hour_end':3600,'values':{}})
        m.update_boards({}, {'_fetched_at':3605,'ranks':[]}, {'hour_start':3600,'hour_end':7200,'values':{}})
        self.assertEqual(m.boards['popularity_hour_start'],0)
        self.assertEqual(m.boards['top100_hour_start'],3600)
        self.assertEqual(m.boards['popularity'][0]['supporters_last'],100)

    def test_confirmed_context_resumes_rank_without_retrying_blocked_room_page(self):
        m=self.bare();clock=[0.];ticks=[];client=Mock()
        hour=int(time.time()//3600)*3600
        client.full_values.return_value={'hour_start':hour,'hour_end':hour+3600,'values':{}}
        client.public_room.side_effect=RoomResolutionError('guest_verification_required')
        client.rank.side_effect=lambda *args:{'ranks':[]}
        state={'room_id':'1','anchor_id':'2','web_rid':'3','id':'visible','status':'live'}
        row=SimpleNamespace(state=state,streamer=state,lock=threading.RLock(),stop_event=threading.Event(),update=Mock())
        def wait(seconds):
            ticks.append(seconds);clock[0]+=seconds
            if len(ticks)==1:m.public.rows['visible']=row
            else:m.stop_event.set()
        m.stop_event.wait=wait
        with patch.object(m,'guest_client',return_value=client),patch('time.monotonic',lambda:clock[0]):m.poll()
        client.public_room.assert_called_once()
        self.assertEqual([call.args[1] for call in client.rank.call_args_list],['popularity','top100'])
        self.assertEqual(m.rank_health['sources']['context']['error'],'guest_verification_required')
        self.assertIsNone(m.rank_health['sources']['hour']['error'])
        self.assertIsNone(m.boards['error'])

if __name__=='__main__':unittest.main()
