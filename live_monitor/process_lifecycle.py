"""Own only the isolated browser process tree, including orphaned renderers."""
import ctypes
from ctypes import wintypes
import os


class _BasicLimits(ctypes.Structure):
    _fields_ = [('process_time',ctypes.c_longlong),('job_time',ctypes.c_longlong),
        ('flags',wintypes.DWORD),('minimum_working_set',ctypes.c_size_t),
        ('maximum_working_set',ctypes.c_size_t),('active_process_limit',wintypes.DWORD),
        ('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name,ctypes.c_ulonglong) for name in
        ['read_operations','write_operations','other_operations','read_bytes','write_bytes','other_bytes']]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [('basic',_BasicLimits),('io',_IoCounters),
        ('process_memory',ctypes.c_size_t),('job_memory',ctypes.c_size_t),
        ('peak_process_memory',ctypes.c_size_t),('peak_job_memory',ctypes.c_size_t)]


class BrowserJob:
    """Windows kills this launched browser's remaining children on handle close.

    The job is unnamed, non-inheritable and assigned using the Popen process
    handle. It never finds or terminates browsers by executable name/profile.
    """
    def __init__(self, process):
        self.handle = None
        if os.name != 'nt':
            return
        api = ctypes.WinDLL('kernel32',use_last_error=True)
        api.CreateJobObjectW.argtypes = [ctypes.c_void_p,wintypes.LPCWSTR]
        api.CreateJobObjectW.restype = wintypes.HANDLE
        api.SetInformationJobObject.argtypes = [wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
        api.SetInformationJobObject.restype = wintypes.BOOL
        api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE,wintypes.HANDLE]
        api.AssignProcessToJobObject.restype = wintypes.BOOL
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        self._close = api.CloseHandle
        handle = api.CreateJobObjectW(None,None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            limits = _ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not api.SetInformationJobObject(handle,9,ctypes.byref(limits),ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not api.AssignProcessToJobObject(handle,int(process._handle)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.handle = handle
        except BaseException:
            self._close(handle)
            raise

    def close(self):
        handle,self.handle = self.handle,None
        if handle is not None:
            self._close(handle)
