from contextlib import closing
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from requests import HTTPError, Response

from live_monitor.app import create_app
from live_monitor.database import Database
from live_monitor.fan_club_rank import ARCHIVE_HOUR, CAPTURE_INTERVAL, FanClubSnapshotCapture
from live_monitor.fans_query import FansQueries
from live_monitor.http_data import HTTPData
from live_monitor.reporting import day_start
from live_monitor.sources import AccountHTTPDeferred, DouyinClient
from test_room_resolution import response


class FanClubRankTests(unittest.TestCase):
    def setUp(self):
        data=self.enterContext(tempfile.TemporaryDirectory())
        self.db=self.enterContext(closing(Database(data)))
        self.auth_state={'state':'valid','generation':3}
        auth=SimpleNamespace(status=lambda:dict(self.auth_state),credentials=lambda:('fixture','fixture'))
        self.stop_event=threading.Event()
        self.http=HTTPData(auth,'guest',self.stop_event,save_fan_club=self.db.save_fan_club_snapshot)
        self.addCleanup(self.http.close)
        self.app=create_app(data)
        self.app.state.db=self.db
        self.app.state.monitor=SimpleNamespace(db=self.db,http_data=self.http,auth=auth,view=lambda:{},
                                               stop_event=self.stop_event,
                                               live_status=SimpleNamespace(live_room=lambda _:None))
        self.app.state.fans_queries=FansQueries(self.db)
        self.client=TestClient(self.app, base_url='http://localhost')
        self.endpoint='/api/fans/club-ranking'
        self.headers={'X-App-Token':self.client.get('/api/bootstrap').json()['token']}
        self.target={'anchor_id':'90001','nickname':'灯牌库主播','avatar':''}
        self.db.set_setting('fans_query_anchors',[self.target])

    def test_existing_library_id_uses_verified_profile_room_and_exact_counts(self):
        platform=DouyinClient()
        profile={'id_str':'90001','follow_info':{'follower_count':234561},
                 'own_room':{'room_ids_str':['80101'],'room_ids':[80101]}}
        club={'anchor_id':'90001','total_fans_count':19001,'active_fans_count':0}
        platform.session.get=Mock(side_effect=[response({'status_code':0,'data':profile}),
                                               response({'status_code':0,'data':{'club_info':club}})])
        with (patch('live_monitor.http_data.DouyinClient',return_value=platform),
              patch('live_monitor.http_data.METADATA_SPACING',0),
              patch('live_monitor.sources.signed_params',side_effect=lambda params, _:params)):
            initial=self.client.get(self.endpoint).json()
            self.assertIsNone(initial['items'][0]['lit_members'])
            platform.session.get.assert_not_called()
            path=self.endpoint+'/90001'
            result=self.client.post(path,json={'generation':3},headers=self.headers)
            self.assertEqual(result.status_code,200,result.text)
            row=result.json()
            self.assertEqual((row['followers'],row['total_members'],row['lit_members']),(234561,19001,0))
            self.assertEqual(platform.session.get.call_args.kwargs['params']['room_id'],'80101')
            self.assertEqual(self.client.post(path,json={'generation':3},headers=self.headers).json(),row)
            self.assertEqual(platform.session.get.call_count,2)
            self.assertIsNone(self.client.get(self.endpoint).json()['items'][0].get('url'))
            self.assertEqual(self.db.streamers(),[])
            self.auth_state.update(state='expired',generation=4)
            self.assertEqual(self.client.get(self.endpoint).json()['items'][0]['lit_members'],0)
            self.assertEqual(platform.session.get.call_count,2)

    def save_reading(self, anchor, at, lit):
        self.db.save_fan_club_snapshot(anchor,{'total_members':20000,'lit_members':lit,'observed_at':at})

    def capture(self):
        return FanClubSnapshotCapture(self.app.state.monitor, self.app.state.fans_queries.references)

    def test_yesterday_opens_from_separate_day_after_restart_and_without_login(self):
        yesterday=day_start('2026-12-10')
        midnight=yesterday+86400
        self.db.set_setting('fans_query_anchors',[self.target,{**self.target,'anchor_id':'90002'}])
        self.save_reading('90001',yesterday+3600,130)
        self.save_reading('90001',midnight-10,450)
        self.save_reading('90001',midnight-20,92)
        self.save_reading('90001',midnight+1,123)
        self.save_reading('90002',yesterday-30,77)
        self.db.save_audience_followers('90001',100000,midnight-80,'account_anchor_profile')
        self.db.save_audience_followers('90001',100010,midnight+5,'account_anchor_profile')
        self.auth_state.update(state='missing',generation=0)
        with (closing(Database(self.db.directory)) as reopened,
              patch.object(self.http,'fan_club_stats',side_effect=AssertionError('GET must stay local'))):
            self.app.state.monitor.db=reopened
            with patch('live_monitor.fan_club_rank.time.time',return_value=midnight+60):
                result=self.client.get(self.endpoint).json()
            self.assertEqual(result['yesterday'],'2026-12-10')
            self.assertEqual([(r['lit_members'],r['followers']) for r in result['yesterday_items']],[(450,100000),(None,None)])
            self.assertEqual([(r['lit_members'],r['followers']) for r in result['items']],[(123,100010),(77,None)])
            self.assertEqual(result['yesterday_items'][0]['observed_at'],midnight-10)
            self.save_reading('90001',midnight+86401,235)
            with patch('live_monitor.fan_club_rank.time.time',return_value=midnight+86500):
                rolled=self.client.get(self.endpoint).json()
            self.assertEqual(rolled['yesterday'],'2026-12-11')
            self.assertEqual(rolled['yesterday_items'][0]['lit_members'],123)
            self.assertEqual(reopened.fan_club_readings(['90001'],day='2026-12-10')['90001']['lit_members'],450)
            reopened.save_fan_club_snapshot('90001',dict(observed_at=midnight+30*86400,total_members=20000,lit_members=240))
            self.assertIsNone(reopened.fan_club_readings(['90001'],day='2026-12-10')['90001']['lit_members'])

    def test_background_startup_initial_pass_continues_after_first_save_and_restart(self):
        now=day_start('2026-12-10')+120
        self.db.set_setting('fans_query_anchors',[self.target,{**self.target,'anchor_id':'90002'}])
        def query(_monitor,target,_generation,*,scheduled):
            self.assertTrue(scheduled)
            self.save_reading(target['anchor_id'],now,0)
            return {'retry_seconds':0}
        with patch('live_monitor.fan_club_rank.query_fan_club_rank',side_effect=query) as remote:
            self.capture().capture_one(now)
            self.capture().capture_one(now+CAPTURE_INTERVAL)
            resume=self.capture()
            resume.capture_one(now+CAPTURE_INTERVAL*2)
            self.assertEqual(remote.call_count,2)
            self.assertEqual(resume.next_at,day_start('2026-12-10')+ARCHIVE_HOUR*3600)

    def test_evening_preserves_profile_budget_and_uses_verified_room(self):
        now=day_start('2026-12-10')+ARCHIVE_HOUR*3600+120
        room={'anchor_id':'90001','room_id':'80101','web_rid':'100001','status':2,
              'nickname':'控场主播','avatar':'','url':'https://live.douyin.com/100001'}
        self.db.add_streamer(room)
        self.app.state.monitor.live_status.live_room=lambda _:room
        self.save_reading('90001',now-7200,100)
        platform=DouyinClient()
        club={'anchor_id':'90001','total_fans_count':1000,'active_fans_count':380}
        platform.session.get=Mock(return_value=response({'status_code':0,'data':{'club_info':club}}))
        with (patch('live_monitor.fan_club_rank.time.time',return_value=now),
              patch('live_monitor.http_data.DouyinClient',return_value=platform),
              patch('live_monitor.sources.signed_params',side_effect=lambda p,_:p)):
            self.capture().capture_one(now)
            self.capture().capture_one(now+CAPTURE_INTERVAL)
        platform.session.get.assert_called_once()
        self.assertEqual(self.http.next_profile_at,0)
        self.assertEqual(self.db.fan_club_readings(['90001'],day='2026-12-10')['90001']['lit_members'],380)

    def test_rate_limit_stops_remaining_work_and_survives_restart_over_midnight(self):
        midnight=day_start('2026-12-11')
        limited=Response()
        limited.status_code=429
        limited.headers['Retry-After']='180'
        self.db.set_setting('fans_query_anchors',[self.target,{**self.target,'anchor_id':'90002'}])
        with patch('live_monitor.fan_club_rank.query_fan_club_rank',side_effect=HTTPError(response=limited)) as remote:
            self.capture().capture_one(midnight-30)
            self.capture().capture_one(midnight-5)
            self.capture().capture_one(midnight+90)
            self.assertEqual(remote.call_count,1)

    def test_scheduled_requests_do_not_run_without_active_login(self):
        self.auth_state.update(state='expired')
        with patch('live_monitor.fan_club_rank.query_fan_club_rank') as remote:
            self.capture().capture_one(day_start('2026-12-10')+ARCHIVE_HOUR*3600+1)
            remote.assert_not_called()

    def test_union_by_platform_id_guards_login_and_waits_for_shared_profile_budget(self):
        room={'anchor_id':'90001','room_id':'80101','web_rid':'100001','nickname':'监控主播',
              'avatar':'','url':'https://live.douyin.com/100001','status':2}
        self.db.add_streamer(room)
        self.db.set_setting('fans_query_anchors',[self.target,{**self.target,'anchor_id':'90002'}])
        rows=self.client.get(self.endpoint).json()['items']
        self.assertEqual([(r['anchor_id'],r['nickname']) for r in rows],[('90001','监控主播'),('90002','灯牌库主播')])
        for anchor,generation,status in [('90001',2,409),('99999',3,404)]:
            self.assertEqual(self.client.post(self.endpoint+'/'+anchor,json={'generation':generation},
                                              headers=self.headers).status_code,status)
        self.assertEqual(self.client.post(self.endpoint+'/90002',json={'generation':3}).status_code,403)
        self.auth_state['state']='expired'
        self.assertEqual(self.client.post(self.endpoint+'/90002',json={'generation':3},headers=self.headers).status_code,403)
        self.auth_state['state']='valid'
        self.http.reserve_profile()
        result=self.client.post(self.endpoint+'/90002',json={'generation':3},headers=self.headers).json()
        self.assertGreater(result['retry_seconds'],0)
        self.assertIsNone(result['lit_members'])
        self.assertFalse(self.http.snapshot()['counts']['account'])

    def test_policy_denial_is_shared_and_prevents_another_fan_club_hit(self):
        platform=DouyinClient()
        profile={'id_str':'90001','follow_info':{'follower_count':100},
                 'own_room':{'room_ids_str':['80101'],'room_ids':[80101]}}
        platform.session.get=Mock(side_effect=[response({'status_code':0,'data':profile}),
                                               response({'status_code':20003})])
        with (patch('live_monitor.http_data.DouyinClient',return_value=platform),
              patch('live_monitor.http_data.METADATA_SPACING',0),
              patch('live_monitor.sources.signed_params',side_effect=lambda params, _:params)):
            result=self.client.post(self.endpoint+'/90001',json={'generation':3},headers=self.headers)
            self.assertEqual(result.status_code,429,result.text)
            self.assertGreater(self.http.snapshot()['account_limits']['fan_club']['retry_seconds'],0)
            with self.assertRaises(AccountHTTPDeferred):
                self.http.fan_club_stats(self.target,{'anchor_id':'90001','room_id':'80101'})
            self.assertEqual(platform.session.get.call_count,2)
            self.assertIsNone(self.client.get(self.endpoint).json()['items'][0]['lit_members'])

    def test_existing_reference_can_save_a_verified_room_without_duplication(self):
        references=self.app.state.fans_queries
        room_url='https://live.douyin.com/123456'
        result=references.save_reference(self.target|{'url':room_url})
        self.assertTrue(result['already_added'])
        self.assertEqual(result['items'],[self.target])
        self.assertEqual(references.references(with_urls=True),[self.target|{'url':room_url}])
