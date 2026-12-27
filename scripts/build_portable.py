"""Build a self-contained x64 Windows distribution. Never include local user data."""
import argparse
from datetime import datetime
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from live_monitor.paths import browser_executable, node_executable
from live_monitor import __version__
from live_monitor.updater import HELPER_EXE, MANIFEST, sha256, write_release_manifest, check_manifest, write_json


FORMAT_GUARD = [
    'main.py','upgrade.py','live_monitor/trends.py','live_monitor/pk_routes.py','live_monitor/leaderboards.py',
    'live_monitor/pk_settlement.py','live_monitor/health.py','live_monitor/operations.py','live_monitor/sampling.py',
    'tests/test_revision_contracts.py',
    'live_monitor/collection_control.py', 'live_monitor/update_files.py', 'live_monitor/valuation.py',
    'tests/test_audit_fixes.py', 'tests/test_update_files.py', 'tests/test_valuation_and_hour.py',
    'tests/test_offline_evidence.py', 'tests/test_page_offline.py', 'tests/test_status_resilience.py',
]


def copy_licenses(destination, node):
    destination.mkdir(parents=True, exist_ok=True)
    node_license = node.parent / 'LICENSE'
    if node_license.exists():
        shutil.copy2(node_license, destination / 'node-LICENSE')
    for distribution in importlib.metadata.distributions():
        name = distribution.metadata.get('Name', 'unknown')
        for relative in distribution.files or []:
            if relative.suffix.lower() in {'.py', '.pyc', '.pyd', '.dll', '.so'} or '__pycache__' in relative.parts:
                continue
            if any('license' in piece.lower() or 'copying' in piece.lower() or 'notice' in piece.lower() for piece in relative.parts):
                source = Path(distribution.locate_file(relative))
                if source.is_file():
                    target = destination / 'python' / name / Path(*relative.parts[-2:])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
    for package in ['react', 'react-dom', 'echarts', 'zrender', 'tslib', 'bootstrap-icons', 'vite']:
        directory = ROOT / 'frontend' / 'node_modules' / package
        for source in directory.iterdir():
            if source.is_file() and any(token in source.name.lower() for token in ['license', 'copying', 'notice']):
                target = destination / 'frontend' / package / source.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        if (directory / 'licenses').exists():
            shutil.copytree(directory / 'licenses', destination / 'frontend' / package / 'licenses', dirs_exist_ok=True)


def source_zip(path):
    allowed_files = ['main.py', 'upgrade.py', 'requirements.txt', 'requirements-dev.txt', 'constraints-windows-py312.txt', 'ruff.toml', '.github/workflows/check.yml', 'README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', '.gitignore',
                     'frontend/package.json', 'frontend/package-lock.json', 'frontend/index.html', 'frontend/vite.config.mjs', 'docs/user-guide.md']
    allowed_dirs = ['live_monitor', 'frontend/src', 'frontend/scripts', 'frontend/tests', 'frontend/worker', 'frontend/.openai', 'scripts', 'tests']
    allowed_files.append('mcp/server.py')
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6, strict_timestamps=False) as archive:
        for name in allowed_files:
            source = ROOT / name
            if source.is_file():
                archive.write(source, name)
        for name in allowed_dirs:
            for source in (ROOT / name).rglob('*'):
                relative = source.relative_to(ROOT)
                if source.is_file() and not set(relative.parts) & {'__pycache__', 'runtime', 'web', 'node_modules', 'data'} and source.suffix != '.pyc':
                    archive.write(source, relative.as_posix())


