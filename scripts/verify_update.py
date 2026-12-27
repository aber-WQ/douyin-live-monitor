"""Exercise the frozen legacy bootstrap and web updater on synthetic local data.

Never pass an existing user directory: this script creates its own fresh fixture.
The report contains no cookies or real gift users.
"""
import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import socket
import subprocess
import sys
import time
import zipfile

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from live_monitor.auth import protect
from live_monitor import __version__
from live_monitor.database import Database
from live_monitor.updater import APP_EXE, HELPER_EXE, MANIFEST, STATUS, read_json, sha256, verify_directory
from live_monitor.vendor.douyin_proto import Common, GiftMessage, GiftStruct, PayGrade, User


def wait_for(check, timeout=150):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except (requests.RequestException,ValueError,OSError):
            pass
        time.sleep(.4)
    raise AssertionError('Timed out waiting for isolated update verification')


def fingerprint(data, schema):
    result = {}
    with closing(sqlite3.connect(data/'monitor.db')) as connection:
        for table, columns in schema.items():
            selection = ','.join('"'+column+'"' for column in columns)
            rows = connection.execute(f'SELECT {selection} FROM {table} ORDER BY 1').fetchall()
            result[table] = hashlib.sha256(json.dumps(rows,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        result['integrity'] = connection.execute('PRAGMA integrity_check').fetchone()[0]
    result['session'] = hashlib.sha256((data/'auth/session.bin').read_bytes()).hexdigest()
    result['profile'] = (data/'auth/browser/fixture/keep.txt').read_text()
    return result


def seed(data):
    db = Database(data)
    try:
        identifier = db.add_streamer(dict(web_rid='100001',anchor_id='9',nickname='升级测试主播',url='https://live.douyin.com/100001'))
        db.set_enabled(identifier,False)
        since = db.open_session(identifier,'800000')
        for index,(name,quantity,price,sender) in enumerate([('跑车',3,1200,101),('嘉年华',1,30000,102),('玫瑰',2,None,101),('测试零价礼物',2,0,103)],1):
            gift = GiftStruct(id=10+index,name=name,type=4)
            if price is not None:
                gift.diamond_count = price
            message = GiftMessage(common=Common(room_id=800000,create_time=int(time.time())+1,msg_id=index),
                                  gift_id=10+index,gift=gift,total_count=quantity,to_user=User(id=9),
                                  user=User(id=sender,nick_name=f'演示送礼人{sender}',pay_grade=PayGrade(level=32)))
            db.gift(identifier,'800000',message,index,since,'9')
        db.snapshot({'id':identifier,'room_id':'800000','online':186000,'popularity':1543210,'supporters':2100,'hour_start':int(time.time()//3600)*3600})
    finally:
        db.close()
    profile = data/'auth/browser/fixture'
    profile.mkdir(parents=True)
    (profile/'keep.txt').write_text('isolated profile marker')
    (data/'auth/session.bin').write_bytes(protect(json.dumps({'cookie':'synthetic-not-a-session','user_agent':'fixture','expires_at':1}).encode()))
    return identifier


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--old-zip',type=Path,default=ROOT/'dist/抖音直播监控-Win10-x64-v0.2.0.zip')
    parser.add_argument('--old-version',default='0.2.0',choices=['0.2.0','0.2.1'])
    parser.add_argument('--new-directory',type=Path,required=True)
    parser.add_argument('--new-zip',type=Path,default=ROOT/f'dist/抖音直播监控-Win10-x64-v{__version__}.zip')
    parser.add_argument('--port',type=int,default=18768)
    parser.add_argument('--leave-running',action='store_true')
    args = parser.parse_args()
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',args.port))  # Never reuse another running instance.
    incoming = verify_directory(args.new_directory)
    fixture = ROOT/'portable-smoke'/('update-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    fixture.mkdir(parents=True)
    with zipfile.ZipFile(args.old_zip) as archive:
        for info in archive.infolist():
            if not (fixture/info.filename).resolve().is_relative_to(fixture.resolve()) or 'data' in Path(info.filename).parts:
                raise AssertionError('Legacy release contains unexpected paths or private data')
        archive.extractall(fixture)
    home = fixture/'抖音直播监控'
    data = home/'data'
    identifier = seed(data)
    with closing(sqlite3.connect(data/'monitor.db')) as connection:
        # Exercise a genuine pre-0.2.2 schema, not a database already migrated
        # by the source code used to create the synthetic fixture above.
        for field in ['recipient_id','recipient_name','capture_scope']:
            connection.execute(f'ALTER TABLE gifts DROP COLUMN {field}')
        connection.execute('ALTER TABLE streamers DROP COLUMN gift_scope')
        connection.commit()
        schema = {table:[row[1] for row in connection.execute(f'PRAGMA table_info({table})')]
                  for table in ['streamers','settings','sessions','gifts','snapshots']}
    before = fingerprint(data,schema)
    expected_data_id = hashlib.sha256(str(data.resolve()).encode()).hexdigest()[:16]
    base = f'http://127.0.0.1:{args.port}'
    env = dict(os.environ)
    env.pop('DOUYIN_MONITOR_DATA',None)
    system = Path(os.environ['SystemRoot'])
    env['PATH'] = os.pathsep.join([str(system/'System32'),str(system)])
    flags = getattr(subprocess,'CREATE_NO_WINDOW',0)
    process = subprocess.Popen([str(home/APP_EXE),'--port',str(args.port),'--no-browser'],env=env,creationflags=flags)
    passed = False
    try:
        old_health = wait_for(lambda: requests.get(base+'/api/health',timeout=1).json())
        assert old_health['version'] == args.old_version
        assert old_health['data_id'] == expected_data_id
        assert before == fingerprint(data,schema)
        print('LEGACY_RUNNING',flush=True)
        helper = subprocess.Popen([str(args.new_directory/HELPER_EXE),'--target',str(home),'--yes','--no-browser'],env=env,creationflags=flags)
        assert helper.wait(timeout=180) == 0,read_json(data/STATUS)
        assert process.wait(timeout=10) == 0
        bootstrap_result = read_json(data/STATUS)
        assert bootstrap_result['phase'] == 'completed',bootstrap_result
        upgraded = wait_for(lambda: requests.get(base+'/api/health',timeout=1).json())
        assert upgraded['version'] == incoming['version']
        assert before == fingerprint(data,schema),'Legacy bootstrap changed retained fixture data'
        print('LEGACY_UPGRADE_PRESERVED',flush=True)
        boot = requests.get(base+'/api/bootstrap',timeout=10).json()
        headers = {'X-App-Token':boot['token']}
        records = requests.get(base+f'/api/streamers/{identifier}/gifts',timeout=10).json()
        assert (records['total'],records['summary']['quantity'],records['summary']['known_diamonds']) == (4,8,33600)
        bad = requests.post(base+'/api/update/package',headers=headers,data=b'not a zip',timeout=30)
        assert bad.status_code == 400
        assert requests.get(base+'/api/health',timeout=3).json()['pid'] == upgraded['pid']
        assert before == fingerprint(data,schema)
        print('INVALID_PACKAGE_REJECTED_WITHOUT_SHUTDOWN',flush=True)
        with args.new_zip.open('rb') as archive:
            prepared_response = requests.post(base+'/api/update/package',headers={**headers,'Content-Type':'application/zip'},data=archive,timeout=90)
        prepared_response.raise_for_status()
        prepared = prepared_response.json()
        assert prepared['same_version'] is True
        response = requests.post(base+'/api/update/start',headers=headers,json={'job_id':prepared['job_id']},timeout=10)
        response.raise_for_status()
        result = wait_for(lambda: (state if (state:=read_json(data/STATUS,{})).get('job_id') == prepared['job_id'] and state.get('phase') in {'completed','rolled_back','recovery_required','failed_before_update'} else None))
        assert result['phase'] == 'completed',result
        current = wait_for(lambda: requests.get(base+'/api/health',timeout=1).json())
        assert current['pid'] != upgraded['pid']
        assert current['version'] == incoming['version']
        assert before == fingerprint(data,schema),'Web update changed retained fixture data'
        assert (Path(result['backup'])/'data/monitor.db').is_file()
        assert verify_directory(home)['version'] == incoming['version']
        print('WEB_UPDATE_PRESERVED',flush=True)
        with closing(sqlite3.connect(data/'monitor.db')) as connection:
            assert connection.execute('SELECT gift_scope FROM streamers WHERE id=?',(identifier,)).fetchone()[0] == 'anchor'
            assert connection.execute("SELECT COUNT(*) FROM gifts WHERE recipient_id IS NULL AND recipient_name IS NULL AND capture_scope='anchor'").fetchone()[0] == 4
        boot = requests.get(base+'/api/bootstrap',timeout=10).json()
        scoped = requests.patch(base+f'/api/streamers/{identifier}/gift-scope',
                                headers={'X-App-Token':boot['token']},json={'gift_scope':'room'},timeout=10)
        scoped.raise_for_status()
        diagnostics = requests.get(base+'/api/diagnostics',timeout=10).json()
        assert diagnostics['version'] == incoming['version']
        assert diagnostics['rooms'][0]['gift_scope'] == 'room'
        assert before == fingerprint(data,schema)
        print('SCOPE_MIGRATION_AND_DIAGNOSTICS_API_PASSED',flush=True)
        report = {'result':'passed','application_version':incoming['version'],'isolated_directory':str(home),'port':args.port,
                  'candidate_executable_sha256':sha256(args.new_directory/APP_EXE),
                  'python_node_removed_from_path':True,'legacy_version':args.old_version,'legacy_bootstrap':True,'web_local_zip_repair':True,
                  'pre_022_schema_migrated':True,'scope_and_diagnostics_api':True,
                  'invalid_zip_did_not_shutdown':True,'original_fingerprints_preserved':list(before),
                  'fixture_gift_records':4,'fixture_gift_quantity':8,'fixture_known_diamonds':33600,
                  'new_pid_after_each_update':True,'sqlite_backup':True,'real_user_database_used':False,
                  'limit':'同一台 Win10 电脑的隔离便携测试，未在另一台实机验收；非断电测试'}
        output = ROOT/'output/update-smoke-report.json'
        output.parent.mkdir(exist_ok=True)
        output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)
        passed = True
    finally:
        if not (passed and args.leave_running):
            try:
                health = requests.get(base+'/api/health',timeout=4).json()
                if health.get('data_id') == expected_data_id:
                    boot = requests.get(base+'/api/bootstrap',timeout=4).json()
                    requests.post(base+'/api/shutdown',headers={'X-App-Token':boot['token']},timeout=4).raise_for_status()
            except requests.RequestException:
                if process.poll() is None:
                    process.terminate()  # Only the fixture process started above.
            wait_for(lambda: not __import__('live_monitor.updater',fromlist=['executable_pids']).executable_pids(home/APP_EXE),timeout=70)


if __name__ == '__main__':
    main()
