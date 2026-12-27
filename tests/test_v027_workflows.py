import json,os,shutil,sqlite3,tempfile,threading,time,unittest,zipfile,subprocess
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from live_monitor.database import Database
from live_monitor.backups import Backups,BackupError,apply_pending_restore,PENDING,ensure_restore_available
from live_monitor.signing import SigningWorker
from live_monitor.paths import ASSETS,node_executable


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.db=Database(self.root)
        self.id=self.db.add_streamer({'web_rid':'100001','anchor_id':'900','nickname':'fixture','url':'https://live.douyin.com/100001'})
    def tearDown(self):
        if self.db:self.db.close()
        self.tmp.cleanup()
    def seed(self):
        now=time.time()
        with self.db.lock,self.db.connection:
            self.db.connection.execute('''INSERT INTO gifts(event_key,streamer_id,room_id,gift_id,gift_name,sender_key,quantity,observed_at,updated_at,sender_name,sender_level,unit_diamonds,recipient_id)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)''',('fixture',self.id,'800','7','跑车','sender',2,now,now,'user',5,100,'900'))
            self.db.invalidate_summaries(self.id,'800')
    def test_restore_observes_real_nested_updater_phase(self):
        from types import SimpleNamespace
        for phase in ['scheduled','installing','recovery_required']:
            with self.assertRaises(BackupError):ensure_restore_available(SimpleNamespace(status=lambda:{'last_update':{'phase':phase}}))
        ensure_restore_available(SimpleNamespace(status=lambda:{'last_update':None}))
        ensure_restore_available(SimpleNamespace(status=lambda:{'last_update':{'phase':'completed'}}))
    def test_read_snapshot_does_not_block_writer_and_is_consistent(self):
        self.seed();entered=threading.Event();release=threading.Event();result=[]
        def trace(sql):
            if 'SELECT event_key,gift_name' in sql:entered.set();release.wait(3)
        self.db.readers.trace_callback=trace
        thread=threading.Thread(target=lambda:result.append(self.db.detail(self.id,1,'800',False,False)));thread.start()
        try:
            self.assertTrue(entered.wait(2))
            started=time.monotonic()
            with self.db.lock,self.db.connection:self.db.connection.execute('UPDATE gifts SET quantity=99')
            self.assertLess(time.monotonic()-started,.5)
        finally:release.set();thread.join(4);self.db.readers.trace_callback=None
        self.assertEqual(result[0]['gift_totals']['quantity'],2)
        self.assertEqual(result[0]['gifts'][0]['quantity'],2)
        self.assertEqual(result[0]['recent_gifts'][0]['quantity'],2)
    def test_light_detail_does_not_calculate_donors_or_curve(self):
        self.seed();traces=[];self.db.readers.trace_callback=traces.append
        result=self.db.detail(self.id,1,'800',False,False)
        self.assertEqual(result['gift_totals']['quantity'],2);self.assertEqual(result['points'],[])
        self.assertFalse(any('ROW_NUMBER' in sql or 'GROUP BY sender_key' in sql for sql in traces))
        donors=self.db.gift_records(self.id,room_id='800',donors_only=True)['top_senders']
        self.assertEqual((donors[0]['sender_name'],donors[0]['known_diamonds']),('user',200))
    def test_donor_latest_metadata_uses_same_scope_and_time(self):
        self.seed();old=self.db.gift_records(self.id)['as_of']
        with self.db.lock,self.db.connection:
            self.db.connection.execute("INSERT INTO gifts(event_key,streamer_id,room_id,gift_id,gift_name,icon,sender_key,quantity,observed_at,updated_at,sender_name,sender_level,unit_diamonds,sent_at,recipient_id,recipient_name,capture_scope) SELECT 'later',streamer_id,room_id,gift_id,gift_name,icon,sender_key,1,observed_at+100,updated_at+100,'newname',50,unit_diamonds,sent_at,'901',recipient_name,capture_scope FROM gifts WHERE event_key='fixture'")
            self.db.invalidate_summaries()
        row=self.db.gift_records(self.id,donors_only=True,as_of=old)['top_senders'][0]
        self.assertEqual((row['sender_name'],row['sender_level'],row['quantity']),('user',5,2))
    def test_groups_preserve_sort_order_and_validate_members(self):
        original=self.db.streamers()[0]['sort_order'];self.db.set_groups([self.id],'语音厅')
        self.assertEqual(self.db.streamers()[0]['group_name'],'语音厅');self.assertEqual(self.db.streamers()[0]['sort_order'],original)
        with self.assertRaises(ValueError):self.db.set_groups([self.id,self.id],'x')
        with self.assertRaises(ValueError):self.db.set_groups(['missing'],'x')
    def test_online_weighted_sampling_skips_unknowns_gaps_and_other_rooms(self):
        from live_monitor.reporting import day_start
        start=day_start('2026-11-24')-5
        for at,value,room in [(start,100,'8'),(start+10,200,'8'),(start+15,400,'8'),(start+20,None,'8'),(start+30,300,'8'),(start+100,500,'8'),(start+110,0,'9')]:
            with patch('time.time',return_value=at):self.db.snapshot({'id':self.id,'room_id':room,'online':value})
        previous=self.db.reports('day','2026-11-23')['rows'][0];today=self.db.reports('day','2026-11-24')['rows'][0]
        self.assertEqual((previous['online_seconds'],previous['average_online']),(5,100))
        self.assertEqual((today['online_seconds'],today['average_online'],today['peak_online']),(10,150,500))
        self.db.prune(start+20*86400)
        self.assertEqual(self.db.reports('month','2026-11')['rows'][0]['peak_online'],500)
    def test_calendar_comparison_crosses_year_and_week_boundaries(self):
        month=self.db.reports('month','2026-01',True)
        self.assertEqual((month['previous']['from'],month['previous']['to']),('2025-12-01','2026-01-01'))
        week=self.db.reports('week','2026-01-01',True)
        self.assertEqual(week['previous']['from'],'2025-12-22')
    def test_online_peak_does_not_infer_previous_day_value_and_zero_is_valid(self):
        from live_monitor.reporting import day_start
        edge=day_start('2026-11-24')
        for at,value in [(edge-5,400),(edge+5,0),(edge+15,0)]:
            with patch('time.time',return_value=at):self.db.snapshot({'id':self.id,'room_id':'8','online':value})
        row=self.db.reports('day','2026-11-24')['rows'][0]
        self.assertEqual(row['peak_online'],0);self.assertEqual(row['online_seconds'],15)
        self.assertEqual(row['average_online'],2000/15)
    def test_failed_sample_rolls_back_detail_summary_and_memory_cursor(self):
        now=time.time();self.db.snapshot({'id':self.id,'room_id':'8','online':100})
        before=dict(self.db._online_last);original=self.db._online_sample
        def fail(*args,**kwargs):original(*args,**kwargs);raise RuntimeError('synthetic write failure')
        with patch('time.time',return_value=now+10),patch.object(self.db,'_online_sample',side_effect=fail):
            with self.assertRaises(RuntimeError):self.db.snapshot({'id':self.id,'room_id':'8','online':500})
        self.assertEqual(self.db._online_last,before)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0],1)
        self.assertEqual(self.db.connection.execute('SELECT MAX(peak) FROM daily_online').fetchone()[0],100)
    def test_backup_restore_keeps_login_and_creates_safety_backup(self):
        self.seed();self.db.set_groups([self.id],'old');salt=self.db.salt
        auth=self.root/'auth';auth.mkdir();(auth/'session.bin').write_bytes(b'not-a-real-session')
        manager=Backups(self.root);backup=manager.create()
        with zipfile.ZipFile(manager.path(backup['id'])) as archive:self.assertEqual(sorted(archive.namelist()),['backup.json','monitor.db'])
        self.db.set_groups([self.id],'new');job=manager.stage(backup['id']);self.db.close();self.db=None
        self.assertTrue(apply_pending_restore(self.root));self.assertFalse((self.root/PENDING).exists())
        self.db=Database(self.root);self.assertEqual(self.db.streamers()[0]['group_name'],'old');self.assertEqual(self.db.salt,salt)
        self.assertEqual((auth/'session.bin').read_bytes(),b'not-a-real-session')
        result=json.loads((self.root/'restore-result.json').read_text(encoding='utf-8'));self.assertTrue(result['ok']);self.assertEqual(result['job_id'],job['job_id'])
        self.assertEqual(len(manager.list()),2)
        with zipfile.ZipFile(manager.path(result['safety_backup_id'])) as archive:
            archive.extract('monitor.db',self.root/'inspect-safety')
        with closing(sqlite3.connect(self.root/'inspect-safety/monitor.db')) as con:self.assertEqual(con.execute('SELECT group_name FROM streamers').fetchone()[0],'new')
    def test_invalid_backup_never_stages_or_changes_original(self):
        self.seed();manager=Backups(self.root);identifier='a'*32
        with zipfile.ZipFile(manager.home/(identifier+'.zip'),'w') as archive:archive.writestr('../monitor.db','invalid')
        with self.assertRaises(BackupError):manager.stage(identifier)
        self.assertFalse((self.root/PENDING).exists());self.assertEqual(self.db.gift_records(self.id)['total'],1)
        with self.assertRaises(BackupError):manager.path('../outside')
    def test_failed_replace_keeps_original_and_recovery_backup(self):
        manager=Backups(self.root);backup=manager.create();self.db.set_groups([self.id],'preserved');manager.stage(backup['id'])
        self.db.close();self.db=None
        original=os.replace
        def fail_target(src,dst):
            if Path(dst).resolve()==self.root.resolve()/'monitor.db':raise PermissionError('synthetic file lock')
            return original(src,dst)
        with patch('live_monitor.backups.os.replace',side_effect=fail_target):apply_pending_restore(self.root)
        self.db=Database(self.root);self.assertEqual(self.db.streamers()[0]['group_name'],'preserved')
        self.assertFalse(json.loads((self.root/'restore-result.json').read_text(encoding='utf-8'))['ok']);self.assertEqual(len(manager.list()),2)
    def test_failure_after_replace_rolls_back_original_database(self):
        manager=Backups(self.root);backup=manager.create();self.db.set_groups([self.id],'original');manager.stage(backup['id'])
        self.db.close();self.db=None
        from live_monitor.backups import write_json
        failed=[False]
        def fail_once(path,body):
            if Path(path).name=='restore-result.json' and body.get('ok') and not failed[0]:failed[0]=True;raise OSError('synthetic result failure')
            return write_json(path,body)
        with patch('live_monitor.backups.write_json',side_effect=fail_once):apply_pending_restore(self.root)
        self.db=Database(self.root);self.assertEqual(self.db.streamers()[0]['group_name'],'original')
    def test_failed_rollback_preserves_files_and_blocks_next_start(self):
        from live_monitor.backups import write_json,RECOVERY
        manager=Backups(self.root);backup=manager.create();self.db.set_groups([self.id],'original');manager.stage(backup['id'])
        self.db.close();self.db=None;original_replace=os.replace
        def fail_record(path,body):
            if Path(path).name=='restore-result.json' and body.get('ok'):raise OSError('synthetic result failure')
            return write_json(path,body)
        def fail_rollback(src,dst):
            if Path(src).name=='monitor.db.before-restore':raise PermissionError('synthetic rollback lock')
            return original_replace(src,dst)
        with patch('live_monitor.backups.write_json',side_effect=fail_record),patch('live_monitor.backups.os.replace',side_effect=fail_rollback):
            with self.assertRaises(BackupError):apply_pending_restore(self.root)
        self.assertTrue((self.root/RECOVERY).exists());self.assertTrue((self.root/'monitor.db.before-restore').exists())
        self.assertEqual(len(manager.list()),2)
        with self.assertRaises(BackupError):apply_pending_restore(self.root)


