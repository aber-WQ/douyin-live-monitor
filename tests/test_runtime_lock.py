"""Real Windows byte-range lock contention must not escape as PermissionError."""
import os
import tempfile
import unittest
from pathlib import Path

from live_monitor.updater import UpdateError,file_lease


@unittest.skipUnless(os.name=='nt','Windows byte-range locks')
class RuntimeLockTests(unittest.TestCase):
    def test_existing_byte_is_not_read_before_contended_lock_is_handled(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'runtime.lock'
            with file_lease(path):
                with self.assertRaises(UpdateError):
                    with file_lease(path):self.fail('Two leases acquired')
            with file_lease(path):pass

    def test_content_is_preserved_and_exception_releases_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'runtime.lock';path.write_bytes(b'original')
            with self.assertRaisesRegex(RuntimeError,'fixture'):
                with file_lease(path):raise RuntimeError('fixture')
            self.assertEqual(path.read_bytes(),b'original')
            with file_lease(path):pass
