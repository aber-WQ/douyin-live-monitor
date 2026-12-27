from contextlib import closing
import json
import tempfile
import unittest

from live_monitor.database import Database
from live_monitor.follower_metrics import ACCOUNT_PROFILE_SOURCE, PROFILE_SOURCE
from live_monitor.reporting import day_start
from monitor_fixture import ROOM


class WorkbenchTests(unittest.TestCase):
    def test_group_lifecycle_does_not_change_monitoring_or_history(self):
        with tempfile.TemporaryDirectory() as data, closing(Database(data)) as db:
            identifier=db.add_streamer(ROOM)
            db.set_gift_enabled(identifier,True)
            db.open_session(identifier,ROOM['room_id'])
            db.edit_monitor_group('create',' 核心组 ')
            db.edit_monitor_group('create','备用组')
            db.edit_streamer_organization(identifier,{'group_name':'核心组','tags':[' 常看 ','PK','PK'],'favorite':True,'note':'测试备注'})
            with self.assertRaises(ValueError):
                db.edit_monitor_group('rename','核心组','备用组')
            db.edit_monitor_group('rename','核心组','第一组')
            self.assertEqual(db.streamers()[0]['group_name'],'第一组')
            db.edit_monitor_group('delete','第一组')
            with closing(Database(data)) as reopened:
                row=reopened.streamers()[0]
                self.assertEqual((row['id'],row['enabled'],row['gift_enabled'],row['group_name'],row['note'],row['favorite']),
                                 (identifier,1,1,'','测试备注',1))
                self.assertEqual(json.loads(row['tags']),['常看','PK'])
                self.assertEqual(reopened.monitor_groups(),['备用组'])
                self.assertEqual(reopened.connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0],1)

    def test_snapshot_is_scoped_and_compares_only_adjacent_profiles(self):
        with tempfile.TemporaryDirectory() as data, closing(Database(data)) as db:
            start=day_start('2026-11-28')
            db.save_audience_followers('900',1200,start,PROFILE_SOURCE)
            db.save_audience_followers('900',1213,start+86400,ACCOUNT_PROFILE_SOURCE)
            db.save_audience_followers('901',500,start+86400,ACCOUNT_PROFILE_SOURCE)
            db.note_audience_live('900','801',start)
            db.note_audience_live('900','802',start)
            with db.connection:
                db.connection.execute('UPDATE audience_sessions SET online_weighted=200,online_seconds=10,chat_count=3 WHERE room_id=?',('801',))
            followers,sessions=db.workbench_metrics(['900'],[('900','801')])
            self.assertEqual((followers['900']['followers'],followers['900']['followers_net']),(1213,13))
            self.assertEqual(set(followers),{'900'})
            room=sessions['900','801']
            self.assertEqual((room['average_online'],room['chat_count'],room['entry_count']),(20,3,None))
            self.assertEqual(set(sessions),{('900','801')})

    def test_month_counts_only_distinct_recorded_beijing_days(self):
        with tempfile.TemporaryDirectory() as data, closing(Database(data)) as db:
            identifier=db.add_streamer(ROOM)
            anchor=ROOM['anchor_id']
            dec=day_start('2026-12-01')
            db.note_audience_live(anchor,'801',dec-1)
            db.note_audience_live(anchor,'801',dec+1)
            db.note_audience_live(anchor,'802',dec+60)
            db.note_audience_live(anchor,'803',dec+3*86400)
            db.note_audience_live(anchor,'804',dec+10*86400)
            db.note_audience_live('901','805',dec+86400)
            at=dec+4*86400+60
            calendar=db.live_calendar(identifier,now=at)
            self.assertEqual(calendar,{'month':'2026-12','today':'2026-12-05','days':['2026-12-01','2026-12-04']})
            metrics,_=db.workbench_metrics([anchor,'901','902'],[],at)
            self.assertEqual([metrics[key]['month_live_days'] for key in (anchor,'901','902')],[2,1,0])
            self.assertIsNone(metrics[anchor]['followers'])
            db.remove_streamer(identifier)
            replacement=db.add_streamer(ROOM)
            self.assertEqual(db.live_calendar(replacement,now=at),calendar)
            january,_=db.workbench_metrics([anchor],[],day_start('2027-01-01'))
            self.assertEqual((january[anchor]['live_month'],january[anchor]['month_live_days']),('2027-01',0))
