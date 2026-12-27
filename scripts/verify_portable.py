"""Check a copied distribution on Windows without Python/Node on PATH."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile

import requests
import websocket


def wait_until(check, seconds=40):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = check()
            if value:
                return value
        except (requests.RequestException, ValueError, OSError):
            pass
        time.sleep(.5)
    raise AssertionError('Timed out waiting for portable service')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--port', type=int, default=18766)
    parser.add_argument('--offline', action='store_true', help='Check runtime/UI/guards/browser without claiming live source coverage')
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from live_monitor.process_lifecycle import BrowserJob
    directory = args.directory.resolve()
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',args.port))
    if (directory/'data/monitor.db').exists():
        raise RuntimeError('Use a freshly extracted test directory, never an existing user database')
    executable = directory / '抖音直播监控.exe'
    env = dict(os.environ)
    env.pop('DOUYIN_MONITOR_DATA', None)
    system_root = os.environ.get('SystemRoot', 'C:/Windows')
    env['PATH'] = os.pathsep.join([str(Path(system_root) / 'System32'), system_root])
    if args.offline:
        # Exercise a real guest attempt without contacting a synthetic platform
        # target. A missing login must not short-circuit this controlled failure.
        env.update(HTTPS_PROXY='http://127.0.0.1:1',HTTP_PROXY='http://127.0.0.1:1',NO_PROXY='127.0.0.1,localhost,::1')
    assert not shutil.which('node', path=env['PATH'])
    assert not shutil.which('python', path=env['PATH'])
    report = {'directory': str(directory), 'node_python_removed_from_path': True}
    report['mode'] = 'runtime-only' if args.offline else 'runtime-and-live-source'
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    subprocess.run([executable, '--self-test'], env=env, timeout=30, check=True, creationflags=flags)
    assert json.loads((directory / 'data/self-test.json').read_text())['status'] == 'ok'
    report['self_test'] = True
    test_room = '100001' if args.offline else '187786036155'
    if args.offline:
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        from live_monitor.database import Database
        db = Database(directory/'data')
        try:
            fixture_id = db.add_streamer(dict(web_rid=test_room,anchor_id='9',nickname='便携测试主播',url='https://live.douyin.com/'+test_room))
            db.set_enabled(fixture_id,False)
        finally:
            db.close()
    base = f'http://127.0.0.1:{args.port}'
    process = subprocess.Popen([executable, '--no-browser', '--port', str(args.port)], env=env, creationflags=flags)
    try:
        expected_data_id = hashlib.sha256(str(directory/'data').encode()).hexdigest()[:16]
        wait_until(lambda: requests.get(base + '/api/health', timeout=1).json().get('data_id') == expected_data_id)
        boot = requests.get(base + '/api/bootstrap', timeout=5).json()
        report['auth_state'] = boot['auth']['state']
        assert boot['auth']['state'] == 'missing'
        assert requests.get(base + '/', timeout=5).ok
        assert requests.get(base + '/api/state', headers={'Origin': 'https://example.com'}, timeout=5).status_code == 403
        assert requests.post(base + '/api/streamers', json={'url': '123456'}, timeout=5).status_code == 403
        headers = {'X-App-Token': boot['token']}
        if args.offline:
            # A paused target may be checked without resuming collection, even
            # when no authenticated session is available on a fresh install.
            response=requests.post(base+f'/api/streamers/{fixture_id}/check-live',headers=headers,timeout=5)
            response.raise_for_status()
            assert response.json()['queued']
            wait_until(lambda: any(r.get('live_detection',{}).get('status_check',{}).get('last_attempt_at') and
                                  not r.get('live_detection',{}).get('status_check',{}).get('checking')
                                  for r in requests.get(base+'/api/diagnostics',timeout=5).json()['rooms']))
            checked=requests.get(base+'/api/state',timeout=5).json()['streamers'][0]
            assert not checked['enabled'] and checked['status']=='paused' and checked['stream_status']=='unknown'
            assert checked['status_check']['error_code']!='login_required'
            report['live_detection_manual_endpoint']=True
            report['paused_check_does_not_resume']=True
            report['guest_check_without_login_under_blocked_network']=True
        if not args.offline:
            response = requests.post(base + '/api/streamers', headers=headers, json={'url': test_room}, timeout=30)
            if not response.ok:
                raise AssertionError(f'Live-source check failed: HTTP {response.status_code}, {response.text}')
            wait_until(lambda: any(row.get('online') is not None for row in requests.get(base + '/api/state', timeout=5).json()['streamers']))
            wait_until(lambda: all(requests.get(base + '/api/state', timeout=5).json()['boards'][kind] for kind in ['popularity', 'top100']))
            state = requests.get(base + '/api/state', timeout=5).json()
            report['real_online'] = [dict(nickname=row['nickname'], online=row.get('online')) for row in state['streamers']]
            report['board_rows'] = {kind: len(state['boards'][kind]) for kind in ['popularity', 'top100']}
            assert report['board_rows'] == {'popularity': 100, 'top100': 100}
        report['live_source_checked'] = not args.offline
        diagnostic = requests.get(base+'/api/diagnostics', params={'client_version':boot['version']}, timeout=5).json()
        assert diagnostic['diagnostic_schema_version'] == 2
        context = diagnostic['runtime']
        assert context['backend_version'] == context['web_build_version'] == boot['version']
        assert context['client_build_version'] == boot['version'] and context['client_build_matches_backend']
        assert context['server_port'] == args.port and context['frozen']
        first_instance = context['instance_id']
        assert not diagnostic['contains_cookies'] and not diagnostic['contains_message_bodies']
        assert diagnostic['resources']['scope'] == 'python_backend_only'
        report['diagnostic_schema_and_build_versions'] = True
        ws = websocket.create_connection(base.replace('http:', 'ws:') + '/ws', origin=base, timeout=5)
        assert json.loads(ws.recv())['streamers']
        ws.close()
        report['browser_websocket_updates'] = True
        try:
            bad = websocket.create_connection(base.replace('http:', 'ws:') + '/ws', origin='https://example.com', timeout=5)
            bad.close()
            raise AssertionError('Foreign-origin socket accepted')
        except websocket.WebSocketBadStatusException as error:
            assert error.status_code == 403
        report['local_origin_and_mutation_guards'] = True
        with tempfile.TemporaryDirectory(prefix='douyin-browser-smoke-') as profile:
            from live_monitor.paths import browser_executable
            browser_job = None
            browser = subprocess.Popen([browser_executable(), '--headless=new',
                                        '--no-first-run', '--no-default-browser-check', f'--user-data-dir={profile}',
                                        '--remote-debugging-port=0', 'about:blank'], env=env, creationflags=flags,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            channel = None
            try:
                browser_job = BrowserJob(browser)
                port_file = Path(profile) / 'DevToolsActivePort'
                wait_until(lambda: port_file.exists())
                debug_port = int(port_file.read_text().splitlines()[0])
                info = requests.get(f'http://127.0.0.1:{debug_port}/json/version', timeout=5).json()
                channel = websocket.create_connection(info['webSocketDebuggerUrl'], suppress_origin=True, timeout=5)
                channel.send(json.dumps({'id': 1, 'method': 'Storage.getCookies'}))
                assert 'cookies' in json.loads(channel.recv())['result']
                report['bundled_login_browser'] = info['Browser']
                channel.send(json.dumps({'id': 2, 'method': 'Browser.close'}))
                channel.close()
                channel = None
                try:
                    browser.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    # Match the application's owned-process cleanup instead of
                    # leaving browser children holding the temporary profile.
                    browser_job.close()
                    browser.wait(timeout=10)
                    report['bundled_browser_job_cleanup_used'] = True
            finally:
                if channel:
                    channel.close()
                if browser_job:
                    browser_job.close()
                elif browser.poll() is None:
                    browser.terminate()
                if browser.poll() is None:
                    browser.wait(timeout=10)
        requests.post(base + '/api/shutdown', headers=headers, timeout=5).raise_for_status()
        assert process.wait(timeout=45) == 0
        report['graceful_shutdown'] = True
        process = subprocess.Popen([executable, '--no-browser', '--port', str(args.port)], env=env, creationflags=flags)
        wait_until(lambda: requests.get(base + '/api/health', timeout=1).ok)
        restored = requests.get(base + '/api/bootstrap', timeout=5).json()
        assert any(row['web_rid'] == test_room for row in restored['streamers'])
        report['configuration_survives_restart'] = True
        after = requests.get(base+'/api/diagnostics', timeout=5).json()
        assert after['runtime']['instance_id'] != first_instance
        if args.offline:
            assert any(event.get('runtime_id') == first_instance and event.get('phase') == 'status_check'
                       for event in after['recent_events'])
            report['safe_diagnostic_events_survive_restart'] = True
        requests.post(base + '/api/shutdown', headers={'X-App-Token': restored['token']}, timeout=5).raise_for_status()
        assert process.wait(timeout=45) == 0
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
    report['result'] = 'passed'
    output = Path(__file__).resolve().parents[1] / 'output/portable-smoke-report.json'
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == '__main__':
    main()
