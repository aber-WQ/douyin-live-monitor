from contextlib import closing
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from live_monitor.audience import OnlineTraffic, minute_at
from live_monitor.database import Database
from live_monitor.follower_metrics import ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE, profile_followers
from live_monitor.health import state_for
from live_monitor.public_monitor import EventHeader, EventLabel, GuestConsumer, ObservedClub, ObservedSocial
from live_monitor.reporting import day_start
from live_monitor.vendor.douyin_proto import ChatMessage, Common, LikeMessage, MemberMessage, Message, RoomUserSeqMessage
from monitor_fixture import ROOM, confirm, fixture_monitor


class AudienceTests(unittest.TestCase):
    def setUp(self):
        self.start = day_start('2026-11-29')

    def test_online_integrates_observed_intervals_and_excludes_gaps(self):
        traffic = OnlineTraffic()
        sequence = [(50, 20, 'guest_ws'), (55, 10, 'guest_ws'), (67, 30, 'guest_ws'),
                    (75, 0, 'guest_ws'), (112, 45, 'guest_ws'), (115, 60, 'gift_ws'),
                    (113, 500, 'gift_ws'), (130, 30, 'gift_ws')]
        for offset, value, source in sequence:
            traffic.observe(value, self.start + offset, source)
        traffic.disconnect()
        traffic.observe(999, self.start + 140, 'gift_ws')
        self.assertEqual(sum(row['seconds'] for row in traffic.minutes.values()), 40)
        self.assertEqual(sum(row['weighted'] for row in traffic.minutes.values()), 1360)
        self.assertEqual(traffic.minutes[self.start+60]['online'], 60)

    def test_midnight_and_retention_keep_scene_and_daily_coverage(self):
        with tempfile.TemporaryDirectory() as name, closing(Database(name)) as db:
            identifier = db.add_streamer(ROOM)
            first = self.start + 86380
            db.note_audience_live(ROOM['anchor_id'], ROOM['room_id'], first)
            traffic = OnlineTraffic()
            traffic.observe(80, first, 'guest_ws')
            traffic.observe(100, first+25, 'guest_ws')
            traffic.observe(0, first+45, 'guest_ws')
            db.save_audience([(ROOM['anchor_id'], ROOM['room_id'], traffic.minutes, (first+20, 8000), first+45)])
            db.end_audience(ROOM['anchor_id'], ROOM['room_id'], first+46, 'control')
            db.prune(first+86400*8)
            report = db.audience_detail(identifier, ROOM['room_id'], now=first+100)
            self.assertEqual([d['sessions'] for d in report['days']], [1, 1])
            self.assertEqual([d['online_seconds'] for d in report['days']], [25, 20])
            self.assertEqual(report['minutes'][0]['online_net'], -80)
            self.assertEqual(report['room']['final_popularity'], 8000)
            self.assertEqual(report['room']['online_peak'], 100)
            self.assertAlmostEqual(report['room']['average_online'], 4000/45)
            self.assertEqual(report['room']['detected_end_at'], first+46)

    def test_restart_keeps_count_and_breaks_minute_comparison(self):
        with tempfile.TemporaryDirectory() as name:
            anchor, room = ROOM['anchor_id'], ROOM['room_id']
            t = self.start
            with closing(Database(name)) as db:
                id_ = db.add_streamer(ROOM)
                db.note_audience_live(anchor, room, t+1)
                traffic = OnlineTraffic()
                traffic.observe(10, t+40, 'guest_ws')
                traffic.observe(20, t+55, 'guest_ws')
                db.save_audience([(anchor, room, traffic.minutes, None, t+55)])
            with closing(Database(name)) as db:
                db.note_audience_live(anchor, room, t+65)
                traffic = OnlineTraffic()
                traffic.observe(50, t+66, 'guest_ws')
                traffic.observe(60, t+72, 'guest_ws')
                db.save_audience([(anchor, room, traffic.minutes, None, t+72)])
                report = db.audience_detail(id_, room, now=t+100)
                self.assertEqual(report['room']['first_seen'], t+1)
                self.assertEqual(report['today']['sessions'], 1)
                self.assertEqual(report['today']['online_seconds'], 21)
                self.assertIsNone(report['minutes'][0]['online_net'])
                db.note_audience_live(anchor, 'new-room', t+101)
                report = db.audience_detail(id_, room, now=t+102)
                self.assertEqual(report['today']['sessions'], 2)
                self.assertEqual(report['room']['end_source'], 'next_room')

    def test_equal_timestamp_pages_and_transaction_rolls_back(self):
        with tempfile.TemporaryDirectory() as name, closing(Database(name)) as db:
            identifier = db.add_streamer(ROOM)
            anchor = ROOM['anchor_id']
            for index in range(25):
                db.note_audience_live(anchor, str(index), self.start)
            part = db.audience_detail(identifier, now=self.start+20)
            rest = db.audience_detail(identifier, before=part['next_before'][0],
                                      before_room=part['next_before'][1], now=self.start+20)
            self.assertEqual(len({r['room_id'] for r in part['sessions']+rest['sessions']}), 25)
            with patch.object(db, '_audience_minute', side_effect=sqlite3.OperationalError('fixture')):
                with self.assertRaises(sqlite3.OperationalError):
                    db.save_audience([(anchor, 'rollback', {self.start: {}}, None, self.start)])
            self.assertIsNone(db.audience_detail(identifier, 'rollback', now=self.start+20)['room'])

    def test_real_wire_shape_accepts_only_valid_online_room_and_fresh_epoch(self):
        with fixture_monitor(gift=False) as (monitor, identifier):
            confirm(monitor, identifier)
            row = monitor.public.row(identifier)
            consumer = GuestConsumer(row,ROOM['room_id'])
            with patch('time.time', return_value=self.start):
                consumer.opened()
            for offset, room_id in [(-5, 801), (2, 802), (4, 801)]:
                msg = RoomUserSeqMessage(common=Common(room_id=room_id, create_time=int((self.start+offset)*1000)),
                                         total=100, total_user=9000, total_pv_for_anchor='0.9万')
                with patch('time.time', return_value=self.start+5):
                    consumer.process(Message(method='WebcastRoomUserSeqMessage', payload=bytes(msg)), ROOM, 0)
            rows = row.traffic.minutes
            self.assertEqual(list(rows), [minute_at(self.start)])
            self.assertEqual(rows[self.start]['at'], self.start+4)
            self.assertTrue(all('total_user' not in item and 'total_pv_for_anchor' not in item for item in rows.values()))

    def test_health_preserves_normal_account_flow_and_distinguishes_staleness(self):
        row = {'enabled': True, 'stream_status': 'live', 'gift_status': 'collecting'}
        challenge = {'guest_verification_required'}
        self.assertEqual(state_for(row, 100, 'account', 99, 95, challenge), 'normal')
        self.assertEqual(state_for(row, 100, 'account', 1, 95, set()), 'waiting')
        self.assertEqual(state_for(row, 100, None, None, 95, challenge), 'verification')
        self.assertEqual(state_for(row, 100, None, None, None, {'http_429'}), 'limited')
        self.assertEqual(state_for({**row,'stream_status':'offline'}, 100, None, None, None, challenge), 'offline')

    def test_room_events_are_deduplicated_and_likes_only_measure_valid_intervals(self):
        with fixture_monitor(gift=False) as (monitor, identifier):
            confirm(monitor, identifier)
            row=monitor.public.row(identifier)
            with patch('time.time',return_value=self.start):
                row.break_traffic(ROOM['room_id'],opening=True)

            def observe(kind, cls, offset, msg_id, room_id=801, **fields):
                at=self.start+offset
                msg=cls(common=Common(room_id=room_id,msg_id=msg_id,create_time=int(at*1000)),**fields)
                with patch('time.time',return_value=max(at+1,self.start+2)):
                    row.process(Message(method='Webcast'+kind,payload=bytes(msg)),ROOM,0)

            observe('ChatMessage',ChatMessage,4,1,content='must not be persisted')
            observe('ChatMessage',ChatMessage,4,1,content='must not be persisted')
            observe('ChatMessage',ChatMessage,5,2,room_id=9999)
            observe('ChatMessage',ChatMessage,6,3,send_review=True)
            observe('MemberMessage',MemberMessage,7,4,action=1)
            observe('MemberMessage',MemberMessage,8,5,action=2)
            observe('MemberMessage',MemberMessage,-8,6,action=1)
            untimed=ChatMessage(common=Common(room_id=801,msg_id=15),content='second observed chat')
            with patch('time.time',return_value=self.start+12):
                row.process(Message(method='WebcastChatMessage',payload=bytes(untimed)),ROOM,0)
            observe('LikeMessage',LikeMessage,8,7,total=500)
            observe('LikeMessage',LikeMessage,22,8,total=510)
            observe('LikeMessage',LikeMessage,61,9,total=560)
            observe('LikeMessage',LikeMessage,62,10,total=562)
            with monitor.db.lock,monitor.db.connection:
                for qty,price in [(2,3),(1,None)]:
                    monitor.db._stage_gift_minute(ROOM['anchor_id'],ROOM['room_id'],self.start+15,qty,price)
            row.flush_traffic(self.start+130)
            report=monitor.db.audience_detail(identifier,ROOM['room_id'],now=self.start+130)
            session=report['room']
            self.assertEqual([session[k] for k in ('chat_count','entry_count','like_delta','gift_quantity','known_diamonds','unpriced_quantity')],
                             [2,1,12,3,6,1])
            self.assertIsNone(report['minutes'][0]['gift_quantity'])
            self.assertNotIn('must not be persisted',str(report))

    def test_90_day_compaction_is_atomic_idempotent_and_keeps_daily_totals(self):
        with tempfile.TemporaryDirectory() as name, closing(Database(name)) as db:
            identifier=db.add_streamer(ROOM)
            anchor,room=ROOM['anchor_id'],ROOM['room_id']
            now=self.start+92*86400
            db.note_audience_live(anchor,room,self.start)
            first={'seconds':50,'weighted':500,'peak':20,'online':10,'at':self.start+55,'continuous_from':self.start,
                   'chat_count':5,'popularity':100,'popularity_at':self.start+50,'popularity_peak':100}
            second={**first,'weighted':2000,'peak':45,'online':40,'at':self.start+115,'chat_count':7,
                    'popularity':90,'popularity_at':self.start+110,'popularity_peak':90}
            db.save_audience([(anchor,room,{self.start:first,self.start+60:second},None,self.start+115)])
            db.connection.execute("CREATE TRIGGER test_failed_delete BEFORE DELETE ON audience_minutes BEGIN SELECT RAISE(ABORT,'fixture'); END")
            with self.assertRaises(sqlite3.IntegrityError):db.compact_audience(now,groups=1)
            self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM audience_five_minutes').fetchone()[0],0)
            db.connection.execute('DROP TRIGGER test_failed_delete')
            self.assertEqual(len(db.audience_intervals(identifier,room,self.start,now,60)),2)
            self.assertEqual(db.compact_audience(now,groups=1),2)
            self.assertEqual(db.compact_audience(now,groups=1),0)
            rows=db.audience_intervals(identifier,room,self.start,now,60)
            self.assertEqual(len(rows),1)
            self.assertEqual([rows[0][k] for k in ('interval_seconds','seconds','average_online','chat_count','online_peak','popularity','popularity_peak')],
                             [300,100,25,12,45,90,100])
            self.assertIsNone(rows[0]['gift_quantity'])
            report=db.audience_detail(identifier,room,now=now)
            self.assertEqual(report['days'][0]['chat_count'],12)
            self.assertEqual(report['hours'][0]['popularity'],90)
            self.assertEqual(report['hours'][0]['popularity_peak'],100)
            late={'seconds':0.,'weighted':0.,'chat_count':3}
            db.save_audience([(anchor,room,{self.start+120:late},None,None)])
            timeline=db.audience_intervals(identifier,room,self.start,now,60)
            self.assertEqual([(row['interval_seconds'],row['chat_count']) for row in timeline],[(300,15)])
            self.assertEqual(db.audience_detail(identifier,room,now=now)['days'][0]['chat_count'],15)

    def test_likes_observed_through_midnight_are_credited_once_to_later_sample(self):
        traffic=OnlineTraffic()
        edge=self.start+86400
        traffic.observe_likes(900,edge-3,'guest_ws')
        traffic.observe_likes(915,edge+2,'guest_ws')
        traffic.observe_likes(915,edge+2,'guest_ws')
        traffic.observe_likes(800,edge+4,'guest_ws')
        traffic.observe_likes(920,edge+6,'guest_ws')
        traffic.disconnect()
        traffic.observe_likes(940,edge+8,'guest_ws')
        traffic.observe_likes(950,edge+12,'gift_ws')
        self.assertNotIn('like_delta',traffic.minutes[edge-60])
        self.assertEqual(traffic.minutes[edge]['like_delta'],20)
        self.assertEqual((traffic.minutes[edge-60]['like_seconds'],traffic.minutes[edge]['like_seconds']),(3,6))

    def test_message_coverage_and_native_peaks_are_independent_from_periodic_samples(self):
        traffic=OnlineTraffic()
        base=self.start+3600
        traffic.observe_packet(base+1,'guest_ws')
        traffic.observe_packet(base+10,'guest_ws')
        traffic.disconnect()
        traffic.observe_packet(base+12,'gift_ws')
        traffic.observe_packet(base+25,'gift_ws')
        traffic.observe(80,base+15,'gift_ws')
        traffic.observe(100,base+25,'gift_ws')
        for offset,value in [(10,123),(11,530),(12,400)]:
            row={'hour_start':base,'popularity':value,'popularity_value_at':base+offset}
            traffic.observe_fast_rank(row,base+offset)
        traffic.observe_rank(row,base+12)
        traffic.observe(110,base+29,'guest_http')
        record=traffic.minutes[base]
        self.assertEqual((record['monitor_seconds'],record['gift_monitor_seconds'],record['seconds']),(22,13,10))
        self.assertEqual((record['observed_popularity_peak'],record['popularity_peak'],record['peak'],
                          record['message_online_peak']),(530,400,110,100))

    def test_exact_owner_followers_and_comparable_snapshot_history(self):
        anchor, room = '72673737181', ROOM['room_id']
        body = {'status_code':0,'data':{'id_str':anchor,'follow_info':{'follower_count':33453338,'follower_count_str':'0'}}}
        self.assertEqual(profile_followers(body,anchor),33453338)
        self.assertIsNone(profile_followers(body,'1234567'))
        for invalid in ('1000','3.3万',True,0,None):
            body['data']['follow_info']['follower_count']=invalid
            self.assertIsNone(profile_followers(body,anchor))
        start=self.start+86350
        with tempfile.TemporaryDirectory() as name:
            with closing(Database(name)) as db:
                identifier=db.add_streamer({**ROOM,'anchor_id':anchor})
                db.note_audience_live(anchor,room,start)
                db.save_audience_followers(anchor,100,start+1,PROFILE_SOURCE,room,'live')
                db.save_audience_followers(anchor,90,start,PROFILE_SOURCE)
                db.save_audience_followers(anchor,120,start+2,PROFILE_SOURCE,room,'offline')
                db.end_audience(anchor,room,start+60,'confirmed_offline')
                db.save_audience_followers(anchor,118,start+61,ACCOUNT_PROFILE_SOURCE,room,'offline')
                db.save_audience_followers(anchor,140,start+86400*3,PROFILE_SOURCE)
                db.prune(start+86400*10)
            with closing(Database(name)) as db:
                result=db.audience_detail(identifier,room,now=start+86400*10)
                self.assertEqual([r['net'] for r in result['followers']],[None,-2,None])
                self.assertEqual((result['room']['followers_first'],result['room']['followers_end'],
                                  result['room']['followers_net']),(100,118,18))
                db.note_audience_live(anchor,room,start+62)
                self.assertIsNone(db.audience_detail(identifier,room,now=start+70)['room']['followers_end'])

    def test_cached_http_online_does_not_extend_freshness_or_replace_newer_ws_sample(self):
        with fixture_monitor(gift=False) as (monitor, identifier):
            confirm(monitor, identifier)
            public = monitor.public.row(identifier)
            room = {**ROOM, 'online': 123}
            snapshot = {'stream_status': 'live', 'stream_status_at': self.start,
                        'status_check': {'confirmed_http_source': 'account'}}
            monitor.public.changed(identifier, snapshot, room)
            self.assertEqual(public.state['online_at'], self.start)
            self.assertEqual(public.state['normal_source'], 'account_http')
            public.online(200, 'guest_ws', ROOM['room_id'])
            snapshot_at = public.state['online_at']
            monitor.public.changed(identifier, snapshot, room)
            self.assertEqual((public.state['online'], public.state['online_at'], public.state['normal_source']),
                             (200, snapshot_at, 'guest_ws'))

    def test_long_scene_donor_union_survives_cleanup_restart_and_room_switch(self):
        from live_monitor.vendor.douyin_proto import GiftMessage,GiftStruct,User

        def gift(db, identifier, room, sender, at, message_id):
            msg=GiftMessage(common=Common(room_id=int(room),msg_id=message_id,create_time=int(at*1000)),
                            gift_id=7,repeat_count=1,repeat_end=1,gift=GiftStruct(id=7,diamond_count=3),
                            user=User(id=sender),to_user=User(id=int(ROOM['anchor_id'])))
            with patch('time.time',return_value=at):
                self.assertEqual(db.gift(identifier,room,msg,str(message_id),at-60,ROOM['anchor_id']),1)

        with tempfile.TemporaryDirectory() as name:
            anchor,room=ROOM['anchor_id'],ROOM['room_id']
            first=self.start+10
            final=first+8*86400
            with closing(Database(name)) as db:
                identifier=db.add_streamer(ROOM)
                db.note_audience_live(anchor,room,first)
                gift(db,identifier,room,1,first,1)
                gift(db,identifier,room,2,first+1,2)
                db.note_audience_live(anchor,'802',first+3)
                gift(db,identifier,'802',1,first+4,3)
                db.note_audience_live(anchor,room,first+5)
                db.connection.execute("CREATE TRIGGER test_prune_aborted BEFORE DELETE ON gifts BEGIN SELECT RAISE(ABORT,'fixture'); END")
                with self.assertRaises(sqlite3.IntegrityError):db.prune(final)
                self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM audience_sender_archive').fetchone()[0],0)
                self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],3)
                db.connection.execute('DROP TRIGGER test_prune_aborted')
                db.prune(final)
                self.assertEqual(db.connection.execute('SELECT COUNT(*) FROM gifts').fetchone()[0],0)
                self.assertEqual(db.connection.execute('SELECT COUNT(DISTINCT token) FROM audience_sender_archive').fetchone()[0],3)
            with closing(Database(name)) as db:
                gift(db,identifier,room,1,final,4)
                gift(db,identifier,room,3,final+1,5)
                rows={minute_at(final):{'seconds':0.,'weighted':0.,'gift_quantity':4}}
                db.save_audience([(anchor,room,rows,None,final+1)])
                db.end_audience(anchor,room,final+2,'control')
                db.save_audience_donors(db.audience_closed_donors())
                db.prune(final+8*86400)
                self.assertEqual(db.audience_closed_donors(),[])
                result=db.audience_detail(identifier,room,now=final+10)['room']
                self.assertEqual((result['unique_senders'],result['sender_coverage']),(3,'observed'))
                other=db.audience_detail(identifier,'802',now=final+10)['room']
                self.assertEqual(other['unique_senders'],1)

    def test_social_events_accept_only_observed_enum_and_template_pairs(self):
        with fixture_monitor(gift=False) as (monitor, identifier):
            confirm(monitor, identifier)
            row=monitor.public.row(identifier)
            variants=[('Social',ObservedSocial,1,'room_follow_msg'),('Social',ObservedSocial,3,'room_share_msg'),
                      ('Social',ObservedSocial,2,'room_share_msg'),('Social',ObservedSocial,1,'unverified'),
                      ('Fansclub',ObservedClub,2,'fansclub_participate_v2'),('Fansclub',ObservedClub,1,'fansclub_participate_v2'),
                      ('Fansclub',ObservedClub,1,'fansclub_level_up_v2'),('Fansclub',ObservedClub,6,'fansclub_level_up_v2')]
            with patch('time.time',return_value=self.start+10):
                for i,(method,protocol,action,tag) in enumerate(variants,1):
                    wire=protocol(common=EventHeader(room_id=801,msg_id=i,display=EventLabel(key=tag)),action=action)
                    event=Message(method=f'Webcast{method}Message',payload=bytes(wire))
                    row.interaction(event,ROOM,'guest_ws')
                    row.interaction(event,ROOM,'gift_ws')
            result=row.traffic.minutes[self.start]
            self.assertEqual([result[k] for k in ('follow_events','share_events','club_joins','club_upgrades','event_sources')],[1,1,1,1,1])
