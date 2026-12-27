"""Update transactions use synthetic releases and separate temporary databases."""
from contextlib import closing
from pathlib import Path
import sqlite3
import stat
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from live_monitor.database import Database, retention_cutoff
from live_monitor import updater as u


def release(directory, version='0.2.1', marker=b'NEW'):
    directory.mkdir(parents=True, exist_ok=True)
    for name in [u.APP_EXE,u.HELPER_EXE,'_internal/live_monitor/web/index.html','_internal/python312.dll','README.md']:
        target = directory/name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(marker+name.encode())
    return u.write_release_manifest(directory,version)


def package(directory, destination, extra=None):
    with zipfile.ZipFile(destination,'w',zipfile.ZIP_DEFLATED) as archive:
        for path in directory.rglob('*'):
            if path.is_file():
                archive.write(path,'抖音直播监控/'+path.relative_to(directory).as_posix())
        for name, body in extra or []:
            archive.writestr(name,body)


class UpdatePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root/'release'
        release(self.source)

    def tearDown(self):
        self.temp.cleanup()

    def test_complete_package_checks_each_file_and_allows_same_version_repair(self):
        archive = self.root/'update.zip'
        package(self.source,archive)
        result = u.extract_package(archive,self.root/'unpacked','0.2.1')
        self.assertEqual(result['version'],'0.2.1')
        self.assertEqual(u.verify_directory(self.root/'unpacked'),result)

    def test_corrupt_payload_rejected(self):
        (self.source/u.APP_EXE).write_bytes(b'tampered')
        package(self.source,self.root/'bad.zip')
        with self.assertRaises(u.UpdateError):
            u.extract_package(self.root/'bad.zip',self.root/'unpacked')

    def test_unlisted_data_traversal_and_duplicate_files_rejected(self):
        for i, name in enumerate(['抖音直播监控/data/monitor.db','抖音直播监控/../outside','抖音直播监控/'+u.APP_EXE]):
            with self.subTest(name=name):
                archive = self.root/f'bad{i}.zip'
                import warnings
                with warnings.catch_warnings():
                    warnings.simplefilter('ignore',UserWarning)
                    package(self.source,archive,[(name,b'bad')])
                with self.assertRaises(u.UpdateError):
                    u.extract_package(archive,self.root/f'unpacked{i}')
        self.assertFalse((self.root/'outside').exists())

    def test_foreign_product_downgrade_and_reserved_windows_paths_rejected(self):
        body = u.read_json(self.source/u.MANIFEST)
        body['product'] = 'another-app'
        with self.assertRaises(u.UpdateError):
            u.check_manifest(body)
        body['product'] = u.PRODUCT
        with self.assertRaises(u.UpdateError):
            u.check_manifest(body,'0.3.0')
        for name in ['_internal/NUL.txt','_internal/C:bad','_internal/space.','_internal/../x','data/monitor.db','_internal/a\\b']:
            with self.subTest(name=name), self.assertRaises(u.UpdateError):
                u.safe_relative(name)

    def test_symlink_payload_rejected(self):
        archive = self.root/'link.zip'
        package(self.source,archive)
        with zipfile.ZipFile(archive,'a') as output:
            item = zipfile.ZipInfo('抖音直播监控/_internal/link')
            item.create_system = 3
            item.external_attr = (stat.S_IFLNK | 0o777) << 16
            output.writestr(item,'../data')
        with self.assertRaises(u.UpdateError):
            u.extract_package(archive,self.root/'unpacked')

    def test_packager_never_silently_includes_user_data(self):
        (self.source/'data').mkdir()
        (self.source/'data/monitor.db').write_bytes(b'private')
        with self.assertRaises(u.UpdateError):
            u.write_release_manifest(self.source,'0.2.1')


