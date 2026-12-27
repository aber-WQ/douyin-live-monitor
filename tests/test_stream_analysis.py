from contextlib import closing
import json
import tempfile
import unittest

from live_monitor.database import Database
from live_monitor.reporting import day_start


class StreamAnalysisTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = self.enterContext(closing(Database(temporary.name)))
        self.anchor,self.room = '6001','912'
        self.streamer = self.db.add_streamer({'web_rid':'9000','anchor_id':self.anchor,'room_id':self.room,
            'nickname':'跨天样例','url':'https://live.douyin.com/9000','status':2})
        self.start = day_start('2026-12-04')-300
        self.end = self.start+720

    def seed(self):
        db,start,end = self.db,self.start,self.end
        db.note_audience_live(self.anchor,self.room,start)
        minutes = {}
        for i in range(12):
            if i==4:
                continue
            at=start+60*i
            rank=(i if i<5 else i-5)*100+50
            minutes[at]={'seconds':54,'weighted':54*(100+10*i),'online':100+10*i,'at':at+48,
                'peak':110+10*i,'source':'guest_ws','continuous_from':start if i<4 else start+300,
                'popularity':rank*100,'popularity_at':at+42,'supporters':rank,'supporters_at':at+48,
                'chat_count':i,'entry_count':2*i,'like_delta':i*10,'like_seconds':48,'follow_events':i//2,
                'share_events':3,'club_joins':1,'club_upgrades':0,'monitor_seconds':60,
                'gift_quantity':2*i,'known_diamonds':22*i,'gift_monitor_seconds':30}
        db.save_audience([(self.anchor,self.room,minutes,None,end-10)])
        db.save_audience_followers(self.anchor,1000,start+10,'profile',self.room,'live')
        db.end_audience(self.anchor,self.room,end,'room_status')
        db.save_audience_followers(self.anchor,1050,end+10,'profile',self.room,'offline')
        with db.connection:
            db.connection.executemany('''INSERT INTO snapshots(streamer_id,room_id,at,hour_start,online) VALUES(?,?,?,?,?)''',
                [(self.streamer,self.room,start+i,int((start+i)//3600)*3600,100+i//10 if i<240 else None if i<300 else 180+i//10)
                 for i in range(0,720,10)])
            for battle,a,b in [('200',120,300),('201',240,360),('202',490,540)]:
                record={'start_observed':battle!='202','finish_observed':battle!='202','first_observed_at':start+a}
                db.connection.execute('INSERT INTO pk_rounds VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (self.anchor,self.room,battle,self.streamer,'2026-12-03',start+a,start+a,None,start+b,start+b,
                     'finished','win',None,'样例对手',json.dumps(record)))
            for key,name,sender,quantity,at,last,value in (
                ('t1','人气票','first',3,71,71,1),('t2','人气票','first',4,135,185,1),
                ('t3','人气票','second',5,210,210,1),('t4','人气票',None,2,310,310,1),
                ('g1','小心心','second',5,405,425,20)):
                db.connection.execute('''INSERT INTO gifts(event_key,streamer_id,room_id,gift_id,gift_name,sender_key,
                      quantity,observed_at,updated_at,unit_diamonds,capture_scope,accounting_version)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (key,self.streamer,self.room,name,name,sender,quantity,start+at,start+last,value,'anchor',2))

    def test_same_scene_across_midnight_with_observed_gift_and_fans(self):
        self.seed()
        r = self.db.analyze_stream(self.streamer,self.room,now=self.end+60)
        i = r['summary']
        self.assertEqual((r['from'],r['to']), (self.start,self.end))
        self.assertEqual(len(r['intervals']),11)
        self.assertEqual(i['online_seconds'],11*54)
        self.assertEqual(i['activity']['entry_count']['count'],124)
        self.assertEqual(i['activity']['club_upgrades']['count'],0)
        self.assertEqual(i['activity']['like_delta']['peak']['start'],self.start+660)
        self.assertEqual(i['ranks']['supporters']['delta'],900)
        self.assertEqual(r['followers']['net'],50)
        self.assertEqual(r['tickets']['tickets'],14)
        self.assertEqual(r['tickets']['senders'],2)
        self.assertEqual(r['tickets']['unlocated'],4)
        self.assertEqual([p['new_senders'] for p in r['tickets']['points'] if 'new_senders' in p],[1,1])
        self.assertAlmostEqual(r['tickets']['concentration']['shares']['1'],105/112)
        self.assertTrue(any(p['break'] for p in r['online'] if p['at']==self.start+300))
        self.assertLess(sum(row['seconds'] for row in r['levels']),720)

    def test_pk_partial_alignment_with_adjacent_rounds_and_crossing_combo(self):
        self.seed()
        r = self.db.analyze_stream(self.streamer,self.room,self.start+76,self.start+570,'200',now=self.end+1)
        self.assertEqual(r['selected_pk']['battle_id'],'200')
        self.assertEqual(r['phases'][1]['duration'],120)
        self.assertEqual(r['phases'][1]['excluded_seconds'],60)
        self.assertEqual(r['phases'][1]['activity']['gift_quantity']['count'],10)
        self.assertEqual(r['tickets']['tickets'],11)
        short = self.db.analyze_stream(self.streamer,self.room,self.start+80,self.start+160,now=self.end+1)
        self.assertEqual(short['tickets']['crossing_groups'],1)
        self.assertIsNone(short['tickets']['tickets'])
        self.assertIsNone(short['summary']['activity']['entry_count']['count'])
        incomplete = self.db.analyze_stream(self.streamer,self.room,battle='202',now=self.end+1)
        self.assertEqual(incomplete['phases'],[])
        self.assertIsNone(self.db.analyze_stream(self.streamer,'913',now=self.end+1))

    def test_retained_legacy_room_and_five_minute_values_remain_read_only(self):
        db,start = self.db,self.start-100*86400
        db.note_audience_live(self.anchor,self.room,start)
        db.end_audience(self.anchor,self.room,start+900,'room_status')
        with db.connection:
            for index in range(3):
                at=start+300*index
                db._save_bucket('audience_five_minutes',self.anchor,self.room,at,
                    {'seconds':290,'weighted':290*(50+index),'online_peak':140,'online':50+index,
                     'at':at+295,'continuous_from':start,'chat_count':30,'monitor_seconds':300})
        r = db.analyze_stream(self.streamer,self.room,now=self.end)
        self.assertEqual([item['interval_seconds'] for item in r['intervals']],[300,300,300])
        self.assertEqual(r['summary']['online_average'],51)
        self.assertIsNone(r['summary']['peak_at'])
        self.assertIsNone(r['summary']['activity']['chat_count']['peak'])
        self.assertFalse(r['tickets']['available'])
        self.assertEqual(sum(item['seconds'] for item in r['levels']),0)
        self.assertEqual(db.analysis_sessions(self.streamer)['items'][0]['room_id'],self.room)
