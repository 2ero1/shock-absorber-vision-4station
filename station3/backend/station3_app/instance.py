from __future__ import annotations

import ctypes
import os


MUTEX_NAME = r"Local\Zhihui.Station3.OperatorPreview"
ERROR_ALREADY_EXISTS = 183


class InstanceGuard:
    """Coordinates the WPF and Python operator entry points on Windows."""

    def __init__(self) -> None:
        self._handle = None
        self._kernel32 = None

    def acquire(self) -> bool:
        if os.name != "nt":
            return True
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
        self._kernel32.CreateMutexW.restype = ctypes.c_void_p
        self._kernel32.ReleaseMutex.argtypes = (ctypes.c_void_p,)
        self._kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        ctypes.set_last_error(0)
        handle = self._kernel32.CreateMutexW(None, True, MUTEX_NAME)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            self._kernel32.CloseHandle(ctypes.c_void_p(handle))
            return False
        self._handle = ctypes.c_void_p(handle)
        return True

    def release(self) -> None:
        if self._handle is None or self._kernel32 is None:
            return
        self._kernel32.ReleaseMutex(self._handle)
        self._kernel32.CloseHandle(self._handle)
        self._handle = None
        self._kernel32 = None

    def __enter__(self) -> "InstanceGuard":
        if not self.acquire():
            raise RuntimeError("工位3软件已经运行")
        return self

    def __exit__(self, *_: object) -> None:
        self.release()
