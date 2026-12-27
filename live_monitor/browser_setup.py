"""Install a verified, per-user Google browser only on explicit local consent."""
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time
import zipfile

import requests

VERSION = "158.0.8127.107"
URL = f"https://storage.googleapis.com/chrome-for-testing-public/{VERSION}/win64/chrome-win64.zip"
SHA256 = "d0a7815ae8a34213d3ebf1a212f012b19465d85d2d1518158e3fe27126214337"
SIZE = 215816316
_lock = threading.Lock()


def _confirm():
    import ctypes
    return ctypes.windll.user32.MessageBoxW(
        0, "未发现 Chrome。是否从 Google 官方下载验证浏览器（约 206 MiB）？"
        "仅保存到本机当前用户目录，无需系统安装。取消后也可自行安装 Chrome。",
        "抖音直播监控 · 验证浏览器", 0x10024
    ) == 6


def prepare_browser(cancelled):
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        raise RuntimeError("请先安装 Google Chrome")
    directory = Path(os.environ["LOCALAPPDATA"]) / "DouyinLiveMonitor" / "Browser"
    with _lock:
        return _ensure(directory, cancelled)


def _ensure(directory, cancelled):
    target = directory / VERSION
    executable = target / "chrome.exe"
    if executable.is_file():
        return str(executable)
    if cancelled.is_set() or not _confirm() or cancelled.is_set():
        raise RuntimeError("已取消浏览器下载")
    directory.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 600

    def check():
        if cancelled.is_set() or time.monotonic() > deadline:
            raise RuntimeError("浏览器下载已取消或超时")

    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        archive = Path(tmp) / "browser.zip"
        digest = hashlib.sha256()
        with requests.get(URL, stream=True, timeout=(10, 20), allow_redirects=False) as response:
            if response.status_code != 200:
                raise RuntimeError("浏览器下载失败，请检查网络或自行安装 Chrome")
            with archive.open("wb") as out:
                for chunk in response.iter_content(262144):
                    check()
                    if out.tell() + len(chunk) > SIZE:
                        raise RuntimeError("浏览器文件大小异常")
                    out.write(chunk)
                    digest.update(chunk)
        if digest.hexdigest() != SHA256:
            raise RuntimeError("浏览器完整性校验失败")
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.infolist():
                check()
                bundle.extract(member, tmp)
        folder = Path(tmp) / "chrome-win64"
        if not (folder / "chrome.exe").is_file():
            raise RuntimeError("验证浏览器文件不完整")
        check()
        # Windows may briefly hold newly extracted browser DLLs for scanning.
        for attempt in range(21):
            check()
            try:
                folder.rename(target)
                break
            except PermissionError:
                if attempt == 20:
                    raise
                cancelled.wait(0.5)
    return str(executable)
