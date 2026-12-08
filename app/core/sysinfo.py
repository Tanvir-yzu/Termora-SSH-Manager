"""Live data about this PC for the home dashboard (like Task Manager's Performance tab).

Standard library + Windows APIs only (no psutil):

* CPU usage and speed, disk activity, network throughput and GPU engine load come from Windows
  performance counters (PDH) — the same source Task Manager uses.
* Memory from ``GlobalMemoryStatusEx``; C: capacity from ``shutil.disk_usage``; uptime from
  ``GetTickCount64``; names from the registry.
* NVIDIA GPUs additionally through ``nvidia-smi`` (usage, temperature, video memory), if installed.

On Linux the same numbers come from ``/proc`` instead (see :mod:`app.core.sysinfo_linux`).

Everything is read-only. ``SystemSampler.sample()`` blocks briefly; call it from a worker thread.
"""
from __future__ import annotations

import ctypes
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

PDH_FMT_DOUBLE = 0x00000200
PDH_FMT_NOCAP100 = 0x00008000
PDH_MORE_DATA = 0x800007D2
_VIRTUAL_NIC = re.compile(r"tun|tap|vpn|virtual|hyper-v|vmware|vbox|wsl|docker|wintun|wireguard|tailscale|"
                          r"zerotier|karing|clash|loopback|isatap|teredo|6to4|kernel debug|bluetooth|wan miniport|"
                          r"pseudo", re.I)
_WIFI_NIC = re.compile(r"wi-?fi|wireless|wlan|802\.11", re.I)


class _FMT_VALUE(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("_pad", wintypes.DWORD), ("doubleValue", ctypes.c_double)]


class _FMT_ITEM(ctypes.Structure):
    _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", _FMT_VALUE)]


