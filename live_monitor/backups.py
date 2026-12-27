"""Database-only manual backups and staged restore after a clean service stop."""
from contextlib import closing
import json,logging,math,os,re,shutil,sqlite3,threading,time,uuid,zipfile
from pathlib import Path
from . import __version__
from .updater import sha256,write_json,read_json

MAX_UPLOAD=512*1024*1024
MAX_DATABASE=2*1024*1024*1024
PRODUCT='douyin-monitor-database-backup'
PENDING='pending-restore.json'
RECOVERY='restore-recovery-required.json'


class BackupError(ValueError):pass


def backup_manifest(body):
    if not isinstance(body,dict) or body.get('product')!=PRODUCT or body.get('format')!=1:
        raise BackupError('不是本软件的备份')
    at=body.get('created_at');size=body.get('database_bytes');digest=body.get('database_sha256');version=body.get('version')
    if (type(at) not in {int,float} or not math.isfinite(at) or at<=0 or type(size) is not int or not 0<size<=MAX_DATABASE or
        not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest) or not isinstance(version,str) or
        not re.fullmatch(r'\d+\.\d+\.\d+(?:\.\d+)?',version) or body.get('contains_login') is not False):
        raise BackupError('备份说明格式或字段无效')
    return {k:body.get(k) for k in ['product','format','version','created_at','reason','database_sha256','database_bytes','contains_login']}


