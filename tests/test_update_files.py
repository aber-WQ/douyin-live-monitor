"""Windows lock failures: bounded retry, intact data and safe support evidence."""

import errno
import hashlib
import io
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from live_monitor import updater as u
from live_monitor.update_files import write_update_file, UpdateFileError
from test_updater import release, package


def denied(code=32):
    error = PermissionError(
        errno.EACCES, "synthetic private path and secret must not be exported"
    )
    error.winerror = code
    return error


class WriteRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.target = self.root / "_internal/VCRUNTIME140.dll"
        self.payload = b"synthetic payload" * 150000
        self.metadata = {
            "bytes": len(self.payload),
            "sha256": hashlib.sha256(self.payload).hexdigest(),
        }
        self.factory = Mock(side_effect=lambda: io.BytesIO(self.payload))

    def tearDown(self):
        self.temp.cleanup()

    def write(self):
        write_update_file(
            self.target,
            "_internal/VCRUNTIME140.dll",
            self.factory,
            self.metadata,
            "extract_file",
        )

    def test_mid_write_lock_restarts_source_from_zero_and_rechecks_hash(self):
        original = Path.open
        calls = [0]

        class Interrupted:
            def __init__(self, stream):
                self.stream = stream
                self.blocks = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.stream.close()

            def write(self, data):
                self.blocks += 1
                if self.blocks == 2:
                    raise denied()
                return self.stream.write(data)

        def opened(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if path == self.target and args and args[0] == "wb":
                calls[0] += 1
                if calls[0] == 1:
                    return Interrupted(stream)
            return stream

        with (
            patch.object(Path, "open", opened),
            patch("live_monitor.update_files.time.sleep"),
        ):
            self.write()
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(self.factory.call_count, 2)

    def test_access_denial_is_bounded_and_preserves_os_error_without_private_text(self):
        with (
            patch.object(Path, "open", side_effect=denied(5)),
            patch("live_monitor.update_files.time.monotonic", side_effect=[0, 0, 6]),
            patch("live_monitor.update_files.time.sleep") as sleep,
        ):
            with self.assertRaises(UpdateFileError) as caught:
                self.write()
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(caught.exception.details["winerror"], 5)
        self.assertEqual(caught.exception.details["code"], "update_access_denied")
        self.assertNotIn("private", str(caught.exception))

    def test_disk_full_is_not_retried_and_tampered_payload_is_not_accepted(self):
        with (
            patch.object(Path, "open", side_effect=OSError(errno.ENOSPC, "synthetic")),
            patch("live_monitor.update_files.time.sleep") as sleep,
        ):
            with self.assertRaises(UpdateFileError) as caught:
                self.write()
        self.assertEqual(caught.exception.details["code"], "update_disk_full")
        sleep.assert_not_called()
        self.metadata["sha256"] = "0" * 64
        with self.assertRaisesRegex(u.UpdateError, "校验失败"):
            self.write()

    def test_real_windows_handle_is_released_and_write_recovers(self):
        import ctypes
        from ctypes import wintypes
        import sys
        import threading

        if sys.platform != "win32":
            self.skipTest("Windows sharing flags required")
        self.target.parent.mkdir()
        self.target.write_bytes(b"old staged bytes")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateFileW(str(self.target), 0x80000000, 1, None, 3, 0, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        timer = threading.Timer(0.3, lambda: kernel.CloseHandle(handle))
        timer.start()
        try:
            self.write()
        finally:
            timer.join()
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_owned_staging_cleanup_recovers_from_a_real_windows_handle(self):
        import ctypes
        from ctypes import wintypes
        import sys
        import threading

        if sys.platform != "win32":
            self.skipTest("Windows sharing flags required")
        job = self.root / "stage" / "job"
        job.mkdir(parents=True)
        target = job / "locked.dll"
        target.write_bytes(b"owned staged bytes")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateFileW(str(target), 0x80000000, 1, None, 3, 0, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
        timer = threading.Timer(0.3, lambda: kernel.CloseHandle(handle))
        timer.start()
        try:
            u.safe_remove(job, job.parent)
        finally:
            timer.join()
        self.assertFalse(job.exists())


class PreparationFailureTests(unittest.TestCase):
    def test_cleanup_retry_marker_survives_partial_failed_cleanup(self):
        identifier, job = self.manager.new_job()
        marker = {
            "job_id": identifier,
            "phase": "failed_before_update",
            "preparation_failed": True,
        }
        u.write_json(job / "result.json", marker)
        self.manager.lock.release()

        def partial(directory, parent):
            (directory / "result.json").unlink()
            raise denied(32)

        with patch.object(u, "safe_remove", side_effect=partial):
            self.manager.maintenance()
        self.assertEqual(u.read_json(job / "result.json"), marker)
        self.manager.maintenance()
        self.assertFalse(job.exists())

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / "old"
        release(self.home, "0.2.12", b"OLD")
        self.incoming = self.root / "incoming"
        release(self.incoming, "0.2.13", b"NEW")
        self.data = self.home / "data"
        self.data.mkdir()
        (self.data / "monitor.db").write_bytes(b"synthetic data, must stay unchanged")
        self.manager = u.UpdateManager(self.home, self.data, "0.2.12", supported=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_failure_and_locked_cleanup_keep_reason_and_release_job_lock(self):
        identifier, job = self.manager.new_job()
        error = UpdateFileError("_internal/python312.dll", "copy_file", denied(32), 3)
        with (
            patch.object(u, "write_update_file", side_effect=error),
            patch.object(u, "safe_remove", side_effect=denied(32)),
        ):
            with self.assertRaises(UpdateFileError) as caught:
                self.manager.prepare(
                    identifier,
                    self.incoming,
                    expected_sha256=u.sha256(self.incoming / u.MANIFEST),
                )
        self.assertIs(caught.exception, error)
        self.assertFalse(self.manager.lock.locked())
        status = self.manager.status()["last_update"]
        self.assertEqual(status["stage"], "copy_file")
        self.assertTrue(status["cleanup_pending"])
        self.assertEqual(status["winerror"], 32)
        self.assertEqual(
            (self.data / "monitor.db").read_bytes(),
            b"synthetic data, must stay unchanged",
        )
        self.assertTrue((self.home / u.APP_EXE).read_bytes().startswith(b"OLD"))
        self.manager.maintenance()
        self.assertFalse(job.exists())
        second, job2 = self.manager.new_job()
        result = self.manager.prepare(
            second, self.incoming, expected_sha256=u.sha256(self.incoming / u.MANIFEST)
        )
        self.assertEqual(result["version"], "0.2.13")
        self.assertEqual(self.manager.status()["last_update"]["phase"], "prepared")
        self.assertTrue((job2 / "plan.json").exists())

    def test_failed_zip_extraction_reports_actual_file_and_diagnostics_omit_raw_paths(
        self,
    ):
        identifier, job = self.manager.new_job()
        package(self.incoming, job / "package.zip")
        error = UpdateFileError("_internal/python312.dll", "extract_file", denied(5), 2)
        with patch.object(u, "write_update_file", side_effect=error):
            with self.assertRaises(UpdateFileError):
                self.manager.prepare(
                    identifier, expected_sha256=u.sha256(job / "package.zip")
                )
        diagnostic = self.manager.diagnostics()["last_update"]
        self.assertEqual(diagnostic["file"], "_internal/python312.dll")
        self.assertEqual(diagnostic["stage"], "extract_file")
        self.assertNotIn("message", diagnostic)
        self.assertNotIn(str(self.home), str(diagnostic))
        self.assertNotIn("secret", str(diagnostic))
        u.write_json(
            self.data / u.STATUS,
            {
                "file": "../secret",
                "message": "sessionid=private",
                "reason": "private",
                "stage": "extract_file",
            },
        )
        self.assertEqual(
            self.manager.diagnostics()["last_update"], {"stage": "extract_file"}
        )


if __name__ == "__main__":
    unittest.main()