class _MEMSTATUS(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


@dataclass
class GpuInfo:
    name: str
    util: float | None = None
    temp: float | None = None
    mem_used_mb: float | None = None
    mem_total_mb: float | None = None


@dataclass
class Sample:
    ts: float
    cpu: float | None = None
    cpu_ghz: float | None = None
    mem_used: int = 0
    mem_total: int = 0
    disk_active: float | None = None
    disk_read: float | None = None          # bytes/s
    disk_write: float | None = None
    disk_free: int = 0
    disk_total: int = 0
    net_name: str = "Network"
    net_kind: str = "Ethernet"
    net_rx: float | None = None             # bytes/s
    net_tx: float | None = None
    processes: int | None = None
    uptime: float = 0.0
    gpus: list[GpuInfo] = field(default_factory=list)

    @property
    def mem_percent(self) -> float | None:
        return 100.0 * self.mem_used / self.mem_total if self.mem_total else None


def _reg_value(path: str, name: str) -> str | int | None:
    if sys.platform != "win32":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def cpu_name() -> str:
    v = _reg_value(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString")
    return re.sub(r"\s+", " ", str(v)).strip() if v else (os.environ.get("PROCESSOR_IDENTIFIER") or "Processor")


def cpu_base_mhz() -> int:
    v = _reg_value(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "~MHz")
    return int(v) if isinstance(v, int) else 0


def gpu_names() -> list[str]:
    """Display adapter names from the registry (e.g. 'Intel(R) UHD Graphics')."""
    if sys.platform != "win32":
        return []
    import winreg
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    out: list[str] = []
    for i in range(16):
        v = _reg_value(base + f"\\{i:04d}", "DriverDesc")
        if v and "basic" not in str(v).lower() and str(v) not in out:
            out.append(str(v))
    return out


def fmt_rate(bps: float | None) -> str:
    """Bytes/s as Task Manager-style bits/s ("96.0 Kbps")."""
    if bps is None:
        return "—"
    bits = bps * 8
    for unit in ("bps", "Kbps", "Mbps", "Gbps"):
        if bits < 1000 or unit == "Gbps":
            return f"{bits:.0f} {unit}" if unit == "bps" else f"{bits:.1f} {unit}"
        bits /= 1000
    return f"{bits:.1f} Gbps"


def fmt_bytes_rate(bps: float | None) -> str:
    if bps is None:
        return "—"
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if bps < 1024 or unit == "GB/s":
            return f"{bps:.0f} {unit}" if unit == "B/s" else f"{bps:.1f} {unit}"
        bps /= 1024
    return f"{bps:.1f} GB/s"


def fmt_uptime(seconds: float) -> str:
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{d}:{h:02d}:{m:02d}:{s:02d}"


class _Pdh:
    """Minimal PDH wrapper: one query with named single and wildcard counters."""

    def __init__(self) -> None:
        self.ok = False
        self.single: dict[str, ctypes.c_void_p] = {}
        self.multi: dict[str, ctypes.c_void_p] = {}
        if sys.platform != "win32":
            return
        try:
            self.pdh = ctypes.WinDLL("pdh")
        except OSError:
            return
        p = self.pdh
        p.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        p.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_size_t,
                                            ctypes.POINTER(ctypes.c_void_p)]
        p.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        p.PdhGetFormattedCounterValue.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                                  ctypes.POINTER(_FMT_VALUE)]
        p.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                                   ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        p.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        for fn in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterValue",
                   "PdhGetFormattedCounterArrayW", "PdhCloseQuery"):
            getattr(p, fn).restype = wintypes.DWORD
        self.query = ctypes.c_void_p()
        self.ok = p.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) == 0

    def add(self, key: str, path: str, multi: bool = False) -> bool:
        if not self.ok:
            return False
        h = ctypes.c_void_p()
        if self.pdh.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(h)) != 0:
            return False
        (self.multi if multi else self.single)[key] = h
        return True

    def collect(self) -> None:
        if self.ok:
            self.pdh.PdhCollectQueryData(self.query)

    def value(self, key: str) -> float | None:
        h = self.single.get(key)
        if h is None:
            return None
        v = _FMT_VALUE()
        if self.pdh.PdhGetFormattedCounterValue(h, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100, None, ctypes.byref(v)) != 0:
            return None
        return v.doubleValue if v.CStatus in (0, 1) else None

    def values(self, key: str) -> dict[str, float]:
        h = self.multi.get(key)
        if h is None:
            return {}
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        r = self.pdh.PdhGetFormattedCounterArrayW(h, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100, ctypes.byref(size),
                                                  ctypes.byref(count), None)
        if r != PDH_MORE_DATA or not size.value:
            return {}
        buf = (ctypes.c_byte * size.value)()
        if self.pdh.PdhGetFormattedCounterArrayW(h, PDH_FMT_DOUBLE | PDH_FMT_NOCAP100, ctypes.byref(size),
                                                 ctypes.byref(count), buf) != 0:
            return {}
        items = ctypes.cast(buf, ctypes.POINTER(_FMT_ITEM))
        out: dict[str, float] = {}
        for i in range(count.value):
            it = items[i]
            if it.FmtValue.CStatus in (0, 1) and it.szName:
                out[it.szName] = out.get(it.szName, 0.0) + it.FmtValue.doubleValue
        return out

    def close(self) -> None:
        if self.ok:
            self.pdh.PdhCloseQuery(self.query)
            self.ok = False


