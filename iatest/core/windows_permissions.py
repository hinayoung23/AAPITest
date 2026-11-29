"""Current-process-user-only Windows ACLs without per-write shell processes."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path


def api():
    if os.name != 'nt': raise OSError('Windows ACLs require Windows')
    kernel = ctypes.WinDLL('kernel32',use_last_error=True)
    security = ctypes.WinDLL('advapi32',use_last_error=True)
    signatures = {
        'GetCurrentProcess':(kernel,[],wintypes.HANDLE),
        'CloseHandle':(kernel,[wintypes.HANDLE],wintypes.BOOL),
        'LocalFree':(kernel,[ctypes.c_void_p],ctypes.c_void_p),
        'OpenProcessToken':(security,[wintypes.HANDLE,wintypes.DWORD,ctypes.POINTER(wintypes.HANDLE)],wintypes.BOOL),
        'GetTokenInformation':(security,[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(wintypes.DWORD)],wintypes.BOOL),
        'ConvertSidToStringSidW':(security,[ctypes.c_void_p,ctypes.POINTER(wintypes.LPWSTR)],wintypes.BOOL),
        'ConvertStringSecurityDescriptorToSecurityDescriptorW':(security,[wintypes.LPCWSTR,wintypes.DWORD,ctypes.POINTER(ctypes.c_void_p),ctypes.c_void_p],wintypes.BOOL),
        'GetSecurityDescriptorDacl':(security,[ctypes.c_void_p,ctypes.POINTER(wintypes.BOOL),ctypes.POINTER(ctypes.c_void_p),ctypes.POINTER(wintypes.BOOL)],wintypes.BOOL),
        'SetNamedSecurityInfoW':(security,[wintypes.LPWSTR,ctypes.c_int,wintypes.DWORD,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p],wintypes.DWORD),
    }
    for name,(library,args,result) in signatures.items():
        fn = getattr(library,name); fn.argtypes=args; fn.restype=result
    return kernel,security


def current_user_sid(kernel,security):
    token = wintypes.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(),0x8,ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        needed = wintypes.DWORD()
        security.GetTokenInformation(token,1,None,0,ctypes.byref(needed))
        if ctypes.get_last_error()!=122 or not ctypes.sizeof(ctypes.c_void_p)<=needed.value<=65536:
            raise PermissionError('Unable to size the current Windows user token')
        buffer = ctypes.create_string_buffer(needed.value)
        if not security.GetTokenInformation(token,1,buffer,needed,ctypes.byref(needed)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.c_void_p.from_buffer(buffer).value
        text = wintypes.LPWSTR()
        if not security.ConvertSidToStringSidW(sid,ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(ctypes.cast(text,ctypes.c_void_p))
    finally:
        kernel.CloseHandle(token)


def private_permissions(path: Path):
    kernel,security = api()
    sid = current_user_sid(kernel,security)
    descriptor = ctypes.c_void_p()
    inheritance = 'OICI' if path.is_dir() else ''
    sddl = f'D:P(A;{inheritance};FA;;;{sid})'
    if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl,1,ctypes.byref(descriptor),None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        present,defaulted,dacl = wintypes.BOOL(),wintypes.BOOL(),ctypes.c_void_p()
        if not security.GetSecurityDescriptorDacl(descriptor,ctypes.byref(present),ctypes.byref(dacl),ctypes.byref(defaulted)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not present or not dacl: raise PermissionError('Private Windows DACL is missing')
        error = security.SetNamedSecurityInfoW(str(path),1,0x80000004,None,None,dacl,None)
        if error: raise ctypes.WinError(error)
    finally:
        kernel.LocalFree(descriptor)
