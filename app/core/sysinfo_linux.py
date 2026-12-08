"""Linux counterpart of the Windows performance counters in :mod:`app.core.sysinfo`.

Everything comes from ``/proc`` and ``/sys`` (read-only, no extra packages). The parsers take plain text so
they can be tested on any platform; :class:`ProcStats` keeps the previous readings and turns them into rates.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path

# Whole disks only (partitions would count the same I/O twice).
_DISK = re.compile(r"^(sd[a-z]+|hd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")
_VIRTUAL_IF = re.compile(r"^(lo|docker|veth|br-|virbr|vmnet|vboxnet|tun|tap|wg|tailscale|zt|kube|cni|flannel|"
                         r"cali|lxc|lxd|podman|dummy|bond|sit|ip6tnl|gre|ifb)", re.I)
SECTOR = 512


def parse_cpu_times(stat_text: str) -> tuple[int, int] | None:
    """(busy, total) jiffies from the first ``cpu`` line of /proc/stat."""
    for line in stat_text.splitlines():
        if line.startswith("cpu "):
            v = [int(x) for x in line.split()[1:]]
            idle = v[3] + (v[4] if len(v) > 4 else 0)            # idle + iowait
            total = sum(v[:8])                                    # guest time is already in user/nice
            return total - idle, total
    return None


def parse_meminfo(text: str) -> tuple[int, int]:
    """(total, used) bytes. "Used" is total - MemAvailable, like ``free`` and GNOME System Monitor."""
    vals: dict[str, int] = {}
    for line in text.splitlines():
        k, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            vals[k.strip()] = int(parts[0]) * 1024
    total = vals.get("MemTotal", 0)
    avail = vals.get("MemAvailable", vals.get("MemFree", 0) + vals.get("Cached", 0))
    return total, max(0, total - avail)


def parse_cpu_model(cpuinfo_text: str) -> str:
    for key in ("model name", "Hardware", "Processor", "cpu model"):
        m = re.search(rf"^{key}\s*:\s*(.+)$", cpuinfo_text, re.M)
        if m and m.group(1).strip():
            return re.sub(r"\s+", " ", m.group(1)).strip()
    return "Processor"


def parse_cpu_mhz(cpuinfo_text: str) -> float | None:
    mhz = [float(x) for x in re.findall(r"^cpu MHz\s*:\s*([\d.]+)", cpuinfo_text, re.M)]
    return sum(mhz) / len(mhz) if mhz else None


def parse_diskstats(text: str) -> dict[str, tuple[int, int, int]]:
    """{disk: (sectors read, sectors written, ms spent doing I/O)} for whole physical disks."""
    out: dict[str, tuple[int, int, int]] = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 13 and _DISK.match(f[2]):
            out[f[2]] = (int(f[5]), int(f[9]), int(f[12]))
    return out


def parse_net_dev(text: str) -> dict[str, tuple[int, int]]:
    """{interface: (bytes received, bytes sent)}, skipping loopback, VPN, container and VM interfaces."""
    out: dict[str, tuple[int, int]] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, _, rest = line.partition(":")
        name = name.strip()
        f = rest.split()
        if len(f) >= 9 and not _VIRTUAL_IF.match(name):
            out[name] = (int(f[0]), int(f[8]))
    return out


def is_wireless(iface: str, sys_class_net: Path = Path("/sys/class/net")) -> bool:
    return (sys_class_net / iface / "wireless").exists() or iface.startswith(("wl", "wlan", "ath", "ra"))


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def count_processes(proc: str = "/proc") -> int | None:
    try:
        return sum(1 for n in os.listdir(proc) if n.isdigit())
    except OSError:
        return None


class ProcStats:
    """Turns successive /proc readings into the same numbers the Windows sampler reports."""

    def __init__(self) -> None:
        self.cpu_name = parse_cpu_model(_read("/proc/cpuinfo"))
        self._prev: dict | None = None
        self._read_all()

    def _read_all(self) -> dict:
        snap = {
            "t": time.monotonic(),
            "cpu": parse_cpu_times(_read("/proc/stat")),
            "disk": parse_diskstats(_read("/proc/diskstats")),
            "net": parse_net_dev(_read("/proc/net/dev")),
        }
        prev, self._prev = self._prev, snap
        return {"prev": prev, "now": snap}

    def fill(self, s) -> None:
        """Fill a :class:`app.core.sysinfo.Sample` in place."""
        pair = self._read_all()
        prev, now = pair["prev"], pair["now"]
        dt = max(1e-3, now["t"] - prev["t"]) if prev else 0.0
        if prev and prev["cpu"] and now["cpu"]:
            busy = now["cpu"][0] - prev["cpu"][0]
            total = now["cpu"][1] - prev["cpu"][1]
            if total > 0:
                s.cpu = max(0.0, min(100.0, 100.0 * busy / total))
        mhz = parse_cpu_mhz(_read("/proc/cpuinfo"))
        if mhz:
            s.cpu_ghz = mhz / 1000
        s.mem_total, s.mem_used = parse_meminfo(_read("/proc/meminfo"))
        if prev and dt:
            reads = writes = 0
            busiest = 0.0
            for disk, (r, w, ms) in now["disk"].items():
                if disk in prev["disk"]:
                    pr, pw, pms = prev["disk"][disk]
                    reads += max(0, r - pr)
                    writes += max(0, w - pw)
                    busiest = max(busiest, (ms - pms) / (dt * 1000) * 100)
            if now["disk"]:
                s.disk_read = reads * SECTOR / dt
                s.disk_write = writes * SECTOR / dt
                s.disk_active = max(0.0, min(100.0, busiest))
            rx_tot = tx_tot = 0
            rates: dict[str, int] = {}
            for iface, (rx, tx) in now["net"].items():
                if iface in prev["net"]:
                    prx, ptx = prev["net"][iface]
                    drx, dtx = max(0, rx - prx), max(0, tx - ptx)
                    rx_tot += drx
                    tx_tot += dtx
                    rates[iface] = drx + dtx
            if now["net"]:
                s.net_rx, s.net_tx = rx_tot / dt, tx_tot / dt
                wifi = [n for n in now["net"] if is_wireless(n)]
                pick = wifi[0] if wifi else max(rates or {n: 0 for n in now["net"]}, key=lambda n: rates.get(n, 0))
                s.net_kind = "Wi-Fi" if wifi else "Ethernet"
                s.net_name = pick
        s.processes = count_processes()
        up = _read("/proc/uptime").split()
        if up:
            try:
                s.uptime = float(up[0])
            except ValueError:
                pass
