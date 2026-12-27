"""Local, manifest-checked portable updates. Standard library only.

Program files are replaced after graceful shutdown; the data directory stays put.
The independent one-file helper owns replacement and recovery, never the web worker.
"""
from contextlib import closing, contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import threading
import time
import urllib.request
import uuid
import logging

import zipfile
from .update_files import UpdateError, UpdateFileError, write_update_file

PRODUCT = 'douyin-live-monitor'
APP_EXE = '抖音直播监控.exe'
HELPER_EXE = '升级旧版.exe'
MANIFEST = 'release.json'
STATUS = 'update-status.json'
MAX_UPLOAD = 1024**3
MAX_UNPACKED = 4 * 1024**3
TOP_LEVEL = {APP_EXE, HELPER_EXE, '_internal', 'licenses', '源码.zip', 'README.md',
             '使用说明.txt', 'LICENSE', 'THIRD_PARTY_NOTICES.md', '项目交接.md', MANIFEST}
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def trusted_sha256(value):
    value = value.strip().lower() if isinstance(value,str) else ''
    if not re.fullmatch(r'[0-9a-f]{64}',value):
        raise UpdateError('请先提供从发布者可信渠道独立取得的 SHA256')
    return value


def check_trusted_file(path, expected):
    expected = trusted_sha256(expected)
    if not hmac.compare_digest(sha256(path),expected):
        raise UpdateError('文件 SHA256 与可信发布值不一致，未执行新版')


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+(?:\.\d+)?', value):
        raise UpdateError('更新包版本号无效')
    parts=tuple(map(int,value.split('.')))
    return parts+(0,)*(4-len(parts))