class SystemSampler:
    """Keeps a PDH query open; each ``sample()`` returns rates since the previous call."""

    def __init__(self, nvidia_smi: str | None = None) -> None:
        self._lock = threading.Lock()
        self.pdh = _Pdh()
        self.linux = None
        if sys.platform.startswith("linux"):
            from app.core.sysinfo_linux import ProcStats
            self.linux = ProcStats()
        self.cpu_name = self.linux.cpu_name if self.linux else cpu_name()
        self.base_mhz = cpu_base_mhz()
        self.host = socket.gethostname()
        self.gpu_registry_names = gpu_names()
        self.nvidia_smi = nvidia_smi if nvidia_smi is not None else self._find_nvidia_smi()
        if not (self.pdh.add("cpu", r"\Processor Information(_Total)\% Processor Utility")
                or self.pdh.add("cpu", r"\Processor(_Total)\% Processor Time")):
            log.debug("CPU counter unavailable")
        self.pdh.add("perf", r"\Processor Information(_Total)\% Processor Performance")
        self.pdh.add("disk_idle", r"\PhysicalDisk(_Total)\% Idle Time")
        self.pdh.add("disk_read", r"\PhysicalDisk(_Total)\Disk Read Bytes/sec")
        self.pdh.add("disk_write", r"\PhysicalDisk(_Total)\Disk Write Bytes/sec")
        self.pdh.add("procs", r"\System\Processes")
        self.pdh.add("net_rx", r"\Network Interface(*)\Bytes Received/sec", multi=True)
        self.pdh.add("net_tx", r"\Network Interface(*)\Bytes Sent/sec", multi=True)
        self.pdh.add("gpu", r"\GPU Engine(*engtype_3D)\Utilization Percentage", multi=True)
        self.pdh.collect()                    # rate counters need two collections
        self._primed = time.monotonic()

    @staticmethod
    def _find_nvidia_smi() -> str | None:
        exe = shutil.which("nvidia-smi")
        if exe:
            return exe
        cand = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        return cand if os.path.isfile(cand) else None

    def _nvidia(self) -> list[GpuInfo]:
        if not self.nvidia_smi:
            return []
        try:
            r = subprocess.run([self.nvidia_smi, "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,"
                                                 "memory.total", "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=5,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            return []
        out = []
        for line in r.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5:
                continue

            def num(s: str) -> float | None:
                try:
                    return float(s)
                except ValueError:
                    return None
            out.append(GpuInfo(parts[0], num(parts[1]), num(parts[2]), num(parts[3]), num(parts[4])))
        return out

    def sample(self) -> Sample:
        with self._lock:
            wait = 0.25 - (time.monotonic() - self._primed)
            if wait > 0:
                time.sleep(wait)
            self.pdh.collect()
            s = Sample(ts=time.time())
            if self.linux is not None:
                self.linux.fill(s)
                s.gpus = self._nvidia()
                self._primed = time.monotonic()
            else:
                cpu = self.pdh.value("cpu")
                s.cpu = None if cpu is None else max(0.0, min(100.0, cpu))
                perf = self.pdh.value("perf")
                if perf and self.base_mhz:
                    s.cpu_ghz = self.base_mhz * perf / 100 / 1000
                idle = self.pdh.value("disk_idle")
                s.disk_active = None if idle is None else max(0.0, min(100.0, 100.0 - idle))
                s.disk_read = self.pdh.value("disk_read")
                s.disk_write = self.pdh.value("disk_write")
                procs = self.pdh.value("procs")
                s.processes = int(procs) if procs is not None else None

                rx, tx = self.pdh.values("net_rx"), self.pdh.values("net_tx")
                real = [n for n in set(rx) | set(tx) if not _VIRTUAL_NIC.search(n)]
                if real:
                    s.net_rx = sum(rx.get(n, 0.0) for n in real)
                    s.net_tx = sum(tx.get(n, 0.0) for n in real)
                    busiest = max(real, key=lambda n: rx.get(n, 0.0) + tx.get(n, 0.0))
                    wifi = [n for n in real if _WIFI_NIC.search(n)]
                    s.net_kind = "Wi-Fi" if wifi else "Ethernet"
                    s.net_name = (wifi[0] if wifi else busiest).replace("[", "(").replace("]", ")")

                s.gpus = self._nvidia()
                if not s.gpus:
                    engines = self.pdh.values("gpu")
                    per_adapter: dict[str, float] = {}
                    for name, v in engines.items():
                        m = re.search(r"luid_0x[0-9a-f]+_0x[0-9a-f]+_phys_\d+", name, re.I)
                        key = m.group(0) if m else "gpu"
                        per_adapter[key] = per_adapter.get(key, 0.0) + v
                    if per_adapter or self.gpu_registry_names:
                        util = max(per_adapter.values()) if per_adapter else None
                        s.gpus = [GpuInfo(self.gpu_registry_names[0] if self.gpu_registry_names else "GPU",
                                          None if util is None else min(100.0, util))]
                self._primed = time.monotonic()

        if sys.platform == "win32":
            m = _MEMSTATUS()
            m.dwLength = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                s.mem_total = int(m.ullTotalPhys)
                s.mem_used = int(m.ullTotalPhys - m.ullAvailPhys)
            k32 = ctypes.windll.kernel32
            k32.GetTickCount64.restype = ctypes.c_ulonglong
            s.uptime = k32.GetTickCount64() / 1000.0
        try:
            root = os.environ.get("SystemDrive", "C:") + "\\" if sys.platform == "win32" else "/"
            du = shutil.disk_usage(root)
            s.disk_total, s.disk_free = du.total, du.free
        except OSError:
            pass
        return s

    def close(self) -> None:
        self.pdh.close()
