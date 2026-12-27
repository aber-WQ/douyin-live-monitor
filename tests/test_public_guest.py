"""Guest isolation, asynchronous status identity, and gift-intent migration."""
import sqlite3,tempfile,time,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from live_monitor.database import Database
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.sources import GuestDouyinClient,room_from_enter

ROOM={'room_id':'8800','anchor_id':'9900','web_rid':'100001','nickname':'fixture','url':'https://live.douyin.com/100001','status':2}
class GuestIsolationTests(unittest.TestCase):
    def test_fresh_clients_do_not_accept_account_material_or_share_jars(self):
        a=GuestDouyinClient();b=GuestDouyinClient()
        try:
            a.session.cookies.set('ttwid','anonymous-test-only',domain='.douyin.com')
            self.assertFalse(b.session.cookies)
            with self.assertRaises(TypeError):GuestDouyinClient('sessionid=never-allowed')
        finally:a.close();b.close()

    def test_status_check_has_no_login_dependency(self):
        changed=Mock();watcher=LiveStatusWatcher(changed,lambda _:None,spacing=0)
        watcher.sync([{**ROOM,'id':'row','enabled':True}]);job=watcher.take()
        with patch('live_monitor.live_status.GuestDouyinClient') as client:
            client.return_value.detect_live_status.return_value=ROOM
            client.return_value.resolution={'source':'room_enter'}
            watcher.check(job)
            client.assert_called_once_with()
        self.assertEqual(watcher.snapshot('row')['stream_status'],'live')
        self.assertFalse(hasattr(watcher,'auth'));changed.assert_called_once()

    def test_changed_target_discards_the_previous_room_response(self):
        watcher=LiveStatusWatcher(Mock(),lambda _:None,spacing=0)
        watcher.sync([{**ROOM,'id':'row','enabled':True}]);job=watcher.take()
        watcher.sync([{**ROOM,'web_rid':'100002','id':'row','enabled':True}])
        with patch('live_monitor.live_status.GuestDouyinClient') as client:
            client.return_value.detect_live_status.return_value=ROOM
            client.return_value.resolution={};watcher.check(job)
        self.assertEqual(watcher.snapshot('row')['stream_status'],'unknown')
        self.assertEqual(watcher.responses_discarded,1)

class GiftIntentMigrationTests(unittest.TestCase):
    def test_old_enabled_paused_removed_intents_are_preserved_and_new_default_off(self):
        with tempfile.TemporaryDirectory() as folder:
            connection=sqlite3.connect(Path(folder)/'monitor.db')
            connection.execute('''CREATE TABLE streamers(id TEXT PRIMARY KEY,web_rid TEXT UNIQUE NOT NULL,anchor_id TEXT NOT NULL,
                nickname TEXT NOT NULL,avatar TEXT NOT NULL DEFAULT '',url TEXT NOT NULL,enabled INTEGER NOT NULL DEFAULT 1,
                removed INTEGER NOT NULL DEFAULT 0,created_at REAL NOT NULL)''')
            for i,(enabled,removed) in enumerate([(1,0),(0,0),(1,1)]):
                connection.execute('INSERT INTO streamers VALUES(?,?,?,?,?,?,?,?,?)',(str(i),str(100001+i),str(200001+i),'old','',f'https://live.douyin.com/{100001+i}',enabled,removed,time.time()+i))
            connection.commit();connection.close();db=Database(folder)
            try:
                actual=[tuple(row) for row in db.connection.execute('SELECT enabled,removed,gift_enabled FROM streamers ORDER BY id')]
                self.assertEqual(actual,[(1,0,1),(0,0,1),(1,1,1)])
                key=db.add_streamer({**ROOM,'web_rid':'100004','anchor_id':'200004'})
                row=next(r for r in db.streamers() if r['id']==key);self.assertEqual(row['gift_enabled'],0)
                db.set_gift_enabled(key,True);db.set_enabled(key,False)
                self.assertEqual(next(r for r in db.streamers() if r['id']==key)['gift_enabled'],1)
                salt=db.salt
            finally:db.close()
            db=Database(folder)
            try:
                row=next(r for r in db.streamers() if r['id']==key)
                self.assertEqual((row['enabled'],row['gift_enabled'],db.salt),(0,1,salt))
            finally:db.close()


class RankReuseTests(unittest.TestCase):
    def test_one_hundred_rows_share_fast_global_rank_without_multiplying_supplement_budget(self):
        import threading
        from types import SimpleNamespace
        from live_monitor.collector import Monitor
        m=Monitor.__new__(Monitor);m.lock=threading.RLock();m.stop_event=threading.Event();rows={}
        hour=int(time.time()//3600)*3600
        for i in range(100):
            state={'id':str(i),'room_id':str(8000+i),'anchor_id':str(9000+i),'web_rid':str(100000+i),'url':f'https://live.douyin.com/{100000+i}'}
            row=SimpleNamespace(streamer=state,lock=threading.RLock(),state=dict(state),stop_event=threading.Event())
            row.update=lambda row=row,**values:row.state.update(values);rows[str(i)]=row
        m.public=SimpleNamespace(rows=rows);m.update_boards=Mock();m.boards={};ticks=[];clock=[0.]
        def wait(delay):
            ticks.append(delay);clock[0]+=delay
            if len(ticks)==2:m.stop_event.set()
        m.stop_event.wait=wait
        source=Mock();source.full_values.return_value={'hour_start':hour,'hour_end':hour+3600,'values':{str(8000+i):100+i for i in range(100)}}
        supplement=[]
        def rank(room,kind):
            if kind=='top100':return {'ranks':[]}
            if room['room_id']=='8000':
                return {'anchor_info':{'score_desc':'100','contributor_text':'7人助力'},'ranks':[{'rank':i+1,'user':{'id_str':str(9000+i),'own_room':{'room_ids_str':[str(8000+i)]}},'gap_description':str(100+i),'contributor_text':'7人助力'} for i in range(80)]}
            supplement.append(room['room_id']);return {'anchor_info':{'score_desc':'1','contributor_text':'9人助力'}}
        source.rank.side_effect=rank
        with patch('live_monitor.collector.GuestDouyinClient',return_value=source),patch('time.monotonic',lambda:clock[0]):m.poll()
        self.assertEqual(source.rank.call_count,5);self.assertEqual(len(supplement),2)
        self.assertEqual(len(set(supplement)),2);source.close.assert_called_once()
        self.assertEqual(rows['50'].state['supporters'],7)
        self.assertIsNone(rows['99'].state.get('supporters'))
