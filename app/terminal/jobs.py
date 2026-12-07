"""Windows Job Object that keeps terminal *console* processes from outliving the application, while
letting windowed apps started from a terminal (VS Code, a browser, a photo viewer …) keep running.

Every process started for a terminal (cmd.exe, powershell.exe, ssh.exe …) is assigned to one job created
with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``. When the application exits — normally *or by crashing* —
Windows closes the job handle and terminates everything still inside it.

The job also has ``JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK``, so processes started *by* a shell are not put
in the job automatically. Instead, a small sweeper thread follows each shell's process tree:

* console programs (``ping``, ``python``, ``node``, ``ssh`` …) are assigned to the job, so they still die
  with the app — exactly as before;
* GUI-subsystem programs (``Code.exe``, ``chrome.exe``, ``mspaint.exe``, ``pythonw.exe`` …) and everything
  they start are left alone, so closing Termora no longer closes them.

A console program that starts and is killed within one sweep interval may be missed by the sweeper; it
is still attached to the terminal's pseudo console, which Windows tears down (closing its attached
programs) when the application goes away.

Programs the user opens through the app itself (Explorer, a file opened from SFTP …) are never in the job.
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from ctypes import wintypes

log = logging.getLogger(__name__)

JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x1000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x2
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

IMAGE_SUBSYSTEM_WINDOWS_GUI = 2
IMAGE_SUBSYSTEM_WINDOWS_CUI = 3

SWEEP_INTERVAL = 0.5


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


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


_k32 = None


def _kernel32():
    global _k32
    if _k32 is not None:
        return _k32
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k.IsProcessInJob.restype = wintypes.BOOL
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateJobObject.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k.Process32FirstW.restype = wintypes.BOOL
    k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    k.Process32NextW.restype = wintypes.BOOL
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                             ctypes.POINTER(wintypes.DWORD)]
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k.GetProcessTimes.restype = wintypes.BOOL
    _k32 = k
    return k


# -- process inspection ---------------------------------------------------------------------------------
def process_snapshot() -> dict[int, tuple[int, str]]:
    """{pid: (parent pid, exe name)} for every process (Toolhelp32)."""
    if sys.platform != "win32":
        return {}
    k = _kernel32()
    snap = k.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return {}
    out: dict[int, tuple[int, str]] = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = k.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
            ok = k.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k.CloseHandle(snap)
    return out


def _open(pid: int, access: int = PROCESS_QUERY_LIMITED_INFORMATION):
    return _kernel32().OpenProcess(access, False, int(pid)) if pid else None


def _creation_time(handle) -> int | None:
    k = _kernel32()
    times = [wintypes.FILETIME() for _ in range(4)]
    if not k.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
        return None
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def _image_path(handle) -> str | None:
    k = _kernel32()
    buf = ctypes.create_unicode_buffer(32768)
    size = wintypes.DWORD(len(buf))
    if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        return None
    return buf.value


_subsystem_cache: dict[str, int | None] = {}


def image_subsystem(path: str) -> int | None:
    """PE optional-header Subsystem of an executable (2 = Windows GUI, 3 = console), None if unreadable."""
    key = os.path.normcase(path)
    if key in _subsystem_cache:
        return _subsystem_cache[key]
    value = None
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        if head[:2] == b"MZ" and len(head) >= 0x40:
            pe = int.from_bytes(head[0x3C:0x40], "little")
            # "PE\0\0" + 20-byte COFF header, then the optional header; Subsystem is at +68 (PE32 and PE32+)
            off = pe + 4 + 20 + 68
            if head[pe:pe + 4] == b"PE\0\0" and off + 2 <= len(head):
                value = int.from_bytes(head[off:off + 2], "little")
    except OSError:
        value = None
    if len(_subsystem_cache) > 512:
        _subsystem_cache.clear()
    _subsystem_cache[key] = value
    return value


def process_is_gui(pid: int) -> bool | None:
    """True for a windowed (GUI-subsystem) program, False for a console one, None if unknown."""
    h = _open(pid)
    if not h:
        return None
    try:
        path = _image_path(h)
    finally:
        _kernel32().CloseHandle(h)
    if not path:
        return None
    sub = image_subsystem(path)
    if sub is None:
        return None
    return sub == IMAGE_SUBSYSTEM_WINDOWS_GUI


# -- the job --------------------------------------------------------------------------------------------
class ProcessJob:
    """A kill-on-close job plus a sweeper for console descendants. A harmless no-op off Windows.

    ``keep_gui_apps=False`` gives the strict behaviour: every descendant stays in the job.
    """

    def __init__(self, keep_gui_apps: bool = True) -> None:
        self._handle = None
        self.keep_gui_apps = keep_gui_apps
        self._lock = threading.Lock()
        # pid -> creation time, for processes we put in the job (roots and console descendants)
        self._tracked: dict[int, int] = {}
        self._released: dict[int, int] = {}       # GUI apps left outside the job (and their trees)
        self._sweeper: threading.Thread | None = None
        self._stop = threading.Event()
        if sys.platform != "win32":
            return
        k = _kernel32()
        handle = k.CreateJobObjectW(None, None)
        if not handle:
            log.warning("CreateJobObject failed (%s); orphan protection disabled", ctypes.get_last_error())
            return
        info = _EXTENDED_LIMIT()
        flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if keep_gui_apps:
            flags |= JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK
        info.BasicLimitInformation.LimitFlags = flags
        if not k.SetInformationJobObject(handle, JobObjectExtendedLimitInformation,
                                         ctypes.byref(info), ctypes.sizeof(info)):
            log.warning("SetInformationJobObject failed (%s)", ctypes.get_last_error())
            k.CloseHandle(handle)
            return
        self._handle = handle

    @property
    def active(self) -> bool:
        return self._handle is not None

    def _assign_handle(self, proc) -> bool:
        return bool(_kernel32().AssignProcessToJobObject(self._handle, proc))

    def contains(self, pid: int) -> bool:
        """Whether ``pid`` is currently in this job."""
        if not self._handle:
            return False
        h = _open(pid)
        if not h:
            return False
        try:
            result = wintypes.BOOL()
            ok = _kernel32().IsProcessInJob(h, self._handle, ctypes.byref(result))
            return bool(ok and result.value)
        finally:
            _kernel32().CloseHandle(h)

    def assign(self, pid: int | None) -> bool:
        """Put terminal process ``pid`` in the job and follow its descendants. Returns True on success."""
        if not self._handle or not pid:
            return False
        k = _kernel32()
        proc = k.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, False,
                             int(pid))
        if not proc:
            log.debug("OpenProcess(%s) failed: %s", pid, ctypes.get_last_error())
            return False
        try:
            ok = self._assign_handle(proc)
            if not ok:
                log.debug("AssignProcessToJobObject(%s) failed: %s", pid, ctypes.get_last_error())
                return False
            created = _creation_time(proc) or 0
        finally:
            k.CloseHandle(proc)
        if self.keep_gui_apps:
            with self._lock:
                self._tracked[int(pid)] = created
            self._ensure_sweeper()
        return True

    # -- sweeper ----------------------------------------------------------------------------------------
    def _ensure_sweeper(self) -> None:
        if self._sweeper is None or not self._sweeper.is_alive():
            self._stop.clear()
            self._sweeper = threading.Thread(target=self._sweep_loop, daemon=True, name="terminal-job-sweeper")
            self._sweeper.start()

    def _sweep_loop(self) -> None:
        while not self._stop.wait(SWEEP_INTERVAL):
            try:
                if not self.sweep():
                    return              # nothing left to follow; restarted by the next assign()
            except Exception as e:  # noqa: BLE001 - never let the sweeper kill the app
                log.debug("job sweep failed: %s", e)

    def sweep(self) -> bool:
        """One pass: adopt new console descendants, release GUI ones. Returns False when idle."""
        if not self._handle:
            return False
        snap = process_snapshot()
        with self._lock:
            tracked = {p: t for p, t in self._tracked.items() if p in snap}
            released = {p: t for p, t in self._released.items() if p in snap}
        k = _kernel32()
        changed = True
        while changed:                  # walk down generation by generation
            changed = False
            for pid, (ppid, _name) in snap.items():
                if pid in tracked or pid in released or ppid not in tracked or pid == ppid:
                    continue
                h = k.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION,
                                  False, pid)
                if not h:
                    continue            # gone, or not ours to touch (elevated)
                try:
                    created = _creation_time(h) or 0
                    if created < tracked[ppid]:
                        continue        # pid reuse: older than its supposed parent
                    path = _image_path(h)
                    gui = path is not None and image_subsystem(path) == IMAGE_SUBSYSTEM_WINDOWS_GUI
                    if gui:
                        released[pid] = created
                        log.info("Terminal started %s (pid %s); it keeps running after Termora closes",
                                 _name, pid)
                    elif self._assign_handle(h):
                        tracked[pid] = created
                    else:
                        released[pid] = created
                    changed = True
                finally:
                    k.CloseHandle(h)
        with self._lock:
            # keep entries added concurrently by assign()
            for pid, t in list(self._tracked.items()):
                if pid not in snap:
                    del self._tracked[pid]
            self._tracked.update(tracked)
            self._released = released
            return bool(self._tracked)

    def close(self) -> None:
        """Terminate every process still in the job and release it."""
        self._stop.set()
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
