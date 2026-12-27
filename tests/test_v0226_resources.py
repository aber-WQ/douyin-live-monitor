import os,subprocess,sys,tempfile,threading,unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from live_monitor.collection_control import CollectionControl
from live_monitor.database import Database
from live_monitor.process_resources import OwnedProcessSampler
from live_monitor.diagnostics import RoomDiagnostics

class LightDefaultTests(unittest.TestCase):
    def test_legacy_settings_migrate_once_preserving_capacity_and_salt(self):
        with tempfile.TemporaryDirectory() as path,patch.dict(os.environ,{},clear=True):
            db=Database(path)
            try:
                salt=db.salt
                for old in [{},{'transport':'browser','max_rooms':4},{'transport':'direct','max_rooms':2}]:
                    db.set_setting('collection',old);before=db.connection.total_changes
                    m=SimpleNamespace(db=db);control=CollectionControl(m,Mock())
                    expected=old.get('max_rooms',5)
                    self.assertEqual(db.setting('collection'),{'max_rooms':expected})
                    after=db.connection.total_changes;self.assertGreater(after,before)
                    control.migrate_settings();self.assertEqual(db.connection.total_changes,after)
                    self.assertEqual(db.salt,salt)
                with patch.dict(os.environ,{'DOUYIN_MONITOR_TRANSPORT':'browser'}):
                    control.migrate_settings();self.assertNotIn('transport',db.setting('collection'))
            finally:db.close()

    def test_unchanged_reconcile_does_not_expire_main_snapshot_or_replace_worker(self):
        from monitor_fixture import fixture_monitor,confirm
        with fixture_monitor() as (m,key):
            confirm(m,key);worker=Mock(streamer=m.db.streamers()[0],state={'status':'live'},retry_at=0)
            worker.thread.is_alive.return_value=True;m.workers[key]=worker;m.cache_at=123
            for _ in range(30):m.control.reconcile()
            self.assertEqual(m.cache_at,123);worker.close.assert_not_called()
            self.assertIs(m.workers[key],worker)
            with self.assertRaises(ValueError):m.control.configure('browser')

    def test_empty_maintenance_keeps_unchanged_gift_cache(self):
        with tempfile.TemporaryDirectory() as path:
            db=Database(path)
            try:
                epoch=db.summary_epoch;db.prune();self.assertEqual(db.summary_epoch,epoch)
            finally:db.close()

    def test_compact_main_counters_leave_full_diagnostics_available(self):
        d=RoomDiagnostics();d.event('WebcastChatMessage');d.event('WebcastGiftMessage')
        self.assertEqual(d.snapshot()['methods'],{'WebcastChatMessage':1,'WebcastGiftMessage':1})
        self.assertEqual(d.snapshot(compact=True)['methods'],{'WebcastGiftMessage':1})

class OwnedResourcesTests(unittest.TestCase):
    @unittest.skipUnless(os.name=='nt','Windows native process accounting')
    def test_native_inventory_only_tracks_owned_children_and_closes_handles(self):
        import ctypes
        from ctypes import wintypes
        api=ctypes.WinDLL('kernel32')
        api.GetCurrentProcess.restype=wintypes.HANDLE
        api.GetProcessHandleCount.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
        def handles():
            n=wintypes.DWORD();self.assertTrue(api.GetProcessHandleCount(api.GetCurrentProcess(),ctypes.byref(n)));return n.value
        child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(20)'],creationflags=subprocess.CREATE_NO_WINDOW)
        sampler=OwnedProcessSampler()
        try:
            view=sampler.view();self.assertTrue(view['available'])
            self.assertIn(child.pid,[r['pid'] for r in view['processes']])
            self.assertEqual(view['counts']['chrome'],0)
            self.assertGreater(view['thread_count'],0)
            self.assertIs(view,sampler.view())
            before_scans=handles()
            for _ in range(30):sampler.at=0;sampler.view()
            self.assertLessEqual(handles(),before_scans+1)
        finally:child.terminate();child.wait(timeout=5)
        sampler.at=0;view=sampler.view();self.assertNotIn(child.pid,[r['pid'] for r in view['processes']])
