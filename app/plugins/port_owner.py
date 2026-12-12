"""Which processes listen on a local TCP port (used before a plugin may put a port on the internet).

``plugin_owns_port(port, pid)`` is True only when at least one listening socket on ``port`` exists and every
listening socket on that port belongs to ``pid`` or one of its descendants. Anything that cannot be
confirmed returns False, so callers fail closed.

* Linux: the socket inodes of LISTEN entries in ``/proc/<pid>/net/tcp`` and ``tcp6`` (the plugin's own
  network namespace, which is the host's unless bubblewrap gave it a private one) are matched against the
  ``socket:[inode]`` links in ``/proc/<pid>/fd`` of the plugin host and its children.
* Windows: ``GetExtendedTcpTable`` with ``TCP_TABLE_OWNER_PID_LISTENER`` for IPv4 and IPv6 gives the owning
  PID of each listener. The plugin host runs in a Job Object that forbids child processes, so only its own
  PID can own the port.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger(__name__)

_LISTEN = "0A"


# ------------------------------------------------------------------------------------------------- Linux
def _linux_listen_inodes(port: int, net_pid: int, proc: Path) -> set[str]:
    inodes: set[str] = set()
    for name in ("tcp", "tcp6"):
        try:
            lines = (proc / str(net_pid) / "net" / name).read_text(encoding="ascii", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines[1:]:
            parts = line.split()
            if len(parts) < 10 or parts[3] != _LISTEN:
                continue
            try:
                local_port = int(parts[1].rsplit(":", 1)[1], 16)
            except (IndexError, ValueError):
                continue
            if local_port == port:
                inodes.add(parts[9])
    return inodes


def _linux_descendants(root: int, proc: Path) -> set[int]:
    parents: dict[int, int] = {}
    for entry in proc.iterdir() if proc.is_dir() else ():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text(encoding="ascii", errors="replace")
            ppid = int(stat[stat.rindex(")") + 2:].split()[1])     # "pid (comm) state ppid ..."
        except (OSError, ValueError, IndexError):
            continue
        parents[int(entry.name)] = ppid
    family = {root}
    changed = True
    while changed:
        changed = False
        for pid, ppid in parents.items():
            if ppid in family and pid not in family:
                family.add(pid)
                changed = True
    return family


def _linux_socket_inodes(pid: int, proc: Path) -> set[str]:
    found: set[str] = set()
    try:
        fds = list((proc / str(pid) / "fd").iterdir())
    except OSError:
        return found
    for fd in fds:
        try:
            target = os.readlink(fd)
        except OSError:
            continue
        if target.startswith("socket:[") and target.endswith("]"):
            found.add(target[8:-1])
    return found


def _linux_owns(port: int, pid: int, proc: Path = Path("/proc")) -> bool:
    family = _linux_descendants(pid, proc)
    listen: set[str] = set()
    for member in family:          # bubblewrap: the plugin's own network namespace
        listen |= _linux_listen_inodes(port, member, proc)
    if not listen:
        return False
    host_listen = _linux_listen_inodes(port, os.getpid(), proc)
    owned: set[str] = set()
    for member in family:
        owned |= _linux_socket_inodes(member, proc)
    # every listener on the port (in the plugin's namespace and in Termora's) must be one of the plugin's
    return listen <= owned and host_listen <= owned


# ----------------------------------------------------------------------------------------------- Windows
def _windows_listener_pids(port: int) -> set[int] | None:
    """PIDs listening on ``port`` (IPv4 and IPv6), or None if the table could not be read."""
    import ctypes
    from ctypes import wintypes

    iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    get_table = iphlpapi.GetExtendedTcpTable
    get_table.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG,
                          ctypes.c_int, wintypes.ULONG]
    get_table.restype = wintypes.DWORD
    TCP_TABLE_OWNER_PID_LISTENER = 3
    ERROR_INSUFFICIENT_BUFFER = 122
    pids: set[int] = set()
    # (address family, row size in bytes, offset of the port DWORD, offset of the owning-PID DWORD)
    layouts = ((2, 24, 8, 20),          # MIB_TCPROW_OWNER_PID
               (23, 56, 20, 52))        # MIB_TCP6ROW_OWNER_PID
    for family, row_size, port_off, pid_off in layouts:
        size = wintypes.DWORD(0)
        rc = get_table(None, ctypes.byref(size), False, family, TCP_TABLE_OWNER_PID_LISTENER, 0)
        if rc not in (0, ERROR_INSUFFICIENT_BUFFER):
            return None
        for _ in range(4):               # the table can grow between the two calls
            buf = ctypes.create_string_buffer(size.value + 4096)
            size = wintypes.DWORD(len(buf))
            rc = get_table(buf, ctypes.byref(size), False, family, TCP_TABLE_OWNER_PID_LISTENER, 0)
            if rc != ERROR_INSUFFICIENT_BUFFER:
                break
        if rc != 0:
            return None
        raw = buf.raw
        count = int.from_bytes(raw[0:4], "little")
        base = 4
        if count * row_size + base > len(raw):
            return None
        for i in range(count):
            row = raw[base + i * row_size: base + (i + 1) * row_size]
            p = int.from_bytes(row[port_off:port_off + 2], "big")      # network byte order, low 16 bits
            if p == port:
                pids.add(int.from_bytes(row[pid_off:pid_off + 4], "little"))
    return pids


def _windows_owns(port: int, pid: int) -> bool:
    try:
        owners = _windows_listener_pids(port)
    except (OSError, AttributeError, ValueError) as e:
        log.warning("Could not read the TCP listener table: %s", e)
        return False
    return bool(owners) and owners <= {pid}


def plugin_owns_port(port: int, pid: int) -> bool:
    """True only if ``port`` is listened on, and only by ``pid`` (or, on Linux, its descendants)."""
    if pid <= 0 or not 0 < port < 65536:
        return False
    try:
        if sys.platform == "win32":
            return _windows_owns(port, pid)
        if sys.platform.startswith("linux"):
            return _linux_owns(port, pid)
    except Exception as e:  # noqa: BLE001 - never approve on an unexpected error
        log.warning("Port owner check failed: %s", e)
    return False
