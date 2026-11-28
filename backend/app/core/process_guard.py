"""Keep packaged child processes inside a Windows job that dies with this process."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Any

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class ProcessGuard:
    """Assign children to one job object; closing it terminates any survivor.

    The OS closes this handle when the owning process dies, including a forced
    kill, so packaged sidecars cannot outlive the application.
    """

    def __init__(self) -> None:
        self._job: Any = None
        self.last_result = "idle"

    def _create(self) -> Any:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return None
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = kernel32.SetInformationJobObject(
                wintypes.HANDLE(handle), _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits), ctypes.sizeof(limits),
            )
            if not ok:
                kernel32.CloseHandle(wintypes.HANDLE(handle))
                return None
            return wintypes.HANDLE(handle)
        except (OSError, AttributeError, ValueError):
            return None

    def assign(self, proc: Any) -> str:
        if os.name != "nt":
            self.last_result = "non_windows"
            return self.last_result
        if self._job is None:
            self._job = self._create()
        if self._job is None:
            self.last_result = "unavailable"
            return self.last_result
        raw = getattr(proc, "_handle", None)
        if raw is None:
            self.last_result = "unavailable"
            return self.last_result
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            ok = kernel32.AssignProcessToJobObject(self._job, wintypes.HANDLE(int(raw)))
        except (OSError, AttributeError, ValueError, TypeError):
            ok = False
        self.last_result = "job" if ok else "unavailable"
        return self.last_result

    def close(self) -> None:
        if self._job is None:
            return
        try:
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(self._job)
        except (OSError, AttributeError, ValueError):
            pass
        self._job = None
        self.last_result = "closed"
