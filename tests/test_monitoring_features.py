"""Local-only capacity, ordering, migration and exact comparison contracts."""
import os
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from live_monitor.capacity import CollectionCapacity
from live_monitor.collector import Monitor
from live_monitor.database import Database


class MonitoringFeatures(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.db=Database(self.temp.name)
        self.ids=[self.db.add_streamer(dict(web_rid=str(100001+i),anchor_id=str(900+i),nickname=f'合成主播{i}',url=f'https://live.douyin.com/{100001+i}')) for i in range(3)]

    def tearDown(self):
        self.db.close();self.temp.cleanup()

    def test_order_persists_without_changing_enable_scope_or_salt(self):
        self.db.set_enabled(self.ids[1],False)
        self.db.set_gift_scope(self.ids[0],'room')
        before=self.db.salt
        self.db.reorder_streamers(self.ids[::-1])
        self.db.close();self.db=Database(self.temp.name)
        self.assertEqual([r['id'] for r in self.db.streamers()],self.ids[::-1])
        self.assertEqual(self.db.salt,before)
        self.assertFalse(self.db.streamers()[1]['enabled'])
        self.assertEqual(self.db.streamers()[2]['gift_scope'],'room')

    def test_stale_partial_or_duplicate_order_rejected_atomically(self):
        for order in [self.ids[:2],self.ids+['unknown'],[self.ids[0]]*3]:
            with self.assertRaises(ValueError):self.db.reorder_streamers(order)
            self.assertEqual([r['id'] for r in self.db.streamers()],self.ids)

    def test_add_after_reorder_appends_and_restore_preserves_position(self):
        self.db.reorder_streamers(self.ids[::-1]);self.db.remove_streamer(self.ids[1])
        self.db.add_streamer(dict(web_rid='100002',anchor_id='901',nickname='重新添加',url='https://live.douyin.com/100002'))
        newest=self.db.add_streamer(dict(web_rid='100005',anchor_id='905',nickname='新主播',url='https://live.douyin.com/100005'))
        self.assertEqual([r['id'] for r in self.db.streamers()],self.ids[::-1]+[newest])

    def test_legacy_order_migration_keeps_created_order(self):
        self.db.close()
        connection=sqlite3.connect(self.temp.name+'/monitor.db')
        connection.execute('ALTER TABLE streamers DROP COLUMN sort_order');connection.commit();connection.close()
        self.db=Database(self.temp.name)
        self.assertEqual([r['id'] for r in self.db.streamers()],self.ids)

    def test_trends_keep_unknown_hour_and_scene_boundaries_and_downsample(self):
        now=int(time.time()//30)*30
        data=[(now-58,'r1',1,30,None,4),(now-57,'r1',1,31,None,5),
              (now-56,'r1',2,32,10,None),(now-55,'r2',2,33,11,None)]
        with self.db.connection:
            self.db.connection.executemany('INSERT INTO snapshots(streamer_id,room_id,at,hour_start,online,popularity,supporters) VALUES (?,?,?,?,?,?,?)',
                [(self.ids[0],scene,at,hour,online,pop,support) for at,scene,hour,online,pop,support in data])
        result=self.db.trends([self.ids[0]],1)
        points=result['series'][0]['points']
        self.assertEqual(len(points),3)
        self.assertIsNone(points[0]['popularity'])
        self.assertEqual([p['online'] for p in points],[31,32,33])
        self.assertEqual([p['room_id'] for p in points],['r1','r1','r2'])
        self.assertEqual([p['hour_start'] for p in points],[1,2,2])

    def test_invalid_or_removed_trend_target_rejected(self):
        self.db.remove_streamer(self.ids[0])
        for ids,hours in [([self.ids[0]],1),(self.ids*8,1),([self.ids[1]],3)]:
            with self.assertRaises(ValueError):self.db.trends(ids,hours)

    def test_stale_snapshot_values_not_drawn_as_current(self):
        row={'id':self.ids[0],'online':15,'online_stale':True,'popularity':90,'supporters':5,'popularity_at':time.time()-100}
        self.db.snapshot(row)
        latest=self.db.latest(self.ids[0])
        for name in ['online','popularity','supporters']:self.assertIsNone(latest[name])

    def test_legacy_mode_and_environment_cannot_select_retired_capture(self):
        from live_monitor.collection_control import CollectionControl
        self.db.set_setting('collection',{'transport':'browser','max_rooms':4})
        with patch.dict(os.environ,{'DOUYIN_MONITOR_TRANSPORT':'browser','DOUYIN_MONITOR_LEGACY_CAPTURE':'1'}):
            CollectionControl(SimpleNamespace(db=self.db),Mock())
        self.assertEqual(self.db.setting('collection'),{'max_rooms':4})

    def test_neighbor_differences_exact_signed_and_only_first_ten(self):
        monitor=Monitor.__new__(Monitor);monitor.lock=threading.RLock()
        monitor.boards={'popularity':[],'top100':[],'hour_start':None}
        rows=[]
        for rank in range(1,12):
            rows.append({'rank':rank,'gap_description':'当前100万+人气值','contributor_text': '3.3万人助力' if rank==3 else f'{100+rank}人助力',
                         'user':{'id_str':str(rank),'nickname':str(rank),'own_room':{'room_ids_str':[str(rank)]}}})
        monitor.update_boards({'ranks':rows},{'ranks':[]},{'values':{'1':300,'2':200},'hour_start':1,'hour_end':2})
        result=monitor.boards['popularity']
        self.assertNotIn('previous_gap',result[0])
        self.assertEqual(result[0]['next_gap']['value'],100)
        self.assertEqual(result[0]['next_gap']['supporters'],-1)
        self.assertEqual(result[1]['previous_gap']['value'],-100)
        self.assertIsNone(result[1]['next_gap']['value'])
        self.assertIsNone(result[1]['next_gap']['supporters'])
        self.assertIn('next_gap',result[9]);self.assertNotIn('previous_gap',result[10])


class CapacityContracts(unittest.TestCase):
    def test_nonblocking_capacity_excludes_replacement_until_old_owner_exits(self):
        gate=CollectionCapacity(2);old=object();other=object();new=object()
        self.assertTrue(gate.try_acquire('a',old));self.assertTrue(gate.try_acquire('b',other))
        self.assertFalse(gate.try_acquire('a',new));gate.release('b',other)
        self.assertFalse(gate.try_acquire('a',new));gate.release('a',old)
        self.assertTrue(gate.try_acquire('a',new));gate.release('a',old)
        self.assertEqual(gate.count(),1);gate.release('a',new);self.assertEqual(gate.count(),0)

    def test_larger_limit_preserves_current_owner_and_does_not_accept_null_owner(self):
        gate=CollectionCapacity(1);owner=object();self.assertTrue(gate.try_acquire('a',owner))
        self.assertFalse(gate.try_acquire('b',object()));gate.configure(2)
        self.assertTrue(gate.try_acquire('a',owner));self.assertFalse(gate.try_acquire('a',object()))
        self.assertFalse(gate.try_acquire('b',None));gate.release('a',object());self.assertEqual(gate.count(),1)
        gate.release('a',owner);self.assertEqual(gate.count(),0)


if __name__=='__main__':unittest.main()