def safe_relative(name):
    if not isinstance(name, str) or '\\' in name or ':' in name or '\x00' in name:
        raise UpdateError('更新包包含不安全路径')
    pieces = name.split('/')
    if not pieces or any(not p or p in {'.', '..'} or p[-1:] in {' ', '.'} for p in pieces):
        raise UpdateError('更新包包含不安全路径')
    if any(re.search(r'[<>"|?*\x00-\x1f]', p) or re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', p, re.I) for p in pieces):
        raise UpdateError('更新包包含 Windows 保留路径')
    if PurePosixPath(name).is_absolute():
        raise UpdateError('更新包包含绝对路径')
    if pieces[0] not in TOP_LEVEL:
        raise UpdateError('更新包包含程序目录以外的文件，已拒绝覆盖数据')
    return name


def check_manifest(body, current_version=None):
    if not isinstance(body, dict) or body.get('product') != PRODUCT or body.get('format') != 1 or body.get('platform') != 'windows-x64':
        raise UpdateError('这不是本项目支持的 Windows 64 位便携更新包')
    incoming = version_tuple(body.get('version'))
    if current_version and incoming < version_tuple(current_version):
        raise UpdateError('不能用更新功能降级；回退需要配套的升级前备份')
    files = body.get('files')
    if not isinstance(files, list) or not 1 <= len(files) <= 10000:
        raise UpdateError('更新包文件清单无效')
    seen, total = set(), 0
    for item in files:
        if not isinstance(item, dict):
            raise UpdateError('更新包文件清单无效')
        name = safe_relative(item.get('path'))
        if name == MANIFEST or name.casefold() in seen:
            raise UpdateError('更新包文件清单存在重名')
        seen.add(name.casefold())
        if type(item.get('bytes')) is not int or item['bytes'] < 0 or not isinstance(item.get('sha256'), str) or not re.fullmatch(r'[0-9a-f]{64}', item['sha256']):
            raise UpdateError('更新包校验值无效')
        total += item['bytes']
    required = {APP_EXE.casefold(), HELPER_EXE.casefold(), '_internal/live_monitor/web/index.html', '_internal/python312.dll'}
    if not required.issubset(seen) or total > MAX_UNPACKED:
        raise UpdateError('更新包缺少必要程序文件，或解压大小超限')
    return body


def write_release_manifest(directory, version):
    directory = Path(directory)
    files = []
    for path in sorted(directory.rglob('*')):
        relative = path.relative_to(directory).as_posix()
        if not path.is_file() or relative == MANIFEST:
            continue
        safe_relative(relative)
        files.append({'path': relative, 'bytes': path.stat().st_size, 'sha256': sha256(path)})
    body = {'product': PRODUCT, 'format': 1, 'platform': 'windows-x64', 'version': version,
            'minimum_data_version': '0.2.0', 'files': files}
    check_manifest(body)
    write_json(directory / MANIFEST, body)
    return body


def extract_package(archive_path, destination, current_version=None):
    destination = Path(destination).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    if Path(archive_path).stat().st_size > MAX_UPLOAD:
        raise UpdateError('更新包超过 1 GB 限制')
    try:
        archive = zipfile.ZipFile(archive_path)
    except (OSError, zipfile.BadZipFile) as error:
        raise UpdateError('无法读取 ZIP 更新包') from error
    with archive:
        entries = [item for item in archive.infolist() if not item.is_dir()]
        if len(entries) > 10001:
            raise UpdateError('更新包文件过多')
        manifests = [item for item in entries if PurePosixPath(item.filename).name == MANIFEST]
        if len(manifests) != 1 or manifests[0].file_size > 4*1024**2:
            raise UpdateError('找不到唯一发布清单；请选择新版便携包，不是源码包')
        manifest_entry = manifests[0]
        prefix = manifest_entry.filename[:-len(MANIFEST)]
        if prefix and (prefix.count('/') != 1 or prefix.startswith('/') or '\\' in prefix or ':' in prefix or prefix[:-1] in {'.', '..'}):
            raise UpdateError('更新包目录结构无效')
        try:
            body = check_manifest(json.loads(archive.read(manifest_entry)), current_version)
        except (ValueError, zipfile.BadZipFile) as error:
            raise UpdateError('发布清单损坏') from error
        expected = {item['path']: item for item in body['files']}
        found, total = {}, 0
        for item in entries:
            if not item.filename.startswith(prefix):
                raise UpdateError('更新包含清单之外的文件')
            relative = item.filename[len(prefix):]
            safe_relative(relative)
            mode = item.external_attr >> 16
            if stat.S_ISLNK(mode) or item.flag_bits & 1:
                raise UpdateError('更新包不能包含链接或加密文件')
            if relative.casefold() in found:
                raise UpdateError('更新包存在重名路径')
            found[relative.casefold()] = item
            if relative != MANIFEST:
                metadata = expected.get(relative)
                if not metadata or metadata['bytes'] != item.file_size:
                    raise UpdateError('更新包与发布清单不一致')
            total += item.file_size
        if set(found) != {name.casefold() for name in expected} | {MANIFEST} or total > MAX_UNPACKED:
            raise UpdateError('更新包文件不完整或大小超限')
        if shutil.disk_usage(destination).free < total + 256*1024**2:
            raise UpdateError('磁盘剩余空间不足，未开始更新')
        for relative, metadata in expected.items():
            target = destination / relative
            if not target.resolve().is_relative_to(destination):
                raise UpdateError('更新文件路径越界')
            write_update_file(target, relative, lambda: archive.open(found[relative.casefold()]), metadata, 'extract_file')
        write_json(destination / MANIFEST, body)
    return body


def verify_directory(directory, *, trusted_manifest=None, exact=False):
    directory = Path(directory).resolve()
    if trusted_manifest is not None:
        check_trusted_file(directory/MANIFEST,trusted_manifest)
    body = check_manifest(read_json(directory / MANIFEST))
    for item in body['files']:
        path = directory / item['path']
        if not path.resolve().is_relative_to(directory) or not path.is_file() or path.stat().st_size != item['bytes'] or sha256(path) != item['sha256']:
            raise UpdateError('程序文件与发布清单不一致，请重新解压完整便携包')
    if exact:
        expected = {MANIFEST,*(item['path'] for item in body['files'])}
        actual = {path.relative_to(directory).as_posix() for path in directory.rglob('*') if path.is_file()}
        if actual != expected:
            raise UpdateError('待更新目录含有清单以外的文件')
    return body


def validate_target(directory):
    directory = Path(directory).resolve()
    if directory == Path(directory.anchor) or not (directory / APP_EXE).is_file() or not (directory / '_internal/live_monitor/web/index.html').is_file():
        raise UpdateError('请选择旧版的抖音直播监控程序目录')
    return directory


def safe_move(source, destination, home, retry_seconds=15):
    home, source, destination = Path(home).resolve(), Path(source), Path(destination)
    if not source.resolve().is_relative_to(home) or not destination.resolve().is_relative_to(home) or source.resolve() == home:
        raise UpdateError('程序文件移动路径越界，已停止更新')
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Windows can briefly retain image/DLL handles just after the preflight
    # process exits (or while a scanner reads a new executable). Renaming is
    # atomic; retry only access/sharing failures, then use normal rollback.
    deadline = time.monotonic()+retry_seconds
    while True:
        try:
            source.replace(destination)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.25)


