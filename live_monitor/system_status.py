"""Low-frequency measurements of this Python process, with explicit scope."""
from contextlib import closing
import ctypes,os,sqlite3,threading,time
import json
from pathlib import Path
import shutil
from .process_resources import OwnedProcessSampler,MemoryCounters
from .audience import MINUTE_RETENTION_DAYS


class ResourceSampler:
    def __init__(self,directory):
        self.directory=Path(directory);self.lock=threading.Lock();self.cached=None;self.at=0
        self.cpu_at=time.monotonic();self.cpu=time.process_time()
        self.storage_at=0;self.storage={}
        self.processes=OwnedProcessSampler()

    def storage_view(self,now):
        if self.storage and now-self.storage_at<60:return self.storage
        result={'reusable_database_bytes':None,'manual_backup_bytes':0,'browser_profile_bytes':0,'scan_complete':True}
        try:result['disk_free_bytes']=shutil.disk_usage(self.directory).free
        except OSError:result['disk_free_bytes']=None
        path=self.directory/'monitor.db'
        try:
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as con:
                con.execute('PRAGMA query_only=ON')
                result['reusable_database_bytes']=con.execute('PRAGMA freelist_count').fetchone()[0]*con.execute('PRAGMA page_size').fetchone()[0]
                history={}
                maximum=10001
                for kind,table in [('trends','snapshots'),('minute','audience_minutes'),('five_minutes','audience_five_minutes'),
                                   ('hour','audience_hours'),('day','audience_daily_totals'),('session','audience_sessions'),
                                   ('followers','audience_followers_daily'),('session_senders','audience_sender_archive')]:
                    count=con.execute(f'SELECT COUNT(*) FROM (SELECT 1 FROM {table} LIMIT ?)',(maximum,)).fetchone()[0]
                    history[kind]={'count':count,'at_least':count==maximum}
                raw=con.execute("SELECT value FROM settings WHERE key='audience_minute_retention_days'").fetchone()
                try:days=json.loads(raw[0]) if raw else MINUTE_RETENTION_DAYS
                except ValueError:days=MINUTE_RETENTION_DAYS
                if type(days) is not int or not 1<=days<=3650:days=MINUTE_RETENTION_DAYS
                timing=con.execute('SELECT last_checked_at,last_rollup_at,last_prune_at,archived_minutes FROM audience_maintenance WHERE id=1').fetchone()
                result.update(history=history,minute_retention_days=days,
                              last_checked_at=timing[0],last_rollup_at=timing[1],last_prune_at=timing[2],archived_minutes=timing[3])
        except (OSError,sqlite3.Error):pass
        result['low_disk']=result['disk_free_bytes'] is not None and result['disk_free_bytes']<1024**3
        deadline=time.monotonic()+.1;scanned=0
        # This is a bounded size inventory, never a deletion or an unbounded
        # recursive walk of Chrome's cache on every state update.
        for key,root in [('manual_backup_bytes',self.directory/'manual-backups'),('browser_profile_bytes',self.directory/'auth/browser')]:
            pending=[root]
            while pending and scanned<5000 and time.monotonic()<deadline:
                folder=pending.pop()
                try:
                    if folder.is_symlink():continue
                    with os.scandir(folder) as entries:
                        for entry in entries:
                            scanned+=1
                            if entry.is_symlink():continue
                            if entry.is_dir(follow_symlinks=False):pending.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):result[key]+=entry.stat(follow_symlinks=False).st_size
                            if scanned>=5000 or time.monotonic()>=deadline:
                                result['scan_complete']=False;break
                except FileNotFoundError:pass
                except OSError:result['scan_complete']=False
            if pending:result['scan_complete']=False
        result['scanned_entries']=scanned
        self.storage=result;self.storage_at=now
        return result

    def view(self):
        with self.lock:
            now=time.monotonic()
            if self.cached and now-self.at<5:return self.cached
            cpu=time.process_time();elapsed=now-self.cpu_at
            percent=100*(cpu-self.cpu)/elapsed/max(1,os.cpu_count() or 1) if elapsed>0 else None
            self.cpu_at,self.cpu=now,cpu
            memory=None
            if os.name=='nt':
                counters=MemoryCounters();counters.cb=ctypes.sizeof(counters)
                kernel=ctypes.WinDLL('kernel32',use_last_error=True);kernel.GetCurrentProcess.restype=ctypes.c_void_p
                api=ctypes.WinDLL('psapi',use_last_error=True);api.GetProcessMemoryInfo.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_ulong]
                if api.GetProcessMemoryInfo(kernel.GetCurrentProcess(),ctypes.byref(counters),counters.cb):memory={'working_bytes':counters.working,'private_bytes':counters.private}
            sizes={name:(self.directory/name).stat().st_size if (self.directory/name).is_file() else 0 for name in ['monitor.db','monitor.db-wal','monitor.db-shm']}
            self.cached={'at':time.time(),'cpu_percent':round(percent,2) if percent is not None else None,'memory':memory,
              'database_bytes':sum(sizes.values()),'database_files':sizes,'storage':self.storage_view(now),'scope':'python_backend_only',
              'owned_process_tree':self.processes.view(),'logical_processors':os.cpu_count()}
            self.at=now;return self.cached
