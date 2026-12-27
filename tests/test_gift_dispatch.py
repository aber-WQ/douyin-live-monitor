"""Independent threaded socket model for gift leases, FIFO and stopped intent."""
import tempfile,threading,time,unittest
from types import SimpleNamespace
from unittest.mock import Mock
from live_monitor.capacity import CollectionCapacity
from live_monitor.collection_control import CollectionControl
from live_monitor.database import Database


def eventually(check,seconds=3):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        if check():return
        time.sleep(.01)
    raise AssertionError('threaded fixture did not reach expected state')


class SocketModel:
    def __init__(self,manager,streamer):
        self.manager=manager;self.streamer=dict(streamer);self.thread=None;self.ws=None
        self.state={**streamer,'status':'connecting'};self.stop_event=threading.Event()
        self.finish=threading.Event();self.starts=0;self.retry_at=0
    def update(self,**values):self.state.update(values)
    def start(self,owner):
        self.starts+=1;self.stop_event=threading.Event();self.finish.clear();self.owner=owner
        def run():
            self.ws=object();self.state['status']='live'
            self.manager.control.capture(self.streamer['id'],None)
            try:self.finish.wait(10)
            finally:
                self.ws=None;self.state['status']='finished'
                self.manager.capacity.release(self.streamer['id'],owner)
        self.thread=threading.Thread(target=run,daemon=True);self.thread.start()
    def close(self):self.stop_event.set()
    def end(self):
        self.close();self.finish.set()
        if self.thread:self.thread.join(2)


class GiftDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.db=Database(self.temp.name)
        self.ids=[]
        for i in range(7):
            key=self.db.add_streamer({'web_rid':str(100000+i),'anchor_id':str(200000+i),'nickname':'fixture'+str(i),'url':f'https://live.douyin.com/{100000+i}'})
            self.db.set_gift_enabled(key,True);self.ids.append(key)
        self.state='valid';self.created=[];self.ready=set(self.ids)
        self.manager=SimpleNamespace(db=self.db,lock=threading.RLock(),settings_lock=threading.RLock(),stop_event=threading.Event(),
            workers={},retiring=[],capacity=CollectionCapacity(5),cache_at=0,sync_live_status=Mock(),
            public=SimpleNamespace(rows={key:{'online':100+i} for i,key in enumerate(self.ids)}),
            auth=SimpleNamespace(status=lambda:{'state':self.state,'generation':1}),
            live_status=SimpleNamespace(live_room=lambda key: {'room_id':'r'+key,'status':2} if key in self.ready else None,
                snapshot=lambda key:{'stream_status':'live' if key in self.ready else 'offline','status_check':{}}))
        def create(manager,streamer):
            worker=SocketModel(manager,streamer);self.created.append(worker);return worker
        self.control=CollectionControl(self.manager,create);self.manager.control=self.control
    def tearDown(self):
        self.manager.stop_event.set()
        for worker in self.created:worker.end()
        self.db.close();self.temp.cleanup()

    def test_more_than_five_intents_wait_without_waiting_room_threads_or_preemption(self):
        self.control.reconcile();eventually(lambda:self.control.snapshot()['active_rooms']==5)
        self.assertEqual(len(self.created),5);self.assertEqual(self.manager.capacity.count(),5)
        self.assertEqual(list(self.control.waiting),self.ids[5:])
        self.control.reconcile()
        self.assertEqual([w.starts for w in self.created],[1]*5)
        self.assertTrue(all(not w.stop_event.is_set() for w in self.created))
        self.assertEqual(sum(row['gift_enabled'] for row in self.db.streamers()),7)

    def test_old_socket_must_exit_before_slot_reuse_and_fifo_survives_rapid_toggle(self):
        self.control.reconcile();eventually(lambda:self.control.snapshot()['active_rooms']==5)
        old=self.manager.workers[self.ids[0]]
        self.control.set_gift_enabled(self.ids[0],False)
        self.control.set_gift_enabled(self.ids[0],True)
        self.control.reconcile()
        self.assertEqual(len(self.created),5);self.assertEqual(self.manager.capacity.count(),5)
        self.assertTrue(old.thread.is_alive())
        old.end();self.control.reconcile()
        eventually(lambda:self.control.snapshot()['active_rooms']==5)
        self.assertIn(self.ids[5],self.manager.workers)
        self.assertNotIn(self.ids[0],self.manager.workers)
        self.assertEqual(list(self.control.waiting),[self.ids[6],self.ids[0]])

    def test_guest_state_survives_login_loss_and_no_slot_is_started_for_offline_room(self):
        ordinary={key:dict(value) for key,value in self.manager.public.rows.items()}
        self.ready.remove(self.ids[0]);self.state='missing';self.control.reconcile()
        self.assertEqual(self.created,[]);self.assertEqual(self.manager.capacity.count(),0)
        self.assertEqual(self.manager.public.rows,ordinary)
        self.state='valid';self.control.reconcile();eventually(lambda:self.control.snapshot()['active_rooms']==5)
        self.assertNotIn(self.ids[0],self.manager.workers)
        self.state='expired';self.control.reconcile()
        self.assertTrue(all(w.stop_event.is_set() for w in self.created))
        for worker in self.created:worker.end()
        self.control.reconcile();self.assertEqual(self.manager.capacity.count(),0)
        self.assertEqual(self.manager.public.rows,ordinary)

    def test_gift_off_closes_existing_wait_gap_without_creating_an_exception(self):
        self.control.reconcile();eventually(lambda:self.control.snapshot()['active_rooms']==5)
        key=self.ids[-1]
        count=self.db.connection.execute('SELECT COUNT(*) FROM capture_events WHERE streamer_id=?',(key,)).fetchone()[0]
        self.control.set_gift_enabled(key,False)
        rows=self.db.connection.execute('SELECT kind,end_at FROM capture_events WHERE streamer_id=?',(key,)).fetchall()
        self.assertEqual(len(rows),count);self.assertTrue(all(row['end_at'] is not None for row in rows))
        row=next(row for row in self.db.streamers() if row['id']==key)
        self.assertTrue(row['enabled']);self.assertFalse(row['gift_enabled'])

    def test_capacity_change_keeps_healthy_connections_and_does_not_repeat_gap_writes(self):
        self.control.reconcile();eventually(lambda:self.control.snapshot()['active_rooms']==5)
        changes=self.db.connection.total_changes;self.control.reconcile()
        self.assertEqual(self.db.connection.total_changes,changes)
        healthy=self.created[:2];self.control.configure(2)
        self.assertTrue(all(not w.stop_event.is_set() for w in healthy))
        for worker in self.created[2:]:worker.end()
        self.control.reconcile();self.assertEqual(self.manager.capacity.count(),2)
        self.control.configure(5);eventually(lambda:self.control.snapshot()['active_rooms']==5)
        self.assertEqual([w.starts for w in healthy],[1,1])


class LeaseRaceTests(unittest.TestCase):
    def test_simultaneous_reservations_never_exceed_limit_and_wrong_owner_cannot_release(self):
        gate=CollectionCapacity(5);barrier=threading.Barrier(30);accepted=[];lock=threading.Lock()
        gate.release('absent',None);self.assertFalse(gate.try_acquire('absent',None))
        def attempt(index):
            owner=object();barrier.wait()
            if gate.try_acquire(str(index),owner):
                with lock:accepted.append((str(index),owner))
        threads=[threading.Thread(target=attempt,args=(i,)) for i in range(30)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(2)
        self.assertEqual(gate.count(),5);self.assertEqual(len(accepted),5)
        for key,owner in accepted:
            gate.release(key,object());self.assertFalse(gate.try_acquire(key,object()))
            gate.release(key,owner)
        self.assertEqual(gate.count(),0)