def safe_remove(directory, parent, retry_seconds=3):
    directory, parent = Path(directory), Path(parent).resolve()
    if directory.is_symlink() or directory.resolve().parent != parent or directory.resolve() == parent:
        raise UpdateError('清理目录超出更新工作区')
    deadline = time.monotonic()+retry_seconds
    retries = 0
    while True:
        try:
            shutil.rmtree(directory)
            return
        except FileNotFoundError:
            if not directory.exists():return
            raise
        except OSError as error:
            winerror = getattr(error,'winerror',None)
            remaining = deadline-time.monotonic()
            transient = winerror in {5,32,33} or isinstance(error,PermissionError)
            if not transient or remaining <= 0:raise
            if not retries:
                try:relative = str(Path(error.filename).resolve().relative_to(directory))
                except (TypeError,ValueError):relative = '-'
                logging.getLogger(__name__).warning('Update staging cleanup retry: file=%s errno=%s winerror=%s',relative,error.errno,winerror)
            time.sleep(min(.15*2**min(retries,3),1,remaining))
            retries += 1


def backup_database(data_directory, backup_directory):
    data_directory, backup_directory = Path(data_directory), Path(backup_directory)
    backup_directory.mkdir(parents=True, exist_ok=True)
    database = data_directory / 'monitor.db'
    if database.exists():
        with closing(sqlite3.connect(database)) as source, closing(sqlite3.connect(backup_directory / 'monitor.db')) as target:
            source.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise UpdateError('数据库备份完整性检查失败，未替换程序')
    session = data_directory / 'auth/session.bin'
    if session.exists():
        (backup_directory / 'auth').mkdir(exist_ok=True)
        shutil.copy2(session, backup_directory / 'auth/session.bin')


def check_data_directory(directory):
    """Run only on an isolated copy, including the normal seven-day pruning."""
    from .database import Database, retention_cutoff
    directory = Path(directory)
    cutoff = retention_cutoff()
    def counts(connection):
        return {'streamers': connection.execute('SELECT COUNT(*) FROM streamers').fetchone()[0],
                'gift_records': connection.execute('SELECT COUNT(*) FROM gifts WHERE observed_at>=?', (cutoff,)).fetchone()[0],
                'gift_quantity': connection.execute('SELECT COALESCE(SUM(quantity),0) FROM gifts WHERE observed_at>=?', (cutoff,)).fetchone()[0],
                'sender_salt': tuple(connection.execute("SELECT value FROM settings WHERE key='sender_salt'").fetchone() or ())}
    database_path = directory / 'monitor.db'
    before = None
    schema = {}
    original_setting_keys=[]
    def fingerprints(connection):
        result = {}
        for table, columns in schema.items():
            clause = {'gifts':' WHERE observed_at>=?', 'snapshots':' WHERE at>=?', 'sessions':' WHERE last_seen>=?',
                      'gift_counter_baselines':' WHERE at>=?',
                      'gift_event_links':' WHERE event_key IN (SELECT event_key FROM gifts WHERE observed_at>=?)'}.get(table, '')
            selection = ','.join('"'+column+'"' for column in columns)
            params=(cutoff,) if clause else ()
            if table=='settings':
                clause=' WHERE key IN ('+','.join('?' for _ in original_setting_keys)+')'
                params=tuple(original_setting_keys)
            cursor = connection.execute(f'SELECT {selection} FROM "{table}"{clause} ORDER BY {selection}',params)
            digest = hashlib.sha256()
            for row in cursor:
                digest.update(json.dumps(tuple(row), ensure_ascii=False, separators=(',',':')).encode('utf-8'))
                digest.update(b'\n')
            result[table] = digest.hexdigest()
        return result
    if database_path.exists():
        with closing(sqlite3.connect(database_path)) as connection:
            before = counts(connection)
            original_setting_keys=[r[0] for r in connection.execute('SELECT key FROM settings')]
            schema = {table:[row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]
                      for table in ['settings','streamers','sessions','snapshots','gifts']}
            for table in ['daily_gifts','daily_gaps','daily_online','gift_counter_baselines','gift_legacy_days',
                          'gift_event_links','gift_review_days','schema_migrations']:
                exists=connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
                if exists and connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:
                    schema[table]=[row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]
            before['fingerprints'] = fingerprints(connection)
    db = Database(directory)
    try:
        after = counts(db.connection)
        if before is not None:
            added={r[0] for r in db.connection.execute('SELECT key FROM settings')}-set(original_setting_keys)
            if not added<={'gift_accounting_v2_started_at','gift_accounting_legacy_through_day'}:raise UpdateError('迁移新增了未识别的设置')
        if before is not None:
            after['fingerprints'] = fingerprints(db.connection)
        integrity = db.connection.execute('PRAGMA integrity_check').fetchone()[0]
        if integrity != 'ok' or before is not None and before != after:
            raise UpdateError('旧数据库迁移验证未通过')
        return {'status': 'ok', 'streamers': after['streamers'], 'gift_records': after['gift_records'],
                'gift_quantity': after['gift_quantity'], 'retention_cutoff': cutoff}
    finally:
        db.close()