def verify_restore_copy(path,task):
    """Revalidate the final bytes, not just the ZIP checked before shutdown."""
    digest=task.get('database_sha256');size=task.get('database_bytes')
    if (task.get('format')!=2 or not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest) or
            type(size) is not int or not 0<size<=MAX_DATABASE):
        raise BackupError('待还原任务缺少最终校验信息，请重新选择备份')
    if path.stat().st_size!=size or sha256(path)!=digest:raise BackupError('还原文件发生变化，未通过最终校验')
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as con:
        con.execute('PRAGMA trusted_schema=OFF');con.execute('PRAGMA query_only=ON')
        deadline=time.monotonic()+60
        con.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        required={'settings','streamers','sessions','snapshots','gifts','daily_gifts'}
        tables={r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not required<=tables or con.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise BackupError('还原数据库最终完整性检查失败')
        con.execute("SELECT value FROM settings WHERE key='sender_salt'").fetchone()
    if sha256(path)!=digest:raise BackupError('还原文件在验证期间发生变化')


def ensure_restore_available(updater):
    state=updater.status().get('last_update')
    if state is not None and not isinstance(state,dict):raise BackupError('更新状态异常，请先保留目录并进行核对')
    if (state or {}).get('phase') in {'uploading','checking','scheduled','stopping','backing_up','validating','installing','starting','recovering','recovery_required'}:
        raise BackupError('软件正在更新或恢复，请稍后还原')


class Backups:
    def __init__(self,directory):
        self.directory=Path(directory).resolve();self.home=self.directory/'manual-backups'
        self.home.mkdir(parents=True,exist_ok=True);self.lock=threading.Lock()

    def path(self,identifier):
        if not re.fullmatch('[a-f0-9]{32}',identifier):raise BackupError('备份编号无效')
        path=self.home/(identifier+'.zip')
        if not path.is_file() or path.is_symlink():raise BackupError('备份不存在或路径无效')
        return path

    def create(self,reason='manual'):
        with self.lock:
            identifier=uuid.uuid4().hex;temporary=self.home/(identifier+'.db')
            partial=self.home/(identifier+'.zip.tmp')
            try:
                with closing(sqlite3.connect((self.directory/'monitor.db').as_uri()+'?mode=ro',uri=True,timeout=15)) as source,closing(sqlite3.connect(temporary)) as target:
                    deadline=time.monotonic()+60
                    def progress(status,remaining,total):
                        if time.monotonic()>deadline:raise BackupError('备份耗时过长，可暂停采集后重试')
                    source.backup(target,pages=1024,sleep=.01,progress=progress)
                    if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise BackupError('备份完整性检查未通过')
                body={'product':PRODUCT,'format':1,'version':__version__,'created_at':time.time(),'reason':reason,
                  'database_sha256':sha256(temporary),'database_bytes':temporary.stat().st_size,'contains_login':False}
                if body['database_bytes']>MAX_DATABASE:
                    raise BackupError('数据库超过本机备份还原上限，请正常退出后复制完整 data 目录')
                backup_manifest(body)
                path=self.home/(identifier+'.zip')
                with zipfile.ZipFile(partial,'w',zipfile.ZIP_DEFLATED,compresslevel=3) as archive:
                    archive.writestr('backup.json',json.dumps(body,ensure_ascii=False));archive.write(temporary,'monitor.db')
                with zipfile.ZipFile(partial) as archive:
                    verified=backup_manifest(json.loads(archive.read('backup.json')))
                    if archive.getinfo('monitor.db').file_size!=verified['database_bytes']:
                        raise BackupError('备份大小复核未通过')
                    import hashlib
                    with archive.open('monitor.db') as data:
                        if hashlib.file_digest(data,'sha256').hexdigest()!=verified['database_sha256']:
                            raise BackupError('备份内容复核未通过')
                partial.replace(path)
                return {**body,'id':identifier,'bytes':path.stat().st_size,'importable':path.stat().st_size<=MAX_UPLOAD}
            finally:
                for owned in [temporary,partial]:
                    try:owned.unlink(missing_ok=True)
                    except OSError:logging.getLogger(__name__).warning('Backup temporary cleanup failed: suffix=%s',owned.suffix)

    def list(self):
        result=[]
        for path in self.home.glob('*.zip'):
            try:
                if not re.fullmatch('[a-f0-9]{32}',path.stem) or path.is_symlink():continue
                with zipfile.ZipFile(path) as archive:
                    if archive.getinfo('backup.json').file_size>16384:continue
                    raw=json.loads(archive.read('backup.json'))
                    if isinstance(raw,dict) and raw.get('product')==PRODUCT and type(raw.get('database_bytes')) is int and raw['database_bytes']>MAX_DATABASE:
                        result.append({'id':path.stem,'bytes':path.stat().st_size,'created_at':path.stat().st_mtime,'oversized':True,'importable':False})
                        continue
                    body=backup_manifest(raw)
                    result.append({**body,'id':path.stem,'bytes':path.stat().st_size,'importable':path.stat().st_size<=MAX_UPLOAD})
            except (OSError,ValueError,KeyError,zipfile.BadZipFile):continue
        return sorted(result,key=lambda r:r.get('created_at',0),reverse=True)

    def stage(self,identifier):
        with self.lock:
            if (self.directory/RECOVERY).exists() or (self.directory/'monitor.db.before-restore').exists():raise BackupError('上次还原仍有恢复资料，请先保留文件并由维护者核对')
            if (self.directory/PENDING).exists():raise BackupError('已有待还原任务，请等待完成')
            source=self.path(identifier);staged=self.directory/'restore-staging'/uuid.uuid4().hex
            staged.mkdir(parents=True);database=staged/'monitor.db'
            try:
                with zipfile.ZipFile(source) as archive:
                    if sorted(archive.namelist())!=['backup.json','monitor.db']:raise BackupError('请选择本软件生成的数据库备份 ZIP')
                    if archive.getinfo('backup.json').file_size>16384:raise BackupError('备份说明过大')
                    body=backup_manifest(json.loads(archive.read('backup.json')))
                    version=body.get('version','')
                    from .updater import version_tuple
                    if version_tuple(version)>version_tuple(__version__):raise BackupError('备份版本较新，请先更新软件')
                    if archive.getinfo('monitor.db').file_size>MAX_DATABASE:raise BackupError('数据库备份超过2GB限制')
                    with archive.open('monitor.db') as src,database.open('wb') as dst:
                        size=0
                        while block:=src.read(1024*1024):
                            size+=len(block)
                            if size>MAX_DATABASE:raise BackupError('数据库备份超过2GB限制')
                            dst.write(block)
                    if sha256(database)!=body.get('database_sha256'):raise BackupError('备份校验失败')
                with closing(sqlite3.connect(database)) as connection:
                    connection.execute('PRAGMA trusted_schema=OFF')
                    tables={row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if not {'settings','streamers','sessions','snapshots','gifts'}<=tables or connection.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise BackupError('数据库结构或完整性检查失败')
                from .updater import check_data_directory
                check_data_directory(staged)
                write_json(self.directory/PENDING,{'format':2,'stage':staged.name,'backup_id':identifier,'at':time.time(),
                    'database_sha256':sha256(database),'database_bytes':database.stat().st_size})
                return {'ok':True,'restart_required':True,'job_id':staged.name}
            except Exception as error:
                # Only this newly created, validated staging directory is ours.
                if not staged.is_symlink() and staged.resolve().parent==(self.directory/'restore-staging').resolve():shutil.rmtree(staged)
                if isinstance(error,BackupError):raise
                raise BackupError('备份验证失败，原数据库未改动') from None


def apply_pending_restore(directory):
    """Called while holding runtime.lock, after all readers/workers have stopped."""
    directory=Path(directory).resolve();pending=directory/PENDING
    if (directory/RECOVERY).exists():raise BackupError('上次还原未能自动恢复，请保留manual-backups及回退文件，由维护者恢复后再启动')
    if not pending.exists():return False
    task=read_json(pending,{})
    if not isinstance(task,dict):raise BackupError('待还原任务格式无效，请保留目录并核对')
    installed=False;rollback=directory/'monitor.db.before-restore';fatal=False
    temporary=directory/'monitor.db.restore';staged=None;verified=False
    if rollback.exists():
        try:os.replace(pending,directory/RECOVERY)
        except OSError:pass
        raise BackupError('检测到未核对的回退文件，请保留并联系维护者')
    try:
        name=task.get('stage','')
        if not re.fullmatch('[a-f0-9]{32}',name):raise BackupError('还原暂存编号无效')
        staged=directory/'restore-staging'/name/'monitor.db'
        if not staged.is_file() or staged.is_symlink() or staged.parent.is_symlink() or staged.parent.resolve().parent!=(directory/'restore-staging').resolve():raise BackupError('还原暂存已缺失或路径无效')
        verified=True
        verify_restore_copy(staged,task)
        safety=Backups(directory).create('before_restore')
        target=directory/'monitor.db'
        shutil.copy2(target,rollback)
        shutil.copy2(staged,temporary)
        with temporary.open('rb+') as stream:os.fsync(stream.fileno())
        verify_restore_copy(temporary,task)
        # Closing the application checkpointed and released these exact files.
        for suffix in ['-wal','-shm']:(directory/('monitor.db'+suffix)).unlink(missing_ok=True)
        os.replace(temporary,target)
        installed=True
        verify_restore_copy(target,task)
        write_json(directory/'restore-result.json',{'ok':True,'job_id':name,'at':time.time(),'safety_backup_id':safety['id']})
    except Exception as error:
        if installed:
            try:
                for suffix in ['-wal','-shm']:(directory/('monitor.db'+suffix)).unlink(missing_ok=True)
                os.replace(rollback,directory/'monitor.db')
            except OSError:
                fatal=True
                try:os.replace(pending,directory/RECOVERY)
                except OSError:pass
                raise BackupError('还原后无法自动恢复，请保留manual-backups与monitor.db.before-restore交由维护者恢复') from None
        write_json(directory/'restore-result.json',{'ok':False,'job_id':task.get('stage'),'at':time.time(),
            'message':str(error) if isinstance(error,BackupError) else '还原未完成，原数据库已保留或恢复，请检查空间及文件占用'})
    finally:
        if not fatal:pending.unlink(missing_ok=True)
    try:
        rollback.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)
        if verified:staged.unlink(missing_ok=True);staged.parent.rmdir()
    except OSError:pass
    return True
