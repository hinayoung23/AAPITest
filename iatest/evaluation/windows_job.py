"""Windows-owned process trees, including descendants whose parent has exited.

Use only the standard library. The launch guard is assigned before activation;
closing the controller's non-inheritable handle kills the owned tree on crash.
https://learn.microsoft.com/windows/win32/procthread/job-objects
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
import time


class BasicLimit(ctypes.Structure):
    _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                ('flags', wintypes.DWORD), ('min_working_set', ctypes.c_size_t),
                ('max_working_set', ctypes.c_size_t), ('active_limit', wintypes.DWORD),
                ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]


class IOCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ('read_ops','write_ops','other_ops','read_bytes','write_bytes','other_bytes')]


class ExtendedLimit(ctypes.Structure):
    _fields_ = [('basic', BasicLimit), ('io', IOCounters), ('process_memory', ctypes.c_size_t),
                ('job_memory', ctypes.c_size_t), ('peak_process_memory', ctypes.c_size_t), ('peak_job_memory', ctypes.c_size_t)]


class Accounting(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int64) for name in ('user_time','kernel_time','period_user','period_kernel')] + [
        (name, wintypes.DWORD) for name in ('page_faults','total','active','terminated')]


def api():
    if os.name != 'nt': raise OSError('Windows Job Objects require Windows')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    signatures = {
        'CreateJobObjectW': ([ctypes.c_void_p,wintypes.LPCWSTR],wintypes.HANDLE),
        'OpenJobObjectW': ([wintypes.DWORD,wintypes.BOOL,wintypes.LPCWSTR],wintypes.HANDLE),
        'SetInformationJobObject': ([wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD],wintypes.BOOL),
        'QueryInformationJobObject': ([wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.c_void_p],wintypes.BOOL),
        'AssignProcessToJobObject': ([wintypes.HANDLE,wintypes.HANDLE],wintypes.BOOL),
        'TerminateJobObject': ([wintypes.HANDLE,wintypes.UINT],wintypes.BOOL),
        'CloseHandle': ([wintypes.HANDLE],wintypes.BOOL),
        'OpenProcess': ([wintypes.DWORD,wintypes.BOOL,wintypes.DWORD],wintypes.HANDLE),
        'GetProcessTimes': ([wintypes.HANDLE,*([ctypes.POINTER(wintypes.FILETIME)]*4)],wintypes.BOOL),
    }
    for name,(args,result) in signatures.items():
        function = getattr(kernel,name); function.argtypes = args; function.restype = result
    return kernel


def process_stamp(pid):
    """Read kernel creation time without spawning a shell or trusting a reused PID."""
    kernel = api()
    handle = kernel.OpenProcess(0x1000,False,int(pid))  # QUERY_LIMITED_INFORMATION
    if not handle:
        error = ctypes.get_last_error()
        if error == 87: return None  # No such PID; access denial is not absence.
        raise ctypes.WinError(error)
    try:
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle,*map(ctypes.byref,(created,exited,kernel_time,user_time))):
            raise ctypes.WinError(ctypes.get_last_error())
        if exited.dwHighDateTime or exited.dwLowDateTime: return None
        return 'win32-filetime:'+str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


def job_name(launch_id):
    if not isinstance(launch_id,str) or not re.fullmatch('[a-f0-9]{32}',launch_id):
        raise ValueError('Invalid Windows launch identity')
    return 'Local\\iatest-evaluation-'+launch_id


class WindowsJob:
    def __init__(self, kernel, handle, name):
        self.kernel, self.handle, self.name = kernel, handle, name

    @classmethod
    def create(cls, launch_id):
        kernel = api(); name = job_name(launch_id)
        ctypes.set_last_error(0)
        handle = kernel.CreateJobObjectW(None,name)
        if not handle: raise ctypes.WinError(ctypes.get_last_error())
        job = cls(kernel,handle,name)
        try:
            if ctypes.get_last_error() == 183:
                raise OSError('Windows launch job already exists')
            limits = ExtendedLimit(); limits.basic.flags = 0x2000  # KILL_ON_JOB_CLOSE, no breakaway
            if not kernel.SetInformationJobObject(handle,9,ctypes.byref(limits),ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            return job
        except BaseException:
            job.close()
            raise

    @classmethod
    def open(cls, name, launch_id, *, cancel=False):
        if name != job_name(launch_id): raise ValueError('Windows job identity differs from its recorded launch')
        kernel = api()
        handle = kernel.OpenJobObjectW(0x4 | (0x8 if cancel else 0),False,name)
        if not handle:
            error = ctypes.get_last_error()
            if error == 2: return None
            raise ctypes.WinError(error)
        return cls(kernel,handle,name)

    def assign(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle,int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def active(self):
        counts = Accounting()
        if not self.kernel.QueryInformationJobObject(self.handle,1,ctypes.byref(counts),ctypes.sizeof(counts),None):
            raise ctypes.WinError(ctypes.get_last_error())
        return counts.active

    def terminate(self, *, timeout=5):
        if not self.kernel.TerminateJobObject(self.handle,1): raise ctypes.WinError(ctypes.get_last_error())
        deadline = time.monotonic()+timeout
        while self.active():
            if time.monotonic() >= deadline: return False
            time.sleep(.02)
        return True

    def close(self):
        if self.handle:
            if not self.kernel.CloseHandle(self.handle): raise ctypes.WinError(ctypes.get_last_error())
            self.handle = None
