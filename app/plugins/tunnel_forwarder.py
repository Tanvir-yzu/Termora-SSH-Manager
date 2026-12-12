"""127.0.0.1 TCP → plugin Unix socket forwarder for internet tunnels of sandboxed plugins (M3 follow-up).

A plugin in the bubblewrap sandbox without ``access_network`` has its own network namespace, so the tunnel
program cannot reach a TCP port inside it, and the plugin cannot reach other local services either. Instead
the plugin serves on a Unix socket in a private folder that is bind-mounted into its sandbox
(``ctx.tunnel.socket_path()``). Termora listens on a random 127.0.0.1 port, points the tunnel program at it
and forwards every connection to that socket. So the only thing that can go online is what the plugin itself
serves; it has no way to proxy to, say, Jupyter on 127.0.0.1:8888.

The plugin controls the folder, so it could swap ``tunnel.sock`` for a symlink or hard link to another
program's socket (``/run/docker.sock``…). ``unix_connector`` therefore refuses anything that is not a plain
socket and, after connecting, checks with ``SO_PEERCRED`` that the listening process is the plugin host or one
of its descendants. Anything that cannot be confirmed is refused (fail closed).
"""
from __future__ import annotations

import logging
import os
import socket
import stat
import struct
import sys
import threading
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

MAX_CONNECTIONS = 64                  # parallel forwarded connections (two small threads each)
_CHUNK = 64 * 1024


class SocketCheckError(OSError):
    """The plugin's tunnel socket is missing or not the plugin's own."""


def check_plugin_socket(path: str | Path, owner_pid: int) -> None:
    """Raise SocketCheckError unless ``path`` is a socket served by ``owner_pid`` or a descendant."""
    connect_plugin_socket(path, owner_pid).close()


def connect_plugin_socket(path: str | Path, owner_pid: int) -> socket.socket:
    """Connect to the plugin's Unix socket after checking it really is the plugin's (see module docstring)."""
    if not sys.platform.startswith("linux") or not hasattr(socket, "AF_UNIX"):
        raise SocketCheckError("Unix socket tunnels are only available in the Linux sandbox.")
    path = str(path)
    try:
        st = os.lstat(path)
    except OSError:
        raise SocketCheckError("The plugin is not listening on its tunnel socket yet.") from None
    if not stat.S_ISSOCK(st.st_mode):
        raise SocketCheckError("The plugin's tunnel socket is not a plain socket (a link or another file).")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)    # type: ignore[attr-defined]
    try:
        sock.settimeout(5)
        sock.connect(path)
        peer_pid = _peer_pid(sock)
        if not owner_pid or peer_pid <= 0 or peer_pid not in _family(owner_pid):
            raise SocketCheckError("The tunnel socket is served by a process that is not this plugin.")
        sock.settimeout(None)
        return sock
    except SocketCheckError:
        sock.close()
        raise
    except OSError as e:
        sock.close()
        raise SocketCheckError(f"Could not connect to the plugin's tunnel socket: {e}") from None


def _peer_pid(sock: socket.socket) -> int:
    so_peercred = getattr(socket, "SO_PEERCRED", 17)
    raw = sock.getsockopt(socket.SOL_SOCKET, so_peercred, struct.calcsize("3i"))
    return struct.unpack("3i", raw)[0]


def _family(root: int) -> set[int]:
    from app.plugins.port_owner import _linux_descendants
    return _linux_descendants(root, Path("/proc"))


def unix_connector(path: str | Path, owner_pid: int) -> Callable[[], socket.socket]:
    return lambda: connect_plugin_socket(path, owner_pid)


class SocketForwarder:
    """Listens on 127.0.0.1:<random port>; each connection is joined to a fresh ``connect()`` socket.

    ``connect`` is injectable so the byte pumping can be tested where Unix sockets don't exist (Windows)."""

    def __init__(self, connect: Callable[[], socket.socket], name: str = "plugin"):
        self._connect = connect
        self._name = name
        self._listener: socket.socket | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._open: set[socket.socket] = set()
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.port = 0

    @property
    def running(self) -> bool:
        return self._listener is not None and not self._stop.is_set()

    def start(self) -> int:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        listener.settimeout(0.3)              # so stop() is noticed quickly
        self._listener = listener
        self.port = listener.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True, name=f"tunnel-fwd-{self._name}").start()
        return self.port

    def stop(self) -> None:
        """Stop listening and close every forwarded connection. Safe to call more than once."""
        self._stop.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        with self._lock:
            socks, self._open = list(self._open), set()
        for s in socks:
            _close(s)

    def connections(self) -> int:
        with self._lock:
            return len(self._open) // 2

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            listener = self._listener
            if listener is None:
                return
            try:
                client, _addr = listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            if self._stop.is_set() or not self._slots.acquire(blocking=False):
                _close(client)
                continue
            threading.Thread(target=self._join, args=(client,), daemon=True,
                             name=f"tunnel-fwd-{self._name}-conn").start()

    def _join(self, client: socket.socket) -> None:
        try:
            try:
                upstream = self._connect()
            except OSError as e:
                log.warning("Tunnel of %s: connection refused: %s", self._name, e)
                _close(client)
                return
            client.settimeout(None)
            with self._lock:
                if self._stop.is_set():
                    _close(client)
                    _close(upstream)
                    return
                self._open.update((client, upstream))
            back = threading.Thread(target=self._pump, args=(upstream, client), daemon=True)
            back.start()
            self._pump(client, upstream)
            back.join()
            with self._lock:
                self._open.discard(client)
                self._open.discard(upstream)
            _close(client)
            _close(upstream)
        finally:
            self._slots.release()

    @staticmethod
    def _pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while True:
                data = src.recv(_CHUNK)
                if not data:
                    break
                dst.sendall(data)
        except OSError:
            pass
        try:
            dst.shutdown(socket.SHUT_WR)       # pass the end-of-stream on; the other direction may continue
        except OSError:
            pass


def _close(s: socket.socket) -> None:
    try:
        s.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        s.close()
    except OSError:
        pass