def quality_checks():
    subprocess.run([sys.executable,'-m','ruff','check','live_monitor','scripts','tests','main.py','upgrade.py'],cwd=ROOT,check=True)
    subprocess.run([sys.executable,'-m','ruff','format','--check',*FORMAT_GUARD],cwd=ROOT,check=True)
    subprocess.run(['npm.cmd','run','build'],cwd=ROOT/'frontend',check=True)
    subprocess.run(['npm.cmd','test'],cwd=ROOT/'frontend',check=True)
    with tempfile.TemporaryDirectory(prefix='douyin-build-tests-') as isolated_data:
        test_environment = {**os.environ, 'DOUYIN_MONITOR_DATA': isolated_data,
                            'HTTP_PROXY':'http://127.0.0.1:1','HTTPS_PROXY':'http://127.0.0.1:1',
                            'ALL_PROXY':'http://127.0.0.1:1','NO_PROXY':'127.0.0.1,localhost'}
        subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-v'], cwd=ROOT, env=test_environment, check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser-dir',type=Path)
    parser.add_argument('--node-exe',type=Path)
    parser.add_argument('--check-only',action='store_true')
    parser.add_argument('--stage-dir', type=Path, help='Optional parent for a fresh unpacked build. Final ZIP stays in dist.')
    args = parser.parse_args()
    if sys.platform != 'win32' or sys.maxsize <= 2**32:
        raise RuntimeError('Build with 64-bit Python on Windows')
    if args.check_only:
        quality_checks()
        return
    node = (args.node_exe or Path(node_executable())).resolve()
    browser = (args.browser_dir or Path(browser_executable()).parent).resolve()
    node_version = subprocess.check_output([str(node),'--version'],text=True,creationflags=subprocess.CREATE_NO_WINDOW).strip()
    chrome_version = subprocess.check_output(
        ['powershell.exe','-NoProfile','-NonInteractive','-Command',
         '[Diagnostics.FileVersionInfo]::GetVersionInfo($env:DOUYIN_BUILD_CHROME_EXE).ProductVersion'],
        env={**os.environ,'DOUYIN_BUILD_CHROME_EXE':str(browser/'chrome.exe')},text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip()
    if not re.fullmatch(r'v22\.\d+\.\d+',node_version) or tuple(map(int,node_version[1:].split('.')))<(22,23,5):
        raise RuntimeError('Use the patched Node.js 22 LTS branch (22.23.5 or newer) with --node-exe')
    if not re.fullmatch(r'\d+\.\d+\.\d+\.\d+',chrome_version) or tuple(map(int,chrome_version.split('.')))<(158,0,8127,107):
        raise RuntimeError('Use a patched Chrome for Testing win64 release (158.0.8127.107 or newer) with --browser-dir')
    quality_checks()
    name = '抖音直播监控'
    # Always create a fresh release directory. Never replace an earlier portable
    # directory, which may already contain a user's data or running instance.
    build_id = f'v{__version__}-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    distribution = (args.stage_dir.resolve() if args.stage_dir else ROOT/'dist/releases')/build_id
    (ROOT/'dist').mkdir(exist_ok=True)
    build = ROOT/'build'/build_id
    distribution.mkdir(parents=True)
    build.mkdir(parents=True)
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir', '--windowed',
                    '--name', name, '--distpath', str(distribution), '--workpath', str(build/'main'),
                    '--specpath', str(build),
                    '--add-data', f'{ROOT / "frontend/dist/client"};live_monitor/web',
                    '--add-data', f'{ROOT / "live_monitor/vendor/sign.js"};live_monitor/vendor',
                    '--add-data', f'{ROOT / "live_monitor/vendor/a_bogus.js"};live_monitor/vendor',
                    '--add-data', f'{ROOT / "live_monitor/sign.js"};live_monitor',
                    '--hidden-import', 'uvicorn.loops.asyncio', '--hidden-import', 'uvicorn.protocols.http.h11_impl',
                    '--hidden-import', 'uvicorn.protocols.websockets.websockets_sansio_impl',
                    '--hidden-import', 'uvicorn.lifespan.on', '--hidden-import', 'betterproto.lib.google.protobuf',
                    str(ROOT / 'main.py')], cwd=ROOT, check=True)
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--windowed',
                    '--name', Path(HELPER_EXE).stem, '--distpath', str(build/'helper-dist'), '--workpath', str(build/'helper'),
                    '--specpath', str(build), str(ROOT/'upgrade.py')], cwd=ROOT, check=True)
    output = distribution / name
    shutil.copy2(build/'helper-dist'/HELPER_EXE,output/HELPER_EXE)
    runtime = output / '_internal/live_monitor/runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    shutil.copy2(node, runtime / 'node.exe')
    finish_release(output, browser, node, node_version, chrome_version)


