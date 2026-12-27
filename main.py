"""Portable launcher. Start the local service and open the default browser."""

import argparse
import hashlib
import json
import logging
from logging.handlers import TimedRotatingFileHandler
import os
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser

import requests
import uvicorn

from live_monitor.app import create_app
from live_monitor.paths import (
    DATA,
    HOME,
    node_executable,
    browser_executable,
    web_directory,
)
from live_monitor import __version__
from live_monitor.updater import (
    UpdateError,
    check_data_directory,
    file_lease,
    read_json,
    write_json,
)


def available_port(preferred, open_browser):
    data_id = hashlib.sha256(str(DATA).encode()).hexdigest()[:16]
    for port in range(preferred, preferred + 30):
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", port))
            return port
        except OSError:
            try:
                body = requests.get(
                    f"http://127.0.0.1:{port}/api/health", timeout=0.5
                ).json()
                if (
                    body.get("application") == "douyin-monitor"
                    and body.get("data_id") == data_id
                ):
                    if open_browser:
                        webbrowser.open(f"http://127.0.0.1:{port}")
                    return None
            except (requests.RequestException, ValueError):
                pass
    raise RuntimeError("没有可用的本地端口，请关闭重复运行的程序后重试")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--check-data", action="store_true")
    parser.add_argument("--after-update")
    args = parser.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    log_dir = DATA / "logs"
    log_dir.mkdir(exist_ok=True)
    handler = TimedRotatingFileHandler(
        log_dir / "monitor.log", when="midnight", backupCount=6, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    # Old log files also expire when a machine has been powered off for days.
    from live_monitor.database import retention_cutoff

    for log_file in log_dir.glob("monitor.log.*"):
        if log_file.is_file() and log_file.stat().st_mtime < retention_cutoff():
            log_file.unlink()
    if args.self_test:
        from live_monitor.sources import signed_params

        signed = signed_params({"aid": "6383", "test": "1"})
        assert signed.get("a_bogus")
        web = web_directory()
        assert web is not None and (web / "index.html").is_file(), (
            "网页未构建或版本与程序不一致"
        )
        browser_executable()
        (DATA / "self-test.json").write_text(
            json.dumps(
                {
                    "status": "ok",
                    "version": __version__,
                    "signature": True,
                    "web": True,
                    "browser": True,
                }
            ),
            encoding="utf-8",
        )
        if sys.stdout:
            print("SELF_TEST_OK", flush=True)
        return
    if args.check_data:
        if not os.environ.get("DOUYIN_MONITOR_DATA"):
            raise UpdateError("数据兼容检查需要显式指定独立 DOUYIN_MONITOR_DATA 目录")
        write_json(
            DATA / "data-check.json",
            {**check_data_directory(DATA), "version": __version__},
        )
        return
    update_state = read_json(DATA / "update-status.json", {})
    if update_state.get("phase") == "recovery_required":
        raise UpdateError(
            "上次更新未能自动恢复，请先保留 data 和升级备份，由维护者恢复后再启动"
        )
    if update_state.get("phase") in {
        "scheduled",
        "checking",
        "stopping",
        "backing_up",
        "validating",
        "installing",
        "starting",
        "recovering",
    } and args.after_update != update_state.get("job_id"):
        raise UpdateError("程序正在更新，请等待更新完成后再启动")
    try:
        with file_lease(DATA / "runtime.lock"):
            from live_monitor.backups import apply_pending_restore, PENDING

            while True:
                apply_pending_restore(DATA)
                serve(args)
                if not (DATA / PENDING).exists():
                    break
                args.no_browser = True
                args.reuse_port = True
    except UpdateError:
        runtime = read_json(DATA / "runtime.json", {})
        try:
            health = requests.get(
                f"http://127.0.0.1:{runtime['port']}/api/health", timeout=1
            ).json()
            if (
                health.get("data_id")
                == hashlib.sha256(str(DATA).encode()).hexdigest()[:16]
            ):
                if not args.no_browser:
                    webbrowser.open(f"http://127.0.0.1:{runtime['port']}")
                return
        except (KeyError, requests.RequestException, ValueError):
            pass
        raise


def serve(args):
    port = (
        args.port
        if getattr(args, "reuse_port", False)
        else available_port(args.port, not args.no_browser)
    )
    if port is None:
        return
    args.port = port
    app = create_app(port=port)
    # Windows may retain a reset page transport in Server.wait_closed(). Bound
    # only the HTTP/WS drain, then run the application lifespan cleanup so room
    # collectors, signing and SQLite still close through their normal path.
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            loop="asyncio",
            ws="websockets-sansio",
            access_log=False,
            log_config=None,
            timeout_graceful_shutdown=10,
        )
    )
    app.state.shutdown_callback = lambda: setattr(server, "should_exit", True)
    write_json(
        DATA / "runtime.json",
        {"pid": os.getpid(), "port": port, "version": __version__},
    )
    if not args.no_browser:

        def open_when_ready():
            for _ in range(60):
                if server.started:
                    webbrowser.open(f"http://127.0.0.1:{port}")
                    return
                time.sleep(0.25)

        threading.Thread(target=open_when_ready, daemon=True).start()
    server.run()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("Application startup failed")
        if os.name == "nt" and getattr(sys, "frozen", False):
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                None,
                "启动失败。请查看程序目录 data/logs/monitor.log 后重试。",
                "抖音直播监控",
                0x10,
            )
        raise
