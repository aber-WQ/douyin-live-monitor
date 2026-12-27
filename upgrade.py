"""Independent frozen update helper, including bootstrap from portable v0.2.0."""

import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import webbrowser

from live_monitor.updater import (
    APP_EXE,
    MANIFEST,
    PRODUCT,
    STATUS,
    UpdateError,
    UpdateManager,
    apply_job,
    read_json,
    trusted_sha256,
    validate_target,
    verify_directory,
    write_json,
)


def choose_old_executable():
    class OpenFileName(ctypes.Structure):
        _fields_ = [
            ("lStructSize", wintypes.DWORD),
            ("hwndOwner", wintypes.HWND),
            ("hInstance", wintypes.HINSTANCE),
            ("lpstrFilter", wintypes.LPCWSTR),
            ("lpstrCustomFilter", wintypes.LPWSTR),
            ("nMaxCustFilter", wintypes.DWORD),
            ("nFilterIndex", wintypes.DWORD),
            ("lpstrFile", wintypes.LPWSTR),
            ("nMaxFile", wintypes.DWORD),
            ("lpstrFileTitle", wintypes.LPWSTR),
            ("nMaxFileTitle", wintypes.DWORD),
            ("lpstrInitialDir", wintypes.LPCWSTR),
            ("lpstrTitle", wintypes.LPCWSTR),
            ("Flags", wintypes.DWORD),
            ("nFileOffset", wintypes.WORD),
            ("nFileExtension", wintypes.WORD),
            ("lpstrDefExt", wintypes.LPCWSTR),
            ("lCustData", ctypes.c_ssize_t),
            ("lpfnHook", ctypes.c_void_p),
            ("lpTemplateName", wintypes.LPCWSTR),
            ("pvReserved", ctypes.c_void_p),
            ("dwReserved", wintypes.DWORD),
            ("FlagsEx", wintypes.DWORD),
        ]

    buffer = ctypes.create_unicode_buffer(32768)
    request = OpenFileName()
    request.lStructSize = ctypes.sizeof(request)
    request.lpstrFilter = "抖音直播监控程序\0" + APP_EXE + "\0所有程序\0*.exe\0\0"
    request.lpstrFile = ctypes.cast(buffer, wintypes.LPWSTR)
    request.nMaxFile = 32768
    request.lpstrTitle = "选择旧版的抖音直播监控.exe，保留该目录中的数据"
    request.Flags = 0x1000 | 0x800 | 0x8 | 0x2000000 | 0x80000
    function = ctypes.windll.comdlg32.GetOpenFileNameW
    function.argtypes = [ctypes.POINTER(OpenFileName)]
    function.restype = wintypes.BOOL
    return Path(buffer.value) if function(ctypes.byref(request)) else None


def message(text, flags=0x40):
    return ctypes.windll.user32.MessageBoxW(
        None, text, "抖音直播监控 · 升级旧版", flags
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", type=Path)
    parser.add_argument("--target", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--data", type=Path)
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    plan_path = args.job
    interactive = not args.job and not args.yes
    try:
        if not plan_path:
            if not args.manifest_sha256:
                raise UpdateError(
                    "请先核对可信发布渠道提供的便携 ZIP SHA256。已有新版可在软件更新中粘贴发布值，旧版可退出后复制完整 data 到新版目录。命令行助手须另提供可信的 --manifest-sha256。"
                )
            expected = trusted_sha256(args.manifest_sha256)
            source = args.source or (
                Path(sys.executable).parent
                if getattr(sys, "frozen", False)
                else Path(__file__).parent
            )
            incoming = verify_directory(source, trusted_manifest=expected)
            old_executable = (
                args.target / APP_EXE if args.target else choose_old_executable()
            )
            if not old_executable:
                return 0
            target = validate_target(old_executable.parent)
            if target == source.resolve():
                raise UpdateError(
                    "请选择旧版所在的另一目录。新安装直接打开主程序；已有旧版时请不要先覆盖旧目录。"
                )
            old_version = read_json(target / MANIFEST, {}).get("version", "0.2.0")
            data = (args.data or target / "data").resolve()
            if (
                interactive
                and message(
                    f"将旧版目录更新至 v{incoming['version']}：\n{target}\n\n保留数据目录：\n{data}\n\n程序会正常退出旧版、备份统计和会话、验证兼容性后更新。更新期间会暂停采集。\n\n是否开始？",
                    0x24,
                )
                != 6
            ):
                return 0
            manager = UpdateManager(target, data, old_version, supported=True)
            identifier, job = manager.new_job()
            manager.prepare(identifier, directory=source, expected_sha256=expected)
            plan_path = job / "plan.json"
        result = apply_job(plan_path)
        if result["phase"] == "completed":
            if interactive:
                message(
                    "更新完成，原统计数据和主播配置已保留。\n\n升级前备份：\n"
                    + result["backup"]
                )
            if not args.no_browser:
                webbrowser.open(f"http://127.0.0.1:{result['port']}/")
            return 0
        if interactive:
            message(result["message"] + "\n\n备份位置：\n" + result["backup"], 0x10)
        return 1
    except Exception as error:
        if plan_path:
            plan = read_json(plan_path, {})
            if plan.get("product") == PRODUCT:
                write_json(
                    Path(plan["data"]) / STATUS,
                    {
                        "job_id": plan["id"],
                        "phase": "failed_before_update",
                        "message": "更新未能开始，原数据未清空：" + str(error),
                        "error": type(error).__name__,
                    },
                )
        if interactive:
            message(str(error), 0x10)
        elif sys.stderr:
            print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