class SigningTests(unittest.TestCase):
    def test_native_signatures_match_oneshot_under_fixed_time_and_random(self):
        prefix='Math.random=()=>0.123456789;const OriginalDate=Date;Date=class extends OriginalDate{constructor(...a){super(...(a.length?a:[1795496000000]));}static now(){return 1795496000000;}};\n'
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'vendor').mkdir();shutil.copy2(ASSETS/'sign.js',root/'sign.js')
            for name in ['a_bogus.js','sign.js']:(root/'vendor'/name).write_text(prefix+(ASSETS/'vendor'/name).read_text(encoding='utf-8'),encoding='utf-8')
            worker=SigningWorker()
            try:
                with patch('live_monitor.signing.ASSETS',root):
                    for mode,argument in [('query','aid=6383&test=one'),('websocket','1234567890abcdef1234567890abcdef')]:
                        script='a_bogus.js' if mode=='query' else 'sign.js'
                        expected=subprocess.run([node_executable(),str(root/'sign.js'),mode,str(root/'vendor'/script),argument,'fixture-ua'],capture_output=True,text=True,check=True,timeout=12,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).stdout
                        self.assertEqual(worker.calculate(mode,argument,'fixture-ua'),expected)
                        self.assertEqual(worker.calculate(mode,argument,'fixture-ua'),expected)
            finally:worker.close()
    def test_single_process_fresh_context_concurrency_and_crash_recovery(self):
        node_executable()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'vendor').mkdir();shutil.copy2(ASSETS/'sign.js',root/'sign.js')
            for name,function in [('a_bogus.js','get_ab'),('sign.js','get_sign')]:
                (root/'vendor'/name).write_text('function '+function+'(a,u){globalThis.n=(globalThis.n||0)+1;return n+":"+a+":"+(u||"");}')
            worker=SigningWorker()
            try:
                with patch('live_monitor.signing.ASSETS',root):
                    self.assertEqual(worker.calculate('query','one','ua'),'1:one:ua');pid=worker.process.pid
                    with ThreadPoolExecutor(max_workers=4) as pool:values=list(pool.map(lambda i:worker.calculate('query',str(i),'ua'),range(8)))
                    self.assertEqual(values,[f'1:{i}:ua' for i in range(8)]);self.assertEqual(pid,worker.process.pid)
                    worker.process.kill();worker.process.wait(3)
                    self.assertEqual(worker.calculate('websocket','again','ua'),'1:again:');self.assertNotEqual(pid,worker.process.pid)
            finally:worker.close()
            self.assertIsNone(worker.process);self.assertIsNone(worker.reader)


if __name__=='__main__':unittest.main()