def _kernel():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    return kernel


def executable_pids(executable):
    if os.name != 'nt':
        return []
    kernel = _kernel()
    processes = (wintypes.DWORD * 32768)()
    size = wintypes.DWORD()
    kernel.K32EnumProcesses.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel.K32EnumProcesses.restype = wintypes.BOOL
    if not kernel.K32EnumProcesses(processes, ctypes.sizeof(processes), ctypes.byref(size)):
        raise UpdateError('无法检查旧版进程，请先退出旧程序')
    expected, result = os.path.normcase(str(Path(executable).resolve())), []
    for pid in processes[:size.value//ctypes.sizeof(wintypes.DWORD)]:
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            continue
        try:
            buffer, length = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
            if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)) and os.path.normcase(buffer.value) == expected:
                result.append(int(pid))
        finally:
            kernel.CloseHandle(handle)
    return result


def listening_ports(pids):
    class Row(ctypes.Structure):
        _fields_ = [('state', wintypes.DWORD), ('local_addr', wintypes.DWORD), ('local_port', wintypes.DWORD),
                    ('remote_addr', wintypes.DWORD), ('remote_port', wintypes.DWORD), ('pid', wintypes.DWORD)]
    function = ctypes.WinDLL('iphlpapi').GetExtendedTcpTable
    function.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    function.restype = wintypes.DWORD
    size = wintypes.DWORD()
    function(None, ctypes.byref(size), False, socket.AF_INET, 3, 0)
    for _ in range(4):
        buffer = ctypes.create_string_buffer(size.value)
        code = function(buffer, ctypes.byref(size), False, socket.AF_INET, 3, 0)
        if code == 122:
            continue
        if code:
            raise UpdateError('无法查询本机服务端口')
        count = wintypes.DWORD.from_buffer(buffer).value
        return sorted({socket.ntohs(row.local_port & 0xffff) for i in range(count)
                       if (row := Row.from_buffer(buffer, 4+i*ctypes.sizeof(Row))).pid in pids})
    raise UpdateError('服务端口变化过快，请先退出旧程序')


def local_json(port, path, token=None):
    request = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=b'{}' if token else None,
                                     headers={'Content-Type': 'application/json', **({'X-App-Token':token} if token else {})})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=3) as response:
        return json.load(response)


