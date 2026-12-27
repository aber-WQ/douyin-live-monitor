"""Actual Windows process-tree ownership, without touching any browser/user data."""
import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import unittest

from live_monitor.process_lifecycle import BrowserJob


@unittest.skipUnless(os.name=='nt','Windows Job Object lifecycle')
class BrowserJobTests(unittest.TestCase):
    def test_closing_the_job_releases_its_root_and_child_processes(self):
        code="""import subprocess,sys,time
sys.stdin.readline()
child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'])
print(child.pid,flush=True)
time.sleep(60)
"""
        process=subprocess.Popen([sys.executable,'-u','-c',code],stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,text=True,creationflags=subprocess.CREATE_NO_WINDOW)
        job=None
        child_handle=None
        api=ctypes.WinDLL('kernel32',use_last_error=True)
        api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD]
        api.OpenProcess.restype=wintypes.HANDLE
        api.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        api.WaitForSingleObject.restype=wintypes.DWORD
        api.CloseHandle.argtypes=[wintypes.HANDLE]
        try:
            job=BrowserJob(process)
            process.stdin.write('start\n')
            process.stdin.flush()
            child=int(process.stdout.readline())
            child_handle=api.OpenProcess(0x00100000,False,child)  # SYNCHRONIZE
            self.assertTrue(child_handle)
            job.close()
            process.wait(timeout=10)
            self.assertEqual(api.WaitForSingleObject(child_handle,10000),0)
            job.close()  # Repeated shutdown must not close an unrelated handle.
        finally:
            if job: job.close()
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            process.stdin.close()
            process.stdout.close()
            if child_handle: api.CloseHandle(child_handle)


if __name__=='__main__':
    unittest.main(verbosity=2)
