import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
import requests

from live_monitor.hourly_metrics import HourlyMetrics,fields
from live_monitor.sources import rank_observation,RankPeriodMismatch
from live_monitor.collector import Monitor


def observation(at,hour=0,response=None):
    return {'requested_at':at-.1,'received_at':at,'response_at':at if response is None else response,'stat_hour':hour}


class HourlyMetricTests(unittest.TestCase):
    def test_late_replies_and_weaker_sources_cannot_overwrite_full_counter(self):
        cache=HourlyMetrics()
        for source,value,at,response in [('full',120,100,100),('room',20,102,102),('global',70,103,103),('full',100,101,90),('full',99,99,99)]:
            cache.observe('a','r',0,'popularity',value,source,observation(at,response=response))
        self.assertEqual(fields(cache.values,'a','r',0,104)['popularity'],120)
        self.assertEqual(cache.counts['weaker_source_held'],2)
        self.assertEqual(cache.counts['older_response_rejected'],1)

    def test_persistent_upstream_decrease_requires_fresh_confirmation(self):
        cache=HourlyMetrics()
        for value,at in [(47189854,100),(47185107,101)]:cache.observe('a','r',0,'popularity',value,'full',observation(at))
        row=fields(cache.values,'a','r',0,102)
        self.assertEqual((row['popularity'],row['popularity_value_at']),(47189854,100))
        cache.observe('a','r',0,'popularity',47185107,'full',observation(110,response=101))
        self.assertEqual(fields(cache.values,'a','r',0,110)['popularity'],47189854)
        cache.observe('a','r',0,'popularity',47185107,'full',observation(111))
        row=fields(cache.values,'a','r',0,112)
        self.assertEqual((row['popularity'],row['popularity_delta']),(47185107,-4747))
        self.assertEqual(cache.counts['decreases_confirmed'],1)

    def test_short_dips_hold_both_metrics_and_growth_is_immediate(self):
        cache=HourlyMetrics()
        for metric in ['popularity','supporters']:
            for value,at in [(100,100),(50,101),(80,104),(110,105)]:
                result=cache.observe('a','r',0,metric,value,'global',observation(at))
                self.assertEqual(result['value'],110 if at==105 else 100)
        self.assertEqual(cache.counts['decreases_recovered'],2)

    def test_missing_approximate_or_failed_sources_do_not_refresh_valid_time(self):
        cache=HourlyMetrics();cache.observe('a','r',0,'supporters',123,'global',observation(100))
        cache.observe('a','r',0,'supporters',None,'global',observation(150))
        cache.observe('a','r',0,'supporters',9,'room',observation(160))
        self.assertEqual(fields(cache.values,'a','r',0,180)['supporters'],123)
        stale=fields(cache.values,'a','r',0,191)
        self.assertIsNone(stale['supporters']);self.assertEqual(stale['supporters_at'],100)

    def test_same_room_supplement_recovers_when_higher_priority_hourly_data_expires(self):
        cache=HourlyMetrics()
        cache.observe('a','r',0,'popularity',1200,'full',observation(100))
        cache.observe('a','r',0,'supporters',120,'global',observation(100))
        for metric,value in (('popularity',1050),('supporters',110)):
            cache.observe('a','r',0,metric,value,'room',observation(180))
        still_valid=fields(cache.values,'a','r',0,180)
        self.assertEqual((still_valid['popularity'],still_valid['supporters']),(1200,120))
        for metric,value in (('popularity',1150),('supporters',115)):
            cache.observe('a','r',0,metric,value,'room',observation(195))
        recovered=fields(cache.values,'a','r',0,196)
        self.assertEqual((recovered['popularity'],recovered['supporters']),(1150,115))
        self.assertEqual((recovered['popularity_source'],recovered['supporters_source']),('room','room'))
        self.assertIsNone(recovered['popularity_delta']);self.assertIsNone(recovered['supporters_delta'])
        self.assertFalse(recovered['popularity_stale']);self.assertFalse(recovered['supporters_stale'])

    def test_bad_future_hour_does_not_clear_cache_and_valid_zero_resets_hour(self):
        cache=HourlyMetrics();cache.observe('a','r',0,'supporters',123,'global',observation(100))
        for value,obs in [(None,observation(3700,3600)),(0,observation(3700,0)),(0,{'received_at':float('nan')})]:
            cache.observe('a','r',3600,'supporters',value,'global',obs)
        self.assertEqual(cache.hour,0)
        cache.observe('a','r',3600,'supporters',0,'global',observation(3700,3600))
        cache.observe('a','r',0,'supporters',999,'global',observation(3701))
        self.assertEqual(fields(cache.values,'a','r',3600,3702)['supporters'],0)
        self.assertEqual(len(cache.values),1)

    def test_native_clock_and_countdown_identify_hour_instead_of_receipt_time(self):
        response=requests.Response();response.headers['Date']='Tue, 01 Dec 2026 11:24:38 GMT'
        body={'extra':{'now':1796124278033},'data':{'delta_time':2122}}
        obs=rank_observation(response,body,1796124268,1796124269)
        self.assertEqual(obs['stat_hour'],1796122800)
        self.assertAlmostEqual(obs['response_at'],1796124278.033)
        with self.assertRaises(RankPeriodMismatch):rank_observation(response,{},3599,3601)
        self.assertNotIn('stat_hour',rank_observation(response,{'extra':{'now':float('nan')}},100,101))

    def test_hour_transition_cannot_relabel_outdated_hourly_rows(self):
        m=self.bare();m.public=SimpleNamespace(rows={});m.update_boards=Mock()
        m.stop_event.wait=lambda seconds:m.stop_event.set()
        client=Mock();client.full_values.side_effect=RankPeriodMismatch('小时切换')
        client.public_room.return_value={'room_id':'1','anchor_id':'2'}
        client.rank.return_value={'ranks':[],'_observation':{'stat_hour':0}}
        with patch.object(m,'guest_client',return_value=client):m.poll()
        client.public_room.assert_called_once();m.update_boards.assert_not_called()

    def bare(self):
        m=Monitor.__new__(Monitor);m.lock=threading.RLock();m.stop_event=threading.Event()
        m.boards={'popularity':[],'top100':[],'hour_start':None};m.hour_metrics=HourlyMetrics()
        return m

    def data(self,at,value=300,supporters='100人助力',hour=0):
        full={'values':{'r':value},'hour_start':hour,'hour_end':hour+3600,'fetched_at':at,'_observation':observation(at,hour)}
        rank={'rank':1,'gap_description':'当前50人气值','contributor_text':supporters,'user':{'id_str':'a','own_room':{'room_ids_str':['r']}}}
        return full,{'ranks':[rank],'_fetched_at':at,'_observation':observation(at,hour)},rank

    def test_missing_full_and_low_room_supplement_do_not_change_board_or_monitor(self):
        m=self.bare();full,data,rank=self.data(100);m.update_boards(data,{},full)
        full,data,rank=self.data(101,None,'');m.update_boards(data,{},full)
        state={'anchor_id':'a','room_id':'r'};worker=SimpleNamespace(state=state,lock=threading.RLock(),stop_event=threading.Event())
        worker.update=lambda **kw:state.update(kw)
        client=Mock();client.rank.return_value={'anchor_info':{'score_desc':'当前10人气值','contributor_text':'9人助力'},'_fetched_at':102,'_observation':observation(102)}
        m.update_popularity(worker,client,full,data,{'anchor_id':'other','room_id':'other'},True,None)
        row=m.boards['popularity'][0]
        self.assertEqual((row['value'],row['supporters']),(300,100))
        self.assertEqual((state['popularity'],state['supporters']),(300,100))
        self.assertEqual((state['popularity_value_at'],state['supporters_at']),(100,100))

    def test_rounded_supporter_updates_preserve_precision_and_freshness_boundaries(self):
        m=self.bare()
        for at,value,text in ((100,300,'9944人助力'),(190,350,'1.0万人助力'),(195,400,'1.1万人助力'),(200,450,'')):
            full,data,rank=self.data(at,value,text)
            m.update_boards(data,{},full)
        board=m.boards['popularity'][0]
        current=fields(m.hour_metrics.values,'a','r',0,201)
        self.assertEqual((current['popularity'],board['value']),(450,450))
        self.assertEqual((current['supporters_at'],current['supporters_last_value']),(100,9944))
        self.assertEqual((board['supporters_approx'],board['supporters_approx_at']),('1.1万人助力',195))
        self.assertEqual((current['supporters_approx'],current['supporters_approx_at']),('1.1万人助力',195))
        self.assertIsNone(current['supporters']);self.assertIsNone(current['supporters_delta'])
        self.assertFalse(current['supporters_stale'])
        self.assertTrue(fields(m.hour_metrics.values,'a','r',0,286)['supporters_stale'])
        self.assertFalse(fields(m.hour_metrics.values,'a','r',3600,3601))

    def test_rounded_reply_and_preceding_exact_reply_cannot_invert_order(self):
        m=self.bare()
        for at,text in ((100,'9952人助力'),(110,'1.0万人助力'),(105,'9970人助力'),(120,'10254人助力')):
            full,data,rank=self.data(at,supporters=text)
            if at==105:
                # A late response may arrive after the previously requested rounded observation.
                data['_observation']['received_at']=111
                m.merge_metrics('a','r',full,data,rank,'global')
                prior=fields(m.hour_metrics.values,'a','r',0,111)
                self.assertIsNone(prior['supporters'])
                self.assertEqual(prior['supporters_at'],100)
            else:m.update_boards(data,{},full)
        current=fields(m.hour_metrics.values,'a','r',0,121)
        self.assertEqual((current['supporters'],current['supporters_at']),(10254,120))
        self.assertIsNone(current['supporters_approx']);self.assertIsNone(current['supporters_delta'])

    def test_rounded_supporters_do_not_enter_numeric_trend_samples(self):
        m=self.bare();full,data,_=self.data(100,supporters='9983人助力');m.update_boards(data,{},full)
        full,data,_=self.data(110,supporters='1.2万人助力');m.update_boards(data,{},full)
        row=SimpleNamespace(stop_event=threading.Event(),view=lambda:{'id':'one','anchor_id':'a','room_id':'r','supporters':9983})
        m.public=SimpleNamespace(rows={'one':row},lock=threading.RLock(),save_traffic=Mock());m.workers={};m.db=Mock();m.db.streamers.return_value=[]
        with patch('live_monitor.collector.time.time',return_value=112):m.sample()
        sample=m.db.snapshot_many.call_args.args[0][0]
        self.assertIsNone(sample['supporters'])
        self.assertEqual(sample['supporters_approx_at'],110)

    def test_partial_board_row_uses_only_its_verified_context_without_another_request(self):
        for context_room,expected in (('r',481234),('other',None)):
            m=self.bare();full,data,rank=self.data(120,None,'2047人助力')
            rank['gap_description']=None
            data.update(_context_room=context_room,_context_anchor='a',anchor_info={'score_desc':'当前481234人气值'})
            m.update_boards(data,{},full)
            state={'anchor_id':'a','room_id':'r'}
            worker=SimpleNamespace(state=state,lock=threading.RLock(),stop_event=threading.Event())
            worker.update=lambda **kw:state.update(kw)
            client=Mock()
            m.update_popularity(worker,client,full,data,{'anchor_id':'a','room_id':context_room},False,rank)
            board=m.boards['popularity'][0]
            self.assertEqual((board['value'],state.get('popularity')),(expected,expected))
            self.assertEqual((board['supporters'], state['supporters']),(2047,2047))
            client.rank.assert_not_called()

    def test_native_rounded_popularity_is_available_when_full_counter_is_absent(self):
        m=self.bare()
        full,data,rank=self.data(100,300);m.update_boards(data,{},full)
        full,data,rank=self.data(195,None,'2047人助力')
        rank['gap_description']='当前12.3万人气值'
        m.update_boards(data,{},full)
        board=m.boards['popularity'][0]
        self.assertIsNone(board['value'])
        self.assertEqual((board['value_approx'],board['value_approx_at']),('当前12.3万人气值',195))
        live=fields(m.hour_metrics.values,'a','r',0,200)
        self.assertFalse(live['popularity_stale']);self.assertIsNone(live['popularity_delta'])
        self.assertEqual(live['supporters'],2047)
        self.assertNotIn('popularity_approx',fields(m.hour_metrics.values,'a','r',3600,3601))

    def test_old_hour_and_late_global_reply_cannot_roll_back_board(self):
        m=self.bare();full,data,_=self.data(3700,hour=3600);m.update_boards(data,{},full)
        full,data,_=self.data(3701,hour=0);m.update_boards(data,{},full)
        full,data,_=self.data(3699,value=1,hour=3600);m.update_boards(data,{},full)
        self.assertEqual(m.boards['hour_start'],3600);self.assertEqual(m.boards['popularity'][0]['value'],300)
        full,data,_=self.data(3701,hour=3600);data['_observation']['stat_hour']=0
        with self.assertRaises(RankPeriodMismatch):m.update_boards(data,{},full)

    def test_mismatched_global_room_is_not_used_for_worker(self):
        m=self.bare();full,data,rank=self.data(100);rank['user']['own_room']['room_ids_str']=['wrong']
        state={'anchor_id':'a','room_id':'r'};worker=SimpleNamespace(state=state,lock=threading.RLock(),stop_event=threading.Event())
        worker.update=lambda **kw:state.update(kw)
        with patch('live_monitor.collector.time.time',return_value=101):
            m.update_popularity(worker,Mock(),full,data,{'anchor_id':'other','room_id':'other'},False,rank)
        self.assertEqual(state['popularity'],300);self.assertNotIn('supporters',state)

    def test_ten_second_sampling_uses_same_canonical_state_as_visible_rows(self):
        m=self.bare();full,data,_=self.data(100);m.update_boards(data,{},full)
        row=SimpleNamespace(stop_event=threading.Event(),view=lambda:{'id':'one','anchor_id':'a','room_id':'r','popularity':1,'supporters':2})
        m.public=SimpleNamespace(rows={'one':row},lock=threading.RLock(),save_traffic=Mock());m.workers={};m.db=Mock();m.db.streamers.return_value=[]
        with patch('live_monitor.collector.time.time',return_value=101):m.sample()
        sample=m.db.snapshot_many.call_args.args[0][0]
        self.assertEqual((sample['popularity'],sample['supporters']),(300,100))


if __name__=='__main__':unittest.main()