def stop_application(home, data_directory=None):
    executable = Path(home) / APP_EXE
    pids = executable_pids(executable)
    if len(pids) > 1:
        raise UpdateError('检测到旧版多个实例，请先退出其它实例再更新')
    port = 8765
    for candidate in listening_ports(pids) if pids else []:
        try:
            health = local_json(candidate, '/api/health')
            if health.get('application') != 'douyin-monitor':
                continue
            if data_directory and health.get('data_id') != hashlib.sha256(str(Path(data_directory).resolve()).encode()).hexdigest()[:16]:
                raise UpdateError('旧版正在使用另一个数据目录，未退出或更新。请指定原来的数据目录后重试。')
            token = local_json(candidate, '/api/bootstrap')['token']
            local_json(candidate, '/api/shutdown', token)
            port = candidate
        except (OSError, ValueError, KeyError):
            continue
    deadline = time.monotonic() + 60
    while executable_pids(executable) and time.monotonic() < deadline:
        time.sleep(.25)
    if executable_pids(executable):
        raise UpdateError('旧程序未能正常退出，未替换文件；请先在网页退出后重试')
    return port


@contextmanager
def file_lease(path):
    import msvcrt
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise UpdateError('已有实例正在使用此数据或执行更新') from error
        try:
            # Windows also blocks reading a byte locked by another handle.
            # Acquire before touching it so contention reaches the launcher's
            # existing-instance path instead of leaking PermissionError.
            if os.fstat(stream.fileno()).st_size == 0:
                stream.write(b'0')
                stream.flush()
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _environment(data_directory):
    return {**os.environ, 'DOUYIN_MONITOR_DATA': str(Path(data_directory).resolve())}


def preflight(candidate, backup_data, job):
    scratch = job / 'validation-data'
    scratch.mkdir(exist_ok=True)
    if (backup_data / 'monitor.db').exists():
        shutil.copy2(backup_data / 'monitor.db', scratch / 'monitor.db')
    executable = candidate / APP_EXE
    subprocess.run([str(executable), '--self-test'], env=_environment(scratch), timeout=60, check=True, creationflags=NO_WINDOW)
    report = read_json(scratch / 'self-test.json', {})
    if report.get('status') != 'ok' or report.get('version') != read_json(candidate / MANIFEST)['version']:
        raise UpdateError('新版独立运行自检失败，未替换旧程序')
    subprocess.run([str(executable), '--check-data'], env=_environment(scratch), timeout=60, check=True, creationflags=NO_WINDOW)
    if read_json(scratch / 'data-check.json', {}).get('status') != 'ok':
        raise UpdateError('新版旧数据兼容检查失败，未替换旧程序')


