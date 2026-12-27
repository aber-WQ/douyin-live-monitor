from contextlib import closing
import tempfile
import time
import unittest
from unittest.mock import patch

from live_monitor.app import WorkbenchSettingsInput
from live_monitor.audience import OnlineTraffic, minute_at
from live_monitor.database import Database, retention_cutoff
from live_monitor.message_api import FeedClock
from live_monitor.sampling import _workbench
from types import SimpleNamespace
from live_monitor.vendor.douyin_proto import Common, LikeMessage, Message
from monitor_fixture import ROOM, confirm, fixture_monitor
from pydantic import ValidationError


class DetailInsightsTests(unittest.TestCase):
    def test_pre_upgrade_samples_remain_in_full_scene(self):
        now=int(time.time()//60*60)+5
        with tempfile.TemporaryDirectory() as name, closing(Database(name)) as db:
            identifier=db.add_streamer(ROOM)
            db.note_audience_live(ROOM['anchor_id'],ROOM['room_id'],now-190)
            with db.connection:
                db.connection.executemany('INSERT INTO snapshots(streamer_id,room_id,at,online) VALUES (?,?,?,?)',
                    [(identifier,'801',now-310,210),(identifier,'801',now-240,215),
                     (identifier,'802',now-202,720),(identifier,'801',now-100,235)])
            with patch('time.time',return_value=now):
                points=db.trends([identifier],window='session',room_id='801')['series'][0]['points']
            self.assertEqual([point['online'] for point in points],[210,215,235])

    def test_layout_close_can_commit_newer_write_but_cannot_overwrite_another_window(self):
        with tempfile.TemporaryDirectory() as name, closing(Database(name)) as db:
            writer='a'*32
            first={'mode':'focus'}
            final={'mode':'boards'}
            self.assertTrue(db.save_workbench_settings(0,first,writer,1)['saved'])
            self.assertTrue(db.save_workbench_settings(0,final,writer,2)['saved'])
            self.assertFalse(db.save_workbench_settings(0,first,writer,1)['saved'])
            self.assertTrue(db.save_workbench_settings(2,first,'b'*32,1)['saved'])
            self.assertFalse(db.save_workbench_settings(2,final,writer,3)['saved'])
            self.assertEqual(db.workbench_settings(),{'layout':first,'revision':3})

    def test_changes_use_real_same_segment_endpoints_and_zero_baseline(self):
        traffic = OnlineTraffic()
        end = 1800001010
        for offset in range(-900,1,10):
            traffic.observe((offset+900)//10,end+offset,'guest_ws')
        traffic.refresh_rates()
        rates = traffic.rates(end,'guest_ws')['online_changes']
        self.assertEqual(rates['1']['delta'],6)
        self.assertEqual(rates['5'],{'delta':30,'percent':50.0,'seconds':300})
        self.assertEqual(rates['15'],{'delta':90,'percent':None,'seconds':900})
        self.assertEqual(traffic.rates(end+31,'guest_ws'),{})
        self.assertEqual(traffic.rates(end,'gift_ws'),{})
        # Same room but a sample gap cannot bridge the expired window.
        traffic.observe(0,end+31,'guest_ws')
        self.assertEqual(traffic.rates(end+31,'guest_ws'),{})
        traffic.refresh_rates()
        self.assertEqual(traffic.rates(end+31,'guest_ws'),{})

    def test_missing_create_time_uses_verified_frame_on_both_feeds(self):
        for source in ('guest_ws', 'gift_ws'):
            with self.subTest(source=source), fixture_monitor(gift=False) as (monitor, key):
                confirm(monitor, key)
                room = monitor.public.row(key)
                start = minute_at(time.time()) + 35
                peer = SimpleNamespace(feed_clock=FeedClock())
                with patch('time.time', return_value=start):
                    room.break_traffic('801', opening=True, source=source, connection=peer)

                def receive(offset, value, mid, room_id=801, connection=peer, native=0):
                    at = start + offset
                    peer.feed_clock.sample(None, 0, at)
                    message = LikeMessage(common=Common(room_id=room_id, create_time=native), total=value)
                    event = Message(method='WebcastLikeMessage', payload=bytes(message), msg_id=mid)
                    with patch('time.time', return_value=at+.2):
                        room.interaction(event, ROOM, source, connection)

                receive(0, 1000, 1)
                receive(0, 1001, 2)
                receive(2, 9000, 1)  # replay of the first ID
                receive(3, 9999, 3, room_id=802)
                receive(4, 9999, 4, connection=object())
                for offset in range(10, 61, 10):
                    receive(offset, 1000+offset, offset)
                receive(60, 1061, 61)
                room.traffic.refresh_rates()
                self.assertEqual(room.traffic.rates(start+60, source)['recent_likes']['per_minute'], 60)
                self.assertEqual(room.state['session_likes'], 1061)
                row = dict(ROOM, stream_status='live')
                samples = [(room, row)]
                # Compare before and after each bucket is flushed. Re-publishing must not double it.
                for offset in (60, 60, 90, 155):
                    monitor.public.save_traffic(samples, start+offset)
                    _workbench(monitor, [row], samples, start+offset)
                    result = monitor.workbench_data[1][('900', '801')]
                    self.assertEqual((result['like_delta'], result['like_seconds']), (60, 60), (offset,room.traffic.minutes))
                receive(185, 1500, 62)
                receive(195, 1550, 63, native=start+195)
                self.assertFalse(room.traffic.rates(start+195, source).get('recent_likes'))
                self.assertFalse(sum(b.get('like_delta', 0) for b in room.traffic.minutes.values()))
                receive(205, 1550, 64, native=start+205)
                self.assertEqual(sum(b.get('like_seconds', 0) for b in room.traffic.minutes.values()), 10)
                room.break_traffic('801')
                receive(206, 1700, 65)
                self.assertEqual(room.state['session_likes'], 1550)

    def test_recent_likes_discard_decrease_and_reconnect_without_overwriting_total(self):
        with fixture_monitor(gift=False) as (monitor, identifier):
            confirm(monitor,identifier)
            room = monitor.public.row(identifier)
            start = int(time.time())

            def receive(value, at, room_id=801):
                message = LikeMessage(common=Common(room_id=room_id,create_time=at),total=value)
                with patch('time.time',return_value=at):
                    room.interaction(Message(method='WebcastLikeMessage',payload=bytes(message)),ROOM,'guest_ws')

            for offset in range(0,61,10):
                receive(1000+offset,start+offset)
            room.traffic.refresh_rates()
            self.assertEqual(room.traffic.rates(start+60,'guest_ws')['recent_likes']['per_minute'],60)
            receive(20,start+61,room_id=802)
            self.assertIn('recent_likes',room.traffic.rates(start+61,'guest_ws'))
            receive(20,start+62)
            self.assertEqual(room.state['session_likes'],1060)
            self.assertEqual(room.traffic.rates(start+62,'guest_ws'),{})
            receive(1070,start+65)
            self.assertEqual(sum(row.get('like_delta',0) for row in room.traffic.minutes.values()),60)
            for offset in range(75,126,10):
                receive(1070+offset-65,start+offset)
            room.traffic.refresh_rates()
            self.assertEqual(room.traffic.rates(start+125,'guest_ws')['recent_likes']['seconds'],60)
            room.break_traffic(ROOM['room_id'])
            self.assertEqual(room.traffic.rates(start+125,'guest_ws'),{})

    def test_full_scene_prefers_samples_then_uses_exact_archive_timestamps(self):
        now = int(time.time())
        cutoff = retention_cutoff(now)
        first = minute_at(now-100*86400)
        archived = first+300
        minute = minute_at(cutoff-60)
        with tempfile.TemporaryDirectory() as name, closing(Database(name)) as db:
            identifier = db.add_streamer(ROOM)
            anchor,room = ROOM['anchor_id'],ROOM['room_id']
            db.note_audience_live(anchor,room,first)
            with db.connection:
                db.connection.execute('''INSERT INTO audience_five_minutes
                    (anchor_id,room_id,minute,seconds,weighted,online,at) VALUES (?,?,?,1,1,17,?)''',
                    (anchor,room,archived,archived+25))
                db.connection.execute('''INSERT INTO audience_minutes
                    (anchor_id,room_id,minute,seconds,weighted,online,at,popularity,popularity_at) VALUES (?,?,?,5,75,22,?,14,?)''',
                    (anchor,room,minute,minute+20,minute+19))
                db.connection.executemany('INSERT INTO snapshots(streamer_id,room_id,at,online) VALUES (?,?,?,?)',
                    [(identifier,room,now-610,81),(identifier,room,now-390,None),
                     (identifier,'99999',now-70,99),(identifier,room,now-10,92)])
            with patch('time.time',return_value=now):
                trend=db.trends([identifier],window='session',room_id=room)
                recent=db.trends([identifier],window='30m')
            points=trend['series'][0]['points']
            self.assertEqual(trend['from'],first)
            self.assertEqual([(p['at'],p.get('interval_seconds'),p['online']) for p in points if 'online' in p],
                [(archived+25,300,17),(minute+20,60,22),(now-610,None,81),(now-390,None,None),(now-10,None,92)])
            self.assertIn((minute+19,14),[(p['at'],p.get('popularity')) for p in points])
            self.assertTrue(all(p['room_id']==room for p in points))
            self.assertEqual(recent['bucket_seconds'],10)

    def test_layout_atomic_import_competing_edits_and_restart(self):
        with tempfile.TemporaryDirectory() as name:
            old = {'mode':'boards','columns':['status'],'order':['status'],'widths':{},'heights':{},
                   'collapsed':{},'ranges':{},'chartType':'line','split':61,'filters':{'query':'分组'}}
            with closing(Database(name)) as db:
                self.assertEqual(db.workbench_settings(),{'layout':None,'revision':0})
                layout=WorkbenchSettingsInput(revision=0,layout=old).layout.model_dump()
                self.assertTrue(db.save_workbench_settings(0,layout)['saved'])
                refused = db.save_workbench_settings(0,{**layout,'split':66})
                self.assertFalse(refused['saved'])
                self.assertEqual(refused['layout']['split'],61)
                self.assertEqual(db.save_workbench_settings(1,layout)['revision'],1)
            with closing(Database(name)) as db:
                self.assertEqual(db.workbench_settings(),{'layout':layout,'revision':1})
                with self.assertRaises(ValidationError):
                    WorkbenchSettingsInput(revision=1,layout={**old,'widths':{'status':False}})
