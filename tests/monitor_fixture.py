"""Isolated real scheduling components; no account, network or formal data."""
from contextlib import contextmanager
import tempfile,threading,time
from types import SimpleNamespace
from live_monitor.capacity import CollectionCapacity
from live_monitor.collection_control import CollectionControl
from live_monitor.collector import Monitor,RoomWorker
from live_monitor.database import Database
from live_monitor.live_status import LiveStatusWatcher
from live_monitor.public_monitor import PublicMonitor

ROOM={'room_id':'801','anchor_id':'900','web_rid':'100001','nickname':'合成主播','avatar':'','title':'fixture',
      'url':'https://live.douyin.com/100001','status':2}

@contextmanager
def fixture_monitor(maximum=1,gift=True):
    with tempfile.TemporaryDirectory() as directory:
        db=Database(directory);m=Monitor.__new__(Monitor)
        m.db=db;m.lock=threading.RLock();m.settings_lock=threading.RLock();m.stop_event=threading.Event()
        m.workers={};m.retiring=[];m.capacity=CollectionCapacity(maximum);m.cache=None;m.cache_at=0
        m.workbench_data = ({}, {})
        m.auth=SimpleNamespace(status=lambda:{'state':'valid','generation':1},credentials=lambda:('synthetic-private','fixture'))
        m._collection_control=CollectionControl(m,RoomWorker)
        m.live_status=LiveStatusWatcher(m.live_status_changed,m.live_evidence,spacing=0)
        m.public=PublicMonitor(m);m.boards={'popularity':[],'top100':[]};m.last_cleanup=None
        key=db.add_streamer(ROOM);db.set_gift_enabled(key,gift);m.sync_live_status()
        db.start_capture_runtime([key] if gift else [])
        try:yield m,key
        finally:
            m.stop_event.set();m.public.stopped=True
            for worker in [*m.workers.values(),*m.retiring]:worker.close()
            m.public.stop();m.live_status.stop()
            for worker in [*m.workers.values(),*m.retiring]:
                if worker.thread:worker.thread.join(5)
            db.close()

def confirm(m,key,room=None):
    room=room or ROOM
    m.live_status.confirm_live(key,room);m.public.changed(key,{'stream_status':'live'},room)

def until(predicate,timeout=3):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate():return True
        time.sleep(.01)
    return bool(predicate())
