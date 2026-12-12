"""M3 follow-up: the 127.0.0.1 → plugin Unix socket forwarder used for tunnels of sandboxed plugins.

The byte pumping is tested with a TCP stand-in for the plugin's socket so it also runs on Windows (no
AF_UNIX there); the real Unix socket checks (plain socket, owner via SO_PEERCRED) run on Linux only."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

import pytest

from app.plugins.tunnel_forwarder import (
    SocketCheckError,
    SocketForwarder,
    check_plugin_socket,
    connect_plugin_socket,
)

LINUX = sys.platform.startswith("linux") and hasattr(socket, "AF_UNIX")


class Backend:
    """Stands in for the plugin: replies "echo:" + whatever it gets, and remembers its connections."""

    def __init__(self):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen()
        self.port = self.srv.getsockname()[1]
        self.conns: list[socket.socket] = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    @staticmethod
    def _echo(c):
        try:
            while data := c.recv(65536):
                c.sendall(b"echo:" + data)
        except OSError:
            pass

    def connect(self):
        return socket.create_connection(("127.0.0.1", self.port), timeout=5)

    def close(self):
        self.srv.close()
        for c in self.conns:
            c.close()


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _closed_by_peer(sock) -> bool:
    sock.settimeout(5)
    try:
        return sock.recv(1) == b""
    except (ConnectionResetError, ConnectionAbortedError):
        return True


@pytest.fixture
def backend():
    b = Backend()
    yield b
    b.close()


def test_moves_bytes_both_ways(backend):
    fwd = SocketForwarder(backend.connect, name="t")
    port = fwd.start()
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        c.sendall(b"hello")
        assert c.recv(100) == b"echo:hello"
        big = os.urandom(300_000)
        c.sendall(big)
        got = b""
        while len(got) < len(big) + 5 * 5:          # echo chunks each carry a 5 byte prefix
            chunk = c.recv(65536)
            if not chunk:
                break
            got += chunk
            if got.replace(b"echo:", b"") == big:
                break
        assert got.replace(b"echo:", b"") == big
        c.close()
    finally:
        fwd.stop()


def test_stop_closes_listener_and_open_connections(backend):
    fwd = SocketForwarder(backend.connect, name="t")
    port = fwd.start()
    c = socket.create_connection(("127.0.0.1", port), timeout=5)
    c.sendall(b"x")
    assert c.recv(100) == b"echo:x"
    assert _wait(lambda: fwd.connections() == 1)
    fwd.stop()
    assert not fwd.running
    assert _closed_by_peer(c), "the forwarded connection is closed"
    assert _wait(lambda: all(_closed_by_peer(b) for b in backend.conns)), "and so is the plugin side"
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2).recv(1)
    fwd.stop()                                        # twice is fine


def test_refused_upstream_closes_the_client():
    def refuse():
        raise SocketCheckError("not the plugin's socket")
    fwd = SocketForwarder(refuse, name="t")
    port = fwd.start()
    try:
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        assert _closed_by_peer(c)
    finally:
        fwd.stop()


def test_listens_on_loopback_only(backend):
    fwd = SocketForwarder(backend.connect, name="t")
    fwd.start()
    try:
        assert fwd._listener.getsockname()[0] == "127.0.0.1"
    finally:
        fwd.stop()


@pytest.mark.skipif(LINUX, reason="checks the non-Linux refusal")
def test_unix_socket_mode_is_refused_where_it_cannot_work(tmp_path):
    with pytest.raises(SocketCheckError, match="Linux sandbox"):
        check_plugin_socket(tmp_path / "tunnel.sock", os.getpid())


@pytest.mark.skipif(not LINUX, reason="Unix sockets and SO_PEERCRED: Linux only")
def test_real_unix_socket_owner_and_link_checks(tmp_path):
    path = tmp_path / "tunnel.sock"
    with pytest.raises(SocketCheckError, match="not listening"):
        check_plugin_socket(path, os.getpid())
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen()
    try:
        check_plugin_socket(path, os.getpid())                         # ours: accepted
        with pytest.raises(SocketCheckError, match="not this plugin"):
            check_plugin_socket(path, 1)                               # someone else's process tree
        link = tmp_path / "link.sock"
        link.symlink_to(path)
        with pytest.raises(SocketCheckError, match="not a plain socket"):
            check_plugin_socket(link, os.getpid())                     # a link to another socket: refused
        (tmp_path / "file.sock").write_text("x")
        with pytest.raises(SocketCheckError, match="not a plain socket"):
            check_plugin_socket(tmp_path / "file.sock", os.getpid())

        def serve():
            c, _ = srv.accept()
            c.sendall(b"hi:" + c.recv(10))
            c.close()
        threading.Thread(target=serve, daemon=True).start()
        fwd = SocketForwarder(lambda: connect_plugin_socket(path, os.getpid()), name="t")
        port = fwd.start()
        try:
            c = socket.create_connection(("127.0.0.1", port), timeout=5)
            c.sendall(b"abc")
            assert c.recv(100) == b"hi:abc"
        finally:
            fwd.stop()
    finally:
        srv.close()
