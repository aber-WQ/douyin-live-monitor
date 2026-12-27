"""Low-frequency read-only accounting of this backend's process descendants.

Windows Toolhelp supplies process IDs, parent IDs, thread counts and names.
No command lines, paths, browser profiles, handles or credentials are exported.
"""
import ctypes
from ctypes import wintypes
import os
from pathlib import PureWindowsPath
import time


class ProcessEntry(ctypes.Structure):
    _fields_=[('size',wintypes.DWORD),('usage',wintypes.DWORD),('pid',wintypes.DWORD),
        ('heap',ctypes.c_size_t),('module',wintypes.DWORD),('threads',wintypes.DWORD),
        ('parent',wintypes.DWORD),('priority',wintypes.LONG),('flags',wintypes.DWORD),('name',wintypes.WCHAR*260)]


class MemoryCounters(ctypes.Structure):
    _fields_=[('cb',wintypes.DWORD),('faults',wintypes.DWORD)]+[(name,ctypes.c_size_t) for name in
        ['peak','working','paged_peak','paged','nonpaged_peak','nonpaged','pagefile','pagefile_peak','private']]


def inventory():
    api=ctypes.WinDLL('kernel32',use_last_error=True)
    api.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD]
    api.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
    api.CloseHandle.argtypes=[wintypes.HANDLE]
    for name in ['Process32FirstW','Process32NextW']:
        method=getattr(api,name);method.argtypes=[wintypes.HANDLE,ctypes.POINTER(ProcessEntry)];method.restype=wintypes.BOOL
    handle=api.CreateToolhelp32Snapshot(2,0)
    if handle==ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    rows={}
    try:
        entry=ProcessEntry();entry.size=ctypes.sizeof(entry)
        valid=api.Process32FirstW(handle,ctypes.byref(entry))
        while valid:
            rows[entry.pid]={'pid':entry.pid,'parent_pid':entry.parent,'threads':entry.threads,
                'name':PureWindowsPath(entry.name).name[:100]}
            valid=api.Process32NextW(handle,ctypes.byref(entry))
    finally:api.CloseHandle(handle)
    return rows


def process_usage(pid):
    api=ctypes.WinDLL('kernel32',use_last_error=True);psapi=ctypes.WinDLL('psapi',use_last_error=True)
    api.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];api.OpenProcess.restype=wintypes.HANDLE
    api.CloseHandle.argtypes=[wintypes.HANDLE]
    api.GetProcessTimes.argtypes=[wintypes.HANDLE,*[ctypes.POINTER(wintypes.FILETIME)]*4];api.GetProcessTimes.restype=wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes=[wintypes.HANDLE,ctypes.c_void_p,wintypes.DWORD];psapi.GetProcessMemoryInfo.restype=wintypes.BOOL
    handle=api.OpenProcess(0x1000|0x10,False,pid)  # Query limited information and VM read.
    if not handle:return None
    try:
        values=[wintypes.FILETIME() for _ in range(4)]
        if not api.GetProcessTimes(handle,*[ctypes.byref(v) for v in values]):return None
        seconds=lambda v:((v.dwHighDateTime<<32)|v.dwLowDateTime)/10000000
        memory=MemoryCounters();memory.cb=ctypes.sizeof(memory)
        have_memory=bool(psapi.GetProcessMemoryInfo(handle,ctypes.byref(memory),memory.cb))
        return {'created_at':seconds(values[0])-11644473600,'cpu_seconds':seconds(values[2])+seconds(values[3]),
            'working_bytes':memory.working if have_memory else None,'private_bytes':memory.private if have_memory else None}
    finally:api.CloseHandle(handle)


class OwnedProcessSampler:
    def __init__(self,root_pid=None):
        self.root=root_pid or os.getpid();self.at=0;self.cached=None;self.previous={}

    def view(self):
        now=time.monotonic()
        if self.cached and now-self.at<10:return self.cached
        if os.name!='nt':return {'available':False,'scope':'owned_backend_descendants'}
        try:
            entries=inventory();usage={}
            def read(pid):
                if pid not in usage:usage[pid]=process_usage(pid)
                return usage[pid]
            owned={self.root} if self.root in entries else set()
            for pid,old in self.previous.items():
                if pid in entries and read(pid) and read(pid)['created_at']==old['created_at']:owned.add(pid)
            changed=True
            while changed:
                changed=False
                for pid,row in entries.items():
                    parent=row['parent_pid']
                    if parent in owned and pid not in owned:
                        child_usage=read(pid);parent_usage=read(parent)
                        if child_usage and parent_usage and child_usage['created_at']>=parent_usage['created_at']:
                            owned.add(pid);changed=True
            rows=[];delta=0
            for pid in sorted(owned):
                value=read(pid)
                if not value:continue
                row={**entries[pid],**value}
                old=self.previous.get(pid)
                if old and old['created_at']==value['created_at']:delta+=max(0,value['cpu_seconds']-old['cpu_seconds'])
                elif value['created_at']>=time.time()-(now-self.at):delta+=value['cpu_seconds']
                name=row['name'].lower()
                row['kind']='python' if pid==self.root or name.startswith('python') else 'node' if name=='node.exe' else 'chrome' if name in {'chrome.exe','msedge.exe'} else 'other'
                rows.append(row)
            cpu=100*delta/(now-self.at)/max(1,os.cpu_count() or 1) if self.at else None
            self.previous={r['pid']:r for r in rows}
            self.cached={'available':True,'scope':'owned_backend_descendants','at':time.time(),'sample_interval_seconds':10,
                'root_pid':self.root,'process_count':len(rows),'thread_count':sum(r['threads'] for r in rows),
                'counts':{kind:sum(r['kind']==kind for r in rows) for kind in ['python','node','chrome','other']},
                'working_bytes':sum(r['working_bytes'] or 0 for r in rows),'private_bytes':sum(r['private_bytes'] or 0 for r in rows),
                'cpu_percent':round(cpu,2) if cpu is not None else None,'processes':rows,
                'ui_browser_included':False,'note':'Default-browser monitor pages may run outside this process tree.'}
            self.at=now
        except OSError:
            self.cached={'available':False,'scope':'owned_backend_descendants','reason':'process_snapshot_unavailable'}
            self.at=now
        return self.cached
