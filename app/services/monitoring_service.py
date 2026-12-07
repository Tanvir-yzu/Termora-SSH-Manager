"""Remote Linux server monitoring over SSH using a fixed, read-only probe.

The probe only *reads* /proc and runs ``df``; it never modifies the server.
It is a constant string (no user input), executed through ``sh -c`` so it
works regardless of the user's login shell (bash, zsh, fish ...).
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from dataclasses import dataclass
from datetime import datetime

from app.core.errors import AppError, SSHError
from app.models.models import MonitoringSnapshot, Server
from app.services.ssh_service import SSHService

log = logging.getLogger(__name__)

_SCRIPT = (
    "echo __OSM_STAT1__; head -n 1 /proc/stat; sleep 1; "
    "echo __OSM_STAT2__; head -n 1 /proc/stat; "
    "echo __OSM_MEMINFO__; cat /proc/meminfo; "
    "echo __OSM_DF__; env LC_ALL=C df -kP 2>/dev/null; "
    "echo __OSM_LOADAVG__; cat /proc/loadavg; "
    "echo __OSM_UPTIME__; cat /proc/uptime; "
    "echo __OSM_NETDEV__; cat /proc/net/dev; "
    "echo __OSM_NPROC__; (nproc 2>/dev/null || grep -c ^processor /proc/cpuinfo); "
    "echo __OSM_HOST__; (hostname 2>/dev/null || cat /proc/sys/kernel/hostname); "
    "echo __OSM_END__"
)
MONITOR_COMMAND = f"sh -c '{_SCRIPT}'"
assert "'" not in _SCRIPT, "probe script must not contain single quotes"

_PSEUDO_FS = {"tmpfs", "devtmpfs", "udev", "overlay", "squashfs", "none", "shm", "efivarfs", "cgroup",
              "proc", "sysfs", "devfs", "run"}


def split_sections(output: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for raw in output.splitlines():
        line = raw.rstrip("\r")
        s = line.strip()
        if s.startswith("__OSM_") and s.endswith("__"):
            current = s.strip("_").removeprefix("OSM_")
            sections[current] = []
            continue
        if current:
            sections[current].append(line)
    return sections


def parse_cpu_line(line: str) -> tuple[int, int]:
    """Return (idle, total) jiffies from the aggregate ``cpu`` line of /proc/stat."""
    parts = line.split()
    if not parts or parts[0] != "cpu":
        raise ValueError("not a cpu line")
    values = [int(v) for v in parts[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)  # idle + iowait
    total = sum(values[:8])  # exclude guest columns (already counted in user)
    return idle, total


def cpu_percent(line1: str, line2: str) -> float:
    i1, t1 = parse_cpu_line(line1)
    i2, t2 = parse_cpu_line(line2)
    dt = t2 - t1
    if dt <= 0:
        return 0.0
    return max(0.0, min(100.0, (1 - (i2 - i1) / dt) * 100))


def parse_meminfo(lines: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in lines:
        if ":" not in line:
            continue
        key, _, rest = line.partition(":")
        try:
            out[key.strip()] = int(rest.split()[0])
        except (ValueError, IndexError):
            continue
    return out


def parse_df(lines: list[str]) -> list[dict]:
    mounts = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 6:
            continue
        fs, total, used, avail, cap = parts[:5]
        mount = " ".join(parts[5:])
        if fs in _PSEUDO_FS or fs.split("/")[-1] in _PSEUDO_FS or mount.startswith(("/dev", "/proc", "/sys", "/run", "/snap")):
            continue
        try:
            mounts.append({"fs": fs, "total_kb": int(total), "used_kb": int(used), "avail_kb": int(avail),
                           "percent": float(cap.rstrip("%")), "mount": mount})
        except ValueError:
            continue
    return mounts


def parse_netdev(lines: list[str]) -> tuple[int, int]:
    rx = tx = 0
    for line in lines:
        if ":" not in line:
            continue
        iface, _, data = line.partition(":")
        iface = iface.strip()
        if iface == "lo" or iface.startswith(("docker", "veth", "br-", "virbr")):
            continue
        fields = data.split()
        if len(fields) >= 9:
            try:
                rx += int(fields[0])
                tx += int(fields[8])
            except ValueError:
                continue
    return rx, tx


def parse_probe(output: str, server_id: int, previous: MonitoringSnapshot | None = None,
                now: datetime | None = None) -> MonitoringSnapshot:
    sec = split_sections(output)
    if "END" not in sec:
        raise AppError("Monitoring output was incomplete. Is this a Linux server?")
    now = now or datetime.now()
    snap = MonitoringSnapshot(server_id=server_id, ts=now.isoformat(timespec="seconds"), ssh_ok=True)
    try:
        snap.cpu_percent = round(cpu_percent(sec["STAT1"][0], sec["STAT2"][0]), 1)
    except (KeyError, IndexError, ValueError):
        pass
    mem = parse_meminfo(sec.get("MEMINFO", []))
    if mem.get("MemTotal"):
        total = mem["MemTotal"]
        avail = mem.get("MemAvailable",
                        mem.get("MemFree", 0) + mem.get("Buffers", 0) + mem.get("Cached", 0))
        snap.mem_total_kb = total
        snap.mem_used_kb = max(0, total - avail)
        snap.mem_percent = round(snap.mem_used_kb / total * 100, 1)
        if mem.get("SwapTotal"):
            snap.swap_percent = round((mem["SwapTotal"] - mem.get("SwapFree", 0)) / mem["SwapTotal"] * 100, 1)
    mounts = parse_df(sec.get("DF", []))
    snap.mounts = mounts
    root = next((m for m in mounts if m["mount"] == "/"), None) or (max(mounts, key=lambda m: m["total_kb"]) if mounts else None)
    if root:
        snap.disk_total_kb, snap.disk_used_kb = root["total_kb"], root["used_kb"]
        snap.disk_percent = root["percent"]
    load = (sec.get("LOADAVG") or [""])[0].split()
    if len(load) >= 3:
        try:
            snap.load1, snap.load5, snap.load15 = (float(x) for x in load[:3])
        except ValueError:
            pass
    up = (sec.get("UPTIME") or [""])[0].split()
    if up:
        try:
            snap.uptime_seconds = float(up[0])
        except ValueError:
            pass
    snap.net_rx_bytes, snap.net_tx_bytes = parse_netdev(sec.get("NETDEV", []))
    if previous and previous.ssh_ok and previous.net_rx_bytes is not None:
        try:
            dt = (now - datetime.fromisoformat(previous.ts)).total_seconds()
        except ValueError:
            dt = 0
        if dt > 0:
            snap.net_rx_rate = max(0.0, (snap.net_rx_bytes - previous.net_rx_bytes) / dt)
            snap.net_tx_rate = max(0.0, (snap.net_tx_bytes - (previous.net_tx_bytes or 0)) / dt)
    try:
        snap.cpu_count = int((sec.get("NPROC") or ["0"])[0].strip())
    except ValueError:
        pass
    snap.hostname = (sec.get("HOST") or [""])[0].strip()
    return snap


@dataclass
class ProbeResult:
    online: bool
    latency_ms: float | None
    banner: str = ""
    error: str = ""


def tcp_probe(host: str, port: int, timeout: float = 4.0) -> ProbeResult:
    """Check SSH availability: TCP connect time + SSH banner (no authentication)."""
    start = time.perf_counter()
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            latency = (time.perf_counter() - start) * 1000
            sock.settimeout(timeout)
            try:
                # Send our identification first (allowed by RFC 4253 §4.2). Transparent
                # proxies / TUN adapters often connect upstream only after the client
                # sends data, so passively waiting for the server banner would hang.
                sock.sendall(b"SSH-2.0-Termora_Probe\r\n")
                banner = sock.recv(256).decode("ascii", "replace").strip()
            except OSError:
                banner = ""
        if not banner.startswith("SSH-"):
            # A bare TCP accept is not enough: proxies/VPN TUN adapters and firewalls
            # often accept every connection. Only a real SSH banner counts as online.
            reason = "Port open but no SSH banner received" if not banner else "Port answered without an SSH banner"
            return ProbeResult(False, round(latency, 1), banner[:80], reason)
        return ProbeResult(True, round(latency, 1), banner.splitlines()[0])
    except OSError as e:
        return ProbeResult(False, None, "", str(e))


class MonitoringService:
    def __init__(self, ssh: SSHService):
        self.ssh = ssh

    def collect(self, server: Server, previous: MonitoringSnapshot | None = None,
                cancel_event: threading.Event | None = None) -> MonitoringSnapshot:
        probe = tcp_probe(server.host, server.port, timeout=min(server.connect_timeout, 10))
        if not probe.online:
            return MonitoringSnapshot(server_id=server.id or 0, ts=datetime.now().isoformat(timespec="seconds"),
                                      ssh_ok=False, latency_ms=probe.latency_ms,
                                      error=probe.error or "Server unreachable")
        try:
            r = self.ssh.run(server, MONITOR_COMMAND, timeout=server.connect_timeout + 25, cancel_event=cancel_event)
            snap = parse_probe(r.stdout, server.id or 0, previous)
        except (SSHError, AppError) as e:
            return MonitoringSnapshot(server_id=server.id or 0, ts=datetime.now().isoformat(timespec="seconds"),
                                      ssh_ok=False, latency_ms=probe.latency_ms, error=e.user_message,
                                      error_kind=getattr(e, "kind", ""))
        snap.latency_ms = probe.latency_ms
        return snap
