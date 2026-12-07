"""Windows Job Object that guarantees terminal child processes never outlive the application.

Every process started for a terminal (cmd.exe, powershell.exe, ssh.exe …) is assigned to one job
created with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``. Processes they start themselves join the job
automatically. When the application exits — normally *or by crashing* — Windows closes the job
handle and terminates everything still inside it, so no orphaned shells or ssh sessions remain.

Only terminal processes are assigned. Programs the user opens through the app (Explorer, an editor
for known_hosts …) are deliberately left outside the job so they keep running.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

log = logging.getLogger(__name__)

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount",
                                                  "OtherOperationCount", "ReadTransferCount",
                                                  "WriteTransferCount", "OtherTransferCount")]


class _BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BASIC_LIMIT), ("IoInfo", _IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateJobObject.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    return k


class ProcessJob:
    """A kill-on-close job. On non-Windows platforms it is a harmless no-op."""

    def __init__(self) -> None:
        self._handle = None
        if sys.platform != "win32":
            return
        k = _kernel32()
        handle = k.CreateJobObjectW(None, None)
        if not handle:
            log.warning("CreateJobObject failed (%s); orphan protection disabled", ctypes.get_last_error())
            return
        info = _EXTENDED_LIMIT()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(handle, JobObjectExtendedLimitInformation,
                                         ctypes.byref(info), ctypes.sizeof(info)):
            log.warning("SetInformationJobObject failed (%s)", ctypes.get_last_error())
            k.CloseHandle(handle)
            return
        self._handle = handle

    @property
    def active(self) -> bool:
        return self._handle is not None

    def assign(self, pid: int | None) -> bool:
        """Put process ``pid`` (and its future children) in the job. Returns True on success."""
        if not self._handle or not pid:
            return False
        k = _kernel32()
        proc = k.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, False,
                             int(pid))
        if not proc:
            log.debug("OpenProcess(%s) failed: %s", pid, ctypes.get_last_error())
            return False
        try:
            ok = bool(k.AssignProcessToJobObject(self._handle, proc))
            if not ok:
                log.debug("AssignProcessToJobObject(%s) failed: %s", pid, ctypes.get_last_error())
            return ok
        finally:
            k.CloseHandle(proc)

    def close(self) -> None:
        """Terminate every process still in the job and release it."""
        if self._handle:
            k = _kernel32()
            k.TerminateJobObject(self._handle, 1)
            k.CloseHandle(self._handle)
            self._handle = None


_session_job: ProcessJob | None = None


def session_job() -> ProcessJob:
    """The application-wide job for terminal processes (created on first use, closed at exit)."""
    global _session_job
    if _session_job is None:
        _session_job = ProcessJob()
    return _session_job
