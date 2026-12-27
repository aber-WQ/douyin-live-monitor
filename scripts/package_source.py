"""Create a portable source handoff using an explicit file allowlist.

No running service is stopped and no user data directory is read.
This script needs only Python's standard library.
"""
import ast
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import zipfile


ROOT = Path(__file__).resolve().parents[1]
CODE_SUFFIXES = {'.py', '.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.css', '.json', '.html', '.md', '.proto'}
WEB_SUFFIXES = {'.html', '.js', '.css', '.json', '.woff', '.woff2', '.ttf', '.otf', '.svg', '.png', '.jpg', '.webp', '.ico'}
OMIT_PARTS = {'__pycache__', 'node_modules', '.git', 'runtime', 'data', 'auth', 'browser', 'output', '.venv'}


def version():
    tree = ast.parse((ROOT / 'live_monitor/__init__.py').read_text(encoding='utf-8'))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == '__version__' for target in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    raise RuntimeError('Cannot read the application version')


def collect_files():
    payloads = {}

    def add(source, archive_name=None):
        source = Path(source)
        if not source.is_file() or not source.resolve().is_relative_to(ROOT):
            raise RuntimeError(f'Missing or external handoff file: {source.name}')
        name = archive_name or source.relative_to(ROOT).as_posix()
        path = Path(name)
        if path.is_absolute() or '..' in path.parts or set(path.parts) & OMIT_PARTS:
            raise RuntimeError(f'Excluded handoff path: {name}')
        if name in payloads:
            raise RuntimeError(f'Duplicate handoff path: {name}')
        payloads[name] = source.read_bytes()

    for relative in [
        'main.py', 'upgrade.py', 'mcp/server.py', 'requirements.txt', 'requirements-dev.txt', 'constraints-windows-py312.txt', 'ruff.toml', '.github/workflows/check.yml', 'README.md',
        'LICENSE', 'THIRD_PARTY_NOTICES.md', '.gitignore',
        'frontend/package.json', 'frontend/package-lock.json', 'frontend/index.html',
        'frontend/vite.config.mjs', 'docs/user-guide.md',
    ]:
        add(ROOT / relative)

    for directory in [
        'live_monitor', 'frontend/src', 'frontend/scripts', 'frontend/tests',
        'frontend/worker', 'frontend/.openai', 'scripts', 'tests',
    ]:
        for source in sorted((ROOT / directory).rglob('*')):
            parts = source.relative_to(ROOT).parts
            if not source.is_file() or set(parts) & OMIT_PARTS or source.suffix.lower() not in CODE_SUFFIXES:
                continue
            # The active web tree can contain earlier hashed builds. Attach the
            # current clean Vite output below instead of all those stale files.
            if 'web' in parts:
                continue
            add(source)

    web = ROOT / 'frontend/dist/client'
    if not (web / 'index.html').is_file():
        web = ROOT / 'live_monitor/web'
    if not (web / 'index.html').is_file():
        raise RuntimeError('Build the frontend first: cd frontend; npm ci; npm run build')
    for source in sorted(web.rglob('*')):
        if source.is_file() and source.suffix.lower() in WEB_SUFFIXES:
            add(source, 'live_monitor/web/' + source.relative_to(web).as_posix())

    # The prebuilt frontend includes third-party JS/fonts, so carry their actual
    # notices, not just links. A previously extracted handoff also has these files.
    for package_name in ['react', 'react-dom', 'echarts', 'zrender', 'tslib', 'bootstrap-icons', 'vite']:
        package_root = ROOT / 'frontend/node_modules' / package_name
        if not package_root.is_dir():
            package_root = ROOT / 'licenses/frontend' / package_name
        if not package_root.is_dir():
            raise RuntimeError(f'Missing frontend notices for {package_name}; run npm ci first')
        notices = [source for source in package_root.iterdir() if source.is_file() and
                   any(token in source.name.lower() for token in ['license', 'copying', 'notice', 'copyright'])]
        if (package_root / 'licenses').is_dir():
            notices += [source for source in (package_root / 'licenses').rglob('*') if source.is_file()]
        for source in notices:
            add(source, f'licenses/frontend/{package_name}/' + source.relative_to(package_root).as_posix())

    # Verify the npm lockfile accompanies exactly these declared dependencies.
    package = json.loads(payloads['frontend/package.json'])
    lock = json.loads(payloads['frontend/package-lock.json'])
    if lock['packages']['']['dependencies'] != package['dependencies']:
        raise RuntimeError('package-lock.json is out of sync with package.json')

    # Current builds emit local /assets references from index.html.
    html = payloads['live_monitor/web/index.html'].decode('utf-8')
    for reference in re.findall(r'(?:src|href)=["\'](/assets/[^"\']+)["\']', html):
        if 'live_monitor/web' + reference not in payloads:
            raise RuntimeError(f'Compiled page is missing an asset: {reference}')
    return payloads


def main():
    current_version = version()
    payloads = collect_files()
    manifest = {
        'application': 'douyin-live-monitor',
        'version': current_version,
        'purpose': 'Source handoff for continued development',
        'created_at': datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds'),
        'start_here': 'README.md',
        'contains_user_data': False,
        'contains_runtime_binaries': False,
        'contains_prebuilt_frontend': True,
        'requires_development_dependencies': True,
        'exclusions': ['data', 'login sessions and browser profiles', 'raw probe output', 'real gift screenshots',
                       '.venv', 'node_modules', 'research checkouts', 'build caches', 'runtime binaries'],
        'files': [{'path': name, 'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()}
                  for name, content in sorted(payloads.items())],
    }
    payloads['SOURCE_MANIFEST.json'] = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
    destination = ROOT / 'dist' / f'抖音直播监控-源码交接-v{current_version}.zip'
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.zip.tmp')
    prefix = f'douyin-live-monitor-v{current_version}'
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED, compresslevel=6, strict_timestamps=False) as archive:
        for name, content in sorted(payloads.items()):
            archive.writestr(f'{prefix}/{name}', content)
    with zipfile.ZipFile(temporary) as archive:
        if archive.testzip() is not None:
            raise RuntimeError('The source ZIP failed its integrity check')
    temporary.replace(destination)
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.with_suffix('.zip.sha256.txt').write_text(f'{digest}  {destination.name}\n', encoding='utf-8')
    print(json.dumps({'archive': str(destination), 'bytes': destination.stat().st_size,
                      'files': len(payloads), 'sha256': digest, 'contains_user_data': False},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