class UpdateDataTests(unittest.TestCase):
    def test_sqlite_backup_includes_committed_wal_and_session_without_writing_original(self):
        with tempfile.TemporaryDirectory() as root:
            data, backup = Path(root)/'data', Path(root)/'backup'
            db = Database(data)
            try:
                identifier = db.add_streamer(dict(web_rid='123',anchor_id='9',nickname='测试主播',url='https://live.douyin.com/123'))
                session = data/'auth/session.bin'
                session.parent.mkdir()
                session.write_bytes(b'encrypted-fixture')
                u.backup_database(data,backup)
                with closing(sqlite3.connect(backup/'monitor.db')) as copy:
                    self.assertEqual(copy.execute('SELECT id FROM streamers').fetchone()[0],identifier)
                    self.assertEqual(copy.execute('PRAGMA integrity_check').fetchone()[0],'ok')
                self.assertEqual((backup/'auth/session.bin').read_bytes(),session.read_bytes())
                self.assertEqual(len(db.streamers()),1)
            finally:
                db.close()

    def test_real_windows_file_handle_release_allows_directory_move_retry(self):
        import ctypes
        from ctypes import wintypes
        import threading
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            source, destination = home/'source',home/'destination'
            source.mkdir()
            (source/'keep.txt').write_text('complete file')
            kernel = ctypes.WinDLL('kernel32',use_last_error=True)
            kernel.CreateFileW.argtypes = [wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
            kernel.CreateFileW.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.CreateFileW(str(source/'keep.txt'),0x80000000,3,None,3,0,None)
            self.assertNotEqual(handle,ctypes.c_void_p(-1).value)
            timer = None
            try:
                with self.assertRaises(PermissionError):
                    source.replace(destination)
                timer = threading.Timer(.3,lambda:kernel.CloseHandle(handle))
                timer.start()
                u.safe_move(source,destination,home,retry_seconds=3)
                self.assertEqual((destination/'keep.txt').read_text(),'complete file')
            finally:
                if timer:
                    timer.join()
                else:
                    kernel.CloseHandle(handle)

    def test_compatibility_check_preserves_configuration_values_salt_and_retained_records(self):
        with tempfile.TemporaryDirectory() as root:
            db = Database(root)
            identifier = db.add_streamer(dict(web_rid='123',anchor_id='9',nickname='测试主播',url='https://live.douyin.com/123'))
            now = time.time()
            db.connection.execute('INSERT INTO gifts(event_key,streamer_id,room_id,gift_id,gift_name,sender_key,quantity,observed_at,updated_at,sender_name,sender_level,unit_diamonds) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                                  ('g',identifier,'8','10','跑车','hashed-sender',3,now,now,'演示送礼人',32,1200))
            db.connection.commit()
            salt = db.salt
            db.close()
            result = u.check_data_directory(root)
            self.assertEqual((result['streamers'],result['gift_records'],result['gift_quantity']),(1,1,3))
            db = Database(root)
            try:
                self.assertEqual(db.salt,salt)
                self.assertEqual(db.gift_records(identifier)['summary']['known_diamonds'],3600)
            finally:
                db.close()


class UpdateTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home, self.source = self.root/'old', self.root/'new'
        release(self.home,'0.2.0',b'OLD')
        # Genuine v0.2.0 has no manifest or independent helper.
        (self.home/u.MANIFEST).unlink()
        (self.home/u.HELPER_EXE).unlink()
        release(self.source)
        self.data = self.home/'data'
        db = Database(self.data)
        self.identifier = db.add_streamer(dict(web_rid='123',anchor_id='9',nickname='原主播',url='https://live.douyin.com/123'))
        db.close()
        (self.data/'keep.txt').write_bytes(b'do not overwrite')
        self.original = (self.home/u.APP_EXE).read_bytes()
        manager = u.UpdateManager(self.home,self.data,'0.2.0',supported=True)
        identifier, self.job = manager.new_job()
        manager.prepare(identifier,directory=self.source,expected_sha256=u.sha256(self.source/u.MANIFEST))

    def tearDown(self):
        self.temp.cleanup()

    def run_job(self, start=None):
        with patch.object(u,'stop_application',return_value=18768), patch.object(u,'preflight'), patch.object(u,'start_application',side_effect=start or (lambda *a: {'port':18768,'pid':1234})):
            return u.apply_job(self.job/'plan.json')

    def assert_data(self):
        self.assertEqual((self.data/'keep.txt').read_bytes(),b'do not overwrite')
        with closing(sqlite3.connect(self.data/'monitor.db')) as connection:
            self.assertEqual(connection.execute('SELECT id,nickname FROM streamers').fetchone(),(self.identifier,'原主播'))

    def test_success_keeps_data_and_complete_previous_program_backup(self):
        result = self.run_job()
        self.assertEqual(result['phase'],'completed')
        self.assertEqual(u.read_json(self.home/u.MANIFEST)['version'],'0.2.1')
        self.assertEqual((Path(result['backup'])/'program'/u.APP_EXE).read_bytes(),self.original)
        self.assert_data()

    def test_failed_new_start_restores_legacy_program_and_database(self):
        calls = []
        def start(home,data,*args):
            calls.append(args)
            if len(calls) == 1:
                with closing(sqlite3.connect(data/'monitor.db')) as connection:
                    connection.execute("UPDATE streamers SET nickname='bad migration'")
                    connection.commit()
                raise u.UpdateError('injected new-version failure')
            self.assertEqual((home/u.APP_EXE).read_bytes(),self.original)
            return {'port':18768,'pid':1234}
        result = self.run_job(start)
        self.assertEqual(result['phase'],'rolled_back')
        self.assertEqual(len(calls),2)
        self.assertFalse((self.home/u.MANIFEST).exists())
        self.assertTrue((self.job/'failed-data/monitor.db').is_file())
        self.assert_data()

    def test_failure_midway_through_program_move_restores_every_file(self):
        original_move = u.safe_move
        def interrupted(source,destination,home):
            if Path(source).parent == self.job/'new':
                raise OSError('injected locked destination')
            return original_move(source,destination,home)
        with patch.object(u,'safe_move',side_effect=interrupted):
            result = self.run_job()
        self.assertEqual(result['phase'],'rolled_back')
        self.assertEqual((self.home/u.APP_EXE).read_bytes(),self.original)
        self.assert_data()

    def test_incomplete_shutdown_does_not_start_a_second_database_writer(self):
        with patch.object(u,'stop_application',side_effect=u.UpdateError('old process still shutting down')), patch.object(u,'start_application') as start:
            result = u.apply_job(self.job/'plan.json')
        self.assertEqual(result['phase'],'failed_before_update')
        start.assert_not_called()
        self.assertEqual((self.home/u.APP_EXE).read_bytes(),self.original)
        self.assert_data()

    def test_missing_release_pin_or_extra_staged_program_file_stops_before_execution(self):
        path=self.job/'plan.json'
        trusted=u.read_json(path)
        legacy={key:value for key,value in trusted.items() if key!='trusted_manifest_sha256'}
        u.write_json(path,legacy)
        with patch.object(u,'preflight') as preflight, patch.object(u,'stop_application') as stop:
            with self.assertRaisesRegex(u.UpdateError,'可信'):
                u.apply_job(path)
            u.write_json(path,trusted)
            (self.job/'new'/'_internal'/'extra.dll').write_bytes(b'fixture')
            with self.assertRaisesRegex(u.UpdateError,'清单以外'):
                u.apply_job(path)
            preflight.assert_not_called()
            stop.assert_not_called()
        self.assert_data()

    def test_equal_manifest_shape_with_wrong_outer_pin_cannot_prepare(self):
        manager=u.UpdateManager(self.home,self.data,'0.2.0',supported=True)
        identifier,_=manager.new_job()
        with self.assertRaisesRegex(u.UpdateError,'SHA256'):
            manager.prepare(identifier,directory=self.source,expected_sha256='a'*64)
        self.assertIsNone(manager.prepared)
        self.assertFalse(manager.lock.locked())

    def test_maintenance_only_removes_our_completed_jobs_and_expired_backups(self):
        result = self.run_job()
        backup = Path(result['backup'])
        metadata = u.read_json(backup/'backup.json')
        metadata['created_at'] = retention_cutoff()-1
        u.write_json(backup/'backup.json',metadata)
        unknown = self.home/'.update-backups'/('a'*32)
        unknown.mkdir()
        (unknown/'keep.txt').write_text('unrecognized, do not delete')
        u.UpdateManager(self.home,self.data,'0.2.1',supported=True).maintenance()
        self.assertFalse(backup.exists())
        self.assertFalse(self.job.exists())
        self.assertTrue((unknown/'keep.txt').exists())
        self.assert_data()

    def test_source_mode_rejects_updates(self):
        manager = u.UpdateManager(self.home,self.data,'0.2.1')
        with self.assertRaises(u.UpdateError):
            manager.new_job()
        self.assert_data()

    def test_failed_later_update_does_not_remove_last_successful_backup(self):
        result = self.run_job()
        backup = Path(result['backup'])
        u.write_json(self.data/u.STATUS, {'job_id':'b'*32,'phase':'rolled_back'})
        u.UpdateManager(self.home,self.data,'0.2.1',supported=True).maintenance()
        self.assertTrue((backup/'data/monitor.db').is_file())
        self.assert_data()

    def test_cancel_upload_unlocks_even_when_temporary_cleanup_is_denied(self):
        manager = u.UpdateManager(self.home,self.data,'0.2.1',supported=True)
        identifier, job = manager.new_job()
        with patch.object(u,'safe_remove',side_effect=PermissionError('locked temp file')):
            with self.assertRaises(PermissionError):
                manager.cancel_upload(identifier)
        self.assertFalse(manager.lock.locked())
        self.assert_data()

    def test_data_directory_mismatch_does_not_shutdown_another_instance(self):
        with patch.object(u,'executable_pids',return_value=[123]), patch.object(u,'listening_ports',return_value=[18768]), patch.object(u,'local_json',return_value={'application':'douyin-monitor','data_id':'another-data-directory'}) as request:
            with self.assertRaisesRegex(u.UpdateError,'另一个数据目录'):
                u.stop_application(self.home,self.data)
            self.assertEqual(request.call_count,1)
        self.assert_data()


if __name__ == '__main__':
    unittest.main()
