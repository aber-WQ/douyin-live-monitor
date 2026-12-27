import os
from pathlib import Path
import shutil
import sys
import json


ASSETS = Path(__file__).resolve().parent
HOME = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else ASSETS.parent
DATA = Path(os.environ.get("DOUYIN_MONITOR_DATA", HOME / "data")).resolve()


def web_directory(assets=ASSETS):
    from . import __version__
    candidate=Path(assets)/'web'
    if not getattr(sys,'frozen',False) and Path(assets)==ASSETS:
        built=HOME/'frontend/dist/client'
        if (built/'index.html').is_file():candidate=built
    try:
        info=json.loads((candidate/'build-info.json').read_text(encoding='utf-8'))
        if info.get('version')!=__version__:return None
    except (OSError,ValueError):return None
    return candidate


def node_executable():
    bundled = ASSETS / "runtime" / "node.exe"
    if bundled.is_file():
        return str(bundled)
    executable = shutil.which("node")
    if not executable:
        raise RuntimeError("缺少 JavaScript 运行环境，请使用完整便携包")
    return executable


def browser_executable():
    bundled = ASSETS / "runtime" / "browser" / "chrome.exe"
    if bundled.is_file():
        return str(bundled)
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    candidates = sorted(cache.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
    candidates += sorted(cache.glob("chromium-*/chrome-win/chrome.exe"), reverse=True)
    if candidates:
        return str(candidates[0])
    for folder in [os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", "")]:
        executable = Path(folder) / "Google/Chrome/Application/chrome.exe"
        if executable.is_file():
            return str(executable)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        chrome = Path(local) / "Google/Chrome/Application/chrome.exe"
        if chrome.is_file():
            return str(chrome)
    raise FileNotFoundError("缺少登录浏览器，请安装 Google Chrome")