def start_application(home, data_directory, job_id, preferred_port, expected_version=None):
    arguments = [str(Path(home)/APP_EXE), '--no-browser', '--port', str(preferred_port)]
    if read_json(Path(home)/MANIFEST, {}).get('format') == 1:
        arguments += ['--after-update', job_id]
    process = subprocess.Popen(arguments,
                               env=_environment(data_directory), creationflags=NO_WINDOW,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        info = read_json(Path(data_directory)/'runtime.json', {})
        ports = [info['port']] if info.get('pid') == process.pid else [preferred_port]
        for port in ports:
            try:
                health = local_json(port, '/api/health')
                if health.get('application') == 'douyin-monitor' and port in listening_ports([process.pid]) and (not expected_version or health.get('version') == expected_version):
                    return {'port':port, 'pid':process.pid}
            except (OSError, ValueError):
                pass
        time.sleep(.4)
    if process.poll() is None:
        # Only this new process belongs to the updater. Preserve its failed DB
        # separately before restoring the pre-update copy.
        process.terminate()
        process.wait(timeout=15)
    raise UpdateError('新版启动检查失败')


def apply_job(plan_path):
    plan_path = Path(plan_path).resolve()
    plan = read_json(plan_path, {})
    if plan.get('product') != PRODUCT or not re.fullmatch(r'[0-9a-f]{32}', plan.get('id','')):
        raise UpdateError('更新任务无效')
    home = validate_target(plan['home'])
    job = home / '.update-staging' / plan['id']
    if plan_path != job / 'plan.json':
        raise UpdateError('更新任务路径不匹配')
    data = Path(plan['data']).resolve()
    if data.is_relative_to(home/'.update-staging') or data.is_relative_to(home/'.update-backups'):
        raise UpdateError('数据目录不能放在更新工作区内')
    candidate = job / 'new'
    # Only plans authenticated by the running updater or by an independently
    # supplied manifest pin can reach execution. Legacy plans have no such pin.
    manifest_pin = trusted_sha256(plan.get('trusted_manifest_sha256'))
    body = verify_directory(candidate,trusted_manifest=manifest_pin,exact=True)
    top = sorted({PurePosixPath(item['path']).parts[0] for item in body['files']} | {MANIFEST})
    if any(data.is_relative_to((home/name).resolve()) for name in top):
        raise UpdateError('数据目录位于待替换程序文件中，不能自动更新')
    backup = home / '.update-backups' / plan['id']
    status_path = data / STATUS
    moved_old, installed = [], []
    port, stopped = plan.get('port',8765), False

    def phase(state, message, **extra):
        result = {'job_id':plan['id'], 'phase':state, 'message':message, 'version':body['version'],
                  'updated_at':time.time(), 'backup':str(backup), **extra}
        write_json(status_path, result)
        write_json(job/'result.json', result)

    with file_lease(home / '.update.lock'):
        try:
            phase('checking','正在检查更新包')
            phase('stopping','正在正常退出旧版，暂停采集')
            port = stop_application(home, data)
            stopped = True
            phase('backing_up','正在备份统计数据库和登录会话')
            backup_database(data, backup/'data')
            write_json(backup/'backup.json', {'product':PRODUCT,'job_id':plan['id'],'created_at':time.time(),'data':str(data)})
            phase('validating','正在用备份副本验证新版数据兼容性')
            verify_directory(candidate,trusted_manifest=manifest_pin,exact=True)
            preflight(candidate, backup/'data', job)
            phase('installing','正在更新程序文件，数据目录保持不变')
            for name in top:
                if (home/name).exists():
                    safe_move(home/name, backup/'program'/name, home)
                    moved_old.append(name)
                safe_move(candidate/name, home/name, home)
                installed.append(name)
            phase('starting','正在启动新版并检查服务')
            running = start_application(home, data, plan['id'], port, body['version'])
            write_json(backup/'backup.json', {'product':PRODUCT,'job_id':plan['id'],'created_at':time.time(),
                                             'data':str(data),'phase':'completed'})
            phase('completed','更新完成，原统计数据已保留', **running)
            # The running helper cannot delete itself. The next maintenance pass
            # removes the completed job after it has exited.
            return read_json(status_path)
        except Exception as error:
            if not stopped:
                phase('failed_before_update', '更新未能开始，旧程序文件和原统计保持不变。旧版若已退出，请重新启动后重试。',
                      error=type(error).__name__,reason=str(error))
                return read_json(status_path)
            phase('recovering','更新未完成，正在恢复旧版')
            try:
                # Installed program files may have migrated the live DB; keep a
                # recovery copy instead of discarding any newly observed records.
                if installed or moved_old:
                    stop_application(home, data)
                    for name in installed:
                        if (home/name).exists():
                            safe_move(home/name, job/'failed-program'/name, home)
                    for name in moved_old:
                        safe_move(backup/'program'/name, home/name, home)
                    for suffix in ['', '-wal', '-shm']:
                        database_file = data / ('monitor.db'+suffix)
                        if database_file.exists():
                            failed_data = job/'failed-data'
                            failed_data.mkdir(exist_ok=True)
                            shutil.copy2(database_file, failed_data/database_file.name)
                            database_file.unlink()
                    if (backup/'data/monitor.db').exists():
                        shutil.copy2(backup/'data/monitor.db', data/'monitor.db')
                running = start_application(home, data, plan['id'], port) if stopped else {}
                phase('rolled_back','更新失败，已保留数据并恢复旧版。请保留备份后联系开发者。', error=type(error).__name__, reason=str(error), **running)
            except Exception as recovery_error:
                phase('recovery_required','自动恢复未完成，请停止操作并保留升级备份，由开发者恢复。',
                      error=type(error).__name__, reason=str(error), recovery_error=type(recovery_error).__name__)
            return read_json(status_path)


class UpdateManager:
    def __init__(self, home, data, current_version, supported=False, port=8765):
        self.home, self.data = Path(home).resolve(), Path(data).resolve()
        self.current_version, self.supported, self.port = current_version, supported, port
        self.lock = threading.Lock()
        self.prepared = None

    def status(self):
        return {'supported':self.supported, 'current_version':self.current_version, 'data_directory':str(self.data),
                'last_update':read_json(self.data/STATUS)}

    def diagnostics(self):
        """Support export omits full paths, messages and raw exception strings."""
        last = read_json(self.data/STATUS, {})
        safe = {}
        if isinstance(last, dict):
            for key in ['phase', 'stage', 'code', 'error_type']:
                value = last.get(key)
                if isinstance(value, str) and re.fullmatch('[A-Za-z_]{1,80}', value):safe[key] = value
            for key in ['errno', 'winerror', 'retry_count']:
                value = last.get(key)
                if type(value) is int:safe[key] = value
            relative = last.get('file')
            if isinstance(relative, str) and len(relative) <= 1024:
                try:safe['file'] = safe_relative(relative)
                except UpdateError:pass
            if type(last.get('cleanup_pending')) is bool:safe['cleanup_pending'] = last['cleanup_pending']
        return {'supported':self.supported, 'current_version':self.current_version, 'last_update':safe or None}

    def new_job(self):
        if not self.supported:
            raise UpdateError('当前是源码开发模式，请在便携版中使用软件更新')
        if read_json(self.data/STATUS, {}).get('phase') in {'scheduled','checking','stopping','backing_up','validating','installing','starting','recovering'}:
            raise UpdateError('已有更新任务正在进行，请等待完成')
        if not self.lock.acquire(blocking=False):
            raise UpdateError('已有更新包正在检查，请稍后重试')
        try:
            self.maintenance()
            if self.prepared:
                previous = self.home/'.update-staging'/self.prepared
                if previous.exists():
                    safe_remove(previous, self.home/'.update-staging')
                self.prepared = None
            identifier = uuid.uuid4().hex
            job = self.home/'.update-staging'/identifier
            job.mkdir(parents=True)
            return identifier, job
        except Exception:
            self.lock.release()
            raise

    def maintenance(self):
        """Only prune our completed jobs/backups; failed recovery stays inspectable."""
        from .database import retention_cutoff
        cutoff = retention_cutoff()
        current = read_json(self.data/STATUS, {})
        if current.get('phase') in {'scheduled','checking','stopping','backing_up','validating','installing','starting','recovering'}:
            return
        backup_root = self.home/'.update-backups'
        completed_backups = []
        if backup_root.is_dir():
            for directory in backup_root.iterdir():
                metadata = read_json(directory/'backup.json', {})
                if metadata.get('product') == PRODUCT and metadata.get('job_id') == directory.name and metadata.get('phase') == 'completed':
                    completed_backups.append((metadata.get('created_at',0),directory.name))
        newest_backup = max(completed_backups,default=(0,''))[1]
        for parent_name in ['.update-staging', '.update-backups']:
            parent = self.home/parent_name
            if not parent.is_dir():
                continue
            for directory in parent.iterdir():
                if not directory.is_dir() or not re.fullmatch(r'[0-9a-f]{32}',directory.name):
                    continue
                metadata = read_json(directory/('result.json' if parent_name == '.update-staging' else 'backup.json'), {})
                completed = metadata.get('phase') == 'completed'
                failed_prepare = (parent_name == '.update-staging' and metadata.get('preparation_failed') is True
                                  and metadata.get('phase') == 'failed_before_update' and not (directory/'plan.json').exists())
                own = (metadata.get('job_id') == directory.name and
                       (parent_name == '.update-staging' or metadata.get('product') == PRODUCT))
                expired = metadata.get('created_at', metadata.get('updated_at',time.time())) < cutoff
                older = directory.name != newest_backup
                if (completed or failed_prepare) and own and (parent_name == '.update-staging' or older or expired):
                    try:
                        safe_remove(directory, parent)
                    except OSError:
                        # Preserve the marker if rmtree removed it before a lock.
                        if failed_prepare and directory.exists():
                            try:write_json(directory/'result.json',metadata)
                            except OSError:logging.getLogger(__name__).warning('Deferred preparation cleanup marker could not be restored')

    def prepare(self, identifier, directory=None, *, expected_sha256=None):
        job = self.home/'.update-staging'/identifier
        try:
            expected_sha256 = trusted_sha256(expected_sha256)
            if directory:
                body = verify_directory(directory,trusted_manifest=expected_sha256)
                if version_tuple(body['version']) < version_tuple(self.current_version):
                    raise UpdateError('不能安装低于现有版本的更新包')
                for item in body['files']:
                    destination = job/'new'/item['path']
                    write_update_file(destination, item['path'], lambda: (Path(directory)/item['path']).open('rb'), item, 'copy_file')
                write_json(job/'new'/MANIFEST, body)
            else:
                package = job/'package.zip'
                check_trusted_file(package,expected_sha256)
                body = extract_package(package, job/'new', self.current_version)
            # The helper pins the manifest derived from the already trusted
            # input and rechecks every staged file before starting the candidate.
            plan = {'product':PRODUCT,'id':identifier,'home':str(self.home),'data':str(self.data),
                    'version':body['version'],'port':self.port,'created_at':time.time(),
                    'trusted_manifest_sha256':sha256(job/'new'/MANIFEST)}
            write_json(job/'plan.json',plan)
            self.prepared = identifier
            try:
                write_json(self.data/STATUS, {'job_id':identifier,'phase':'prepared','message':'更新包已校验，等待开始更新','version':body['version'],'updated_at':time.time()})
            except OSError:
                logging.getLogger(__name__).warning('Update prepared status could not be saved')
            return {'job_id':identifier,'version':body['version'],'current_version':self.current_version,
                    'same_version':body['version']==self.current_version,'data_directory':str(self.data),
                    'files':len(body['files']),'unpacked_bytes':sum(x['bytes'] for x in body['files'])}
        except Exception as error:
            failure = {'job_id':identifier, 'phase':'failed_before_update', 'preparation_failed':True,
                       'stage':'package_validation', 'error_type':type(error).__name__,
                       'message':str(error) if isinstance(error, UpdateError) else '更新包准备失败，原程序和统计尚未替换，请复制采集诊断定位原因。',
                       'updated_at':time.time(), 'cleanup_pending':False}
            if isinstance(error, UpdateFileError):failure.update(error.details)
            self.prepared = None
            try:
                if job.exists():safe_remove(job, self.home/'.update-staging')
            except OSError:
                failure['cleanup_pending'] = True
            try:
                write_json(self.data/STATUS, failure)
                if failure['cleanup_pending']:write_json(job/'result.json', failure)
            except OSError:
                logging.getLogger(__name__).warning('Update preparation failure record could not be saved')
            logging.getLogger(__name__).error('Update preparation failed: stage=%s file=%s code=%s error_type=%s errno=%s winerror=%s retries=%s cleanup_pending=%s',
                failure['stage'],failure.get('file','-'),failure.get('code','-'),failure['error_type'],failure.get('errno'),
                failure.get('winerror'),failure.get('retry_count',0),failure['cleanup_pending'])
            raise
        finally:
            self.lock.release()

    def cancel_upload(self, identifier):
        job = self.home/'.update-staging'/identifier
        try:
            if job.exists():
                safe_remove(job, self.home/'.update-staging')
        finally:
            self.lock.release()

    def start(self, identifier):
        if not self.lock.acquire(blocking=False):
            raise UpdateError('更新包仍在检查，请稍后重试')
        try:
            if not self.supported or identifier != self.prepared:
                raise UpdateError('请先选择并检查新版便携包')
            plan = self.home/'.update-staging'/identifier/'plan.json'
            runner = plan.parent/'update-runner.exe'
            shutil.copy2(self.home/HELPER_EXE, runner)
            write_json(self.data/STATUS, {'job_id':identifier,'phase':'scheduled','message':'已安排更新，正在准备备份',
                                         'version':read_json(plan)['version'],'updated_at':time.time()})
            try:
                subprocess.Popen([str(runner),'--job',str(plan),'--no-browser'], stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                 creationflags=NO_WINDOW | getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0))
            except OSError as error:
                write_json(self.data/STATUS, {'job_id':identifier,'phase':'failed_before_update','message':'无法启动升级助手，原程序和数据保持原样'})
                raise UpdateError('无法启动升级助手，请检查文件是否完整或被安全软件拦截') from error
            self.prepared = None
        finally:
            self.lock.release()
        return {'job_id':identifier,'started':True}