def finish_release(output, browser, node, node_version, chrome_version):
    name = output.name
    runtime = output / '_internal/live_monitor/runtime'
    payload = {}
    environment = {
        'application_version': __version__, 'python': sys.version,
        'node': node_version,'browser':chrome_version,
        'node_exe_sha256': sha256(runtime / 'node.exe'),
        'browser_exe_sha256': sha256(browser / 'chrome.exe'),
        'python_packages': {d.metadata['Name']: d.version for d in importlib.metadata.distributions()},
        'scope': 'Actual build inputs. No user profiles included.',
    }
    (output / '_internal/live_monitor/build-environment.json').write_text(json.dumps(environment, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    for file in ['README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md']:
        shutil.copy2(ROOT / file, output / file)
    (output / '使用说明.txt').write_text(
        f'抖音直播监控 v{__version__}（Windows 10/11 x64）\n\n'
        '首次使用：完整解压，双击 抖音直播监控.exe，游客即可添加主播并监控公开数据。\n'
        '需要礼物采集时登录并开启该主播的“礼物监控”；新添加默认关闭，最多1至5路礼物连接，普通监控数量不受此保护值限制。\n'
        '已有旧版：先对照可信发布消息核对便携 ZIP 的 SHA256。正常退出旧版后，把完整 data 复制到尚未启动的新版目录，再启动新版。\n'
        '软件内更新需要从可信发布消息独立取得的 ZIP SHA256。保留旧目录和原数据备份。\n'
        '不要双开同一数据库，不能只复制 monitor.db。回滚使用旧程序及升级前整份 data。\n'
        '网页更新持续遇到写入失败时，可正常退出旧版，按上述方法迁移完整 data。\n'
        '更新时暂停采集，暂停期间的礼物不能补回。请保持开机，不要中途移动目录。\n'
        '仅关闭网页不会停止采集；页面底部可退出程序。\n'
        '换电脑：先正常退出，再复制整个原程序目录（包括 data）。新电脑首次重新登录。\n'
        '仅下载全新程序不会自动取得另一台电脑的数据。完整说明见 README.md。\n', encoding='utf-8-sig')
    source_zip(output / '源码.zip')
    copy_licenses(output / 'licenses',node)
    manifest = write_release_manifest(output,__version__)
    if payload:
        manifest['files'].extend({'path': key, 'bytes': path.stat().st_size, 'sha256': sha256(path)}
                                 for key, path in payload.items())
        manifest['files'].sort(key=lambda item:item['path'])
        check_manifest(manifest)
        write_json(output / MANIFEST, manifest)
    zip_path = ROOT / 'dist' / f'抖音直播监控-Win10-x64-v{__version__}.zip'
    candidate = zip_path.with_suffix('.zip.tmp')
    with zipfile.ZipFile(candidate, 'w', zipfile.ZIP_DEFLATED, compresslevel=5, strict_timestamps=False) as archive:
        for relative in [MANIFEST]+[item['path'] for item in manifest['files']]:
            archive.write(payload.get(relative, output/relative), (Path(name)/relative).as_posix())
    with zipfile.ZipFile(candidate) as archive:
        import hashlib
        for item in manifest['files']:
            with archive.open((Path(name)/item['path']).as_posix()) as file:
                if hashlib.file_digest(file,'sha256').hexdigest() != item['sha256']:
                    raise RuntimeError('Archive differs from the verified build')
    candidate.replace(zip_path)
    zip_path.with_suffix('.zip.sha256').write_text(sha256(zip_path)+'  '+zip_path.name+'\n',encoding='utf-8')
    zip_path.with_suffix('.release-json.sha256').write_text(sha256(output/MANIFEST)+'  '+MANIFEST+'\n',encoding='utf-8')
    if payload:
        print(f'ZIP_ONLY {len(payload)} browser files read directly from the build input',flush=True)
    else:
        print(f'PORTABLE_DIRECTORY {output}',flush=True)
    print(f'PORTABLE_READY {zip_path}', flush=True)


if __name__ == '__main__':
    main()
