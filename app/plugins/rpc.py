"""PluginCommunication: JSON-RPC 2.0 over a loopback socket, shared by Termora and the plugin host.

Framing: 4-byte big-endian length + UTF-8 JSON (max 4 MiB per message). Every request has a timeout.
Authentication: Termora listens on 127.0.0.1 on a random port for exactly one connection per plugin
launch; the first message must be ``{"method": "auth", "params": {"token": ..., "plugin": ...}}`` with the
256-bit token Termora generated for that launch (compared in constant time). Anything else closes the
connection. The token is passed to the child through its environment, never on the command line.

This module has no Qt and no Termora dependencies, so the plugin host can use it as is.
"""
from __future__ import annotations

import hmac
import itertools
import json
import logging
import socket
import struct
import threading
from collections.abc import Callable
from typing import Any

_log = logging.getLogger("termora.plugins.rpc")
MAX_FRAME = 4 * 1024 * 1024
DEFAULT_TIMEOUT = 10.0
AUTH_TIMEOUT = 15.0

# error codes (JSON-RPC reserves -32768..-32000; application codes below -32000 are ours)
PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603
PERMISSION_DENIED, TIMEOUT, USER_DENIED, UNAVAILABLE, CANCELLED = -32001, -32002, -32003, -32004, -32005


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def to_dict(self) -> dict:
        d = {"code": self.code, "message": self.message}
        if self.data is not None:
            d["data"] = self.data
        return d


class ConnectionClosed(Exception):
    pass


def send_frame(sock: socket.socket, obj: dict, lock: threading.Lock | None = None) -> None:
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_FRAME:
        raise RpcError(INVALID_REQUEST, "Message too large")
    frame = struct.pack(">I", len(data)) + data
    if lock is None:
        sock.sendall(frame)
    else:
        with lock:
            sock.sendall(frame)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(min(65536, n - len(buf)))
        if not chunk:
            raise ConnectionClosed()
        buf += chunk
    return bytes(buf)


def recv_frame(sock: socket.socket) -> dict:
    (n,) = struct.unpack(">I", _recv_exact(sock, 4))
    if n > MAX_FRAME:
        raise ConnectionClosed("frame too large")
    try:
        obj = json.loads(_recv_exact(sock, n).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ConnectionClosed("invalid JSON") from None
    if not isinstance(obj, dict):
        raise ConnectionClosed("invalid message")
    return obj


def check_token(expected: str, given) -> bool:
    return isinstance(given, str) and hmac.compare_digest(expected.encode(), given.encode())


class Peer:
    """One side of a JSON-RPC connection: a reader thread, pending-request table, request/notify.

    ``on_request(method, params, reply)`` handles incoming requests; it must call ``reply(result=...)``
    or ``reply(error=RpcError(...))`` exactly once (it may do so later, from another thread).
    ``on_notification(method, params)`` handles notifications. ``on_close(reason)`` runs once.
    """

    def __init__(self, sock: socket.socket, on_request: Callable, on_notification: Callable,
                 on_close: Callable[[str], None] | None = None, name: str = "rpc"):
        self.sock = sock
        self.on_request = on_request
        self.on_notification = on_notification
        self.on_close = on_close
        self.name = name
        self._send_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._pending: dict[int, list] = {}         # id -> [event, result, error]
        self._pending_lock = threading.Lock()
        self._closed = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, daemon=True, name=f"{name}-reader")

    def start(self) -> None:
        self._reader.start()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    # -- outgoing -----------------------------------------------------------------------------------------
    def request(self, method: str, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> Any:
        if self.closed:
            raise RpcError(UNAVAILABLE, "Connection closed")
        rid = next(self._ids)
        slot = [threading.Event(), None, None]
        with self._pending_lock:
            self._pending[rid] = slot
        try:
            send_frame(self.sock, {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}},
                       self._send_lock)
        except OSError:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise RpcError(UNAVAILABLE, "Connection closed") from None
        if not slot[0].wait(timeout):
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise RpcError(TIMEOUT, f"'{method}' timed out after {timeout:g} s")
        if slot[2] is not None:
            err = slot[2]
            raise RpcError(err.get("code", INTERNAL_ERROR), err.get("message", "error"), err.get("data"))
        return slot[1]

    def notify(self, method: str, params: dict | None = None) -> None:
        if self.closed:
            return
        try:
            send_frame(self.sock, {"jsonrpc": "2.0", "method": method, "params": params or {}}, self._send_lock)
        except OSError:
            self.close("send failed")

    def _reply(self, rid, result=None, error: RpcError | None = None) -> None:
        msg: dict = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            msg["error"] = error.to_dict()
        else:
            msg["result"] = result
        try:
            send_frame(self.sock, msg, self._send_lock)
        except (OSError, RpcError, TypeError, ValueError) as e:
            if isinstance(e, (TypeError, ValueError)):          # result not JSON-serialisable
                self._reply(rid, error=RpcError(INTERNAL_ERROR, "Result not serialisable"))

    # -- incoming -----------------------------------------------------------------------------------------
    def _read_loop(self) -> None:
        reason = "closed"
        try:
            while not self.closed:
                msg = recv_frame(self.sock)
                if "method" in msg:
                    method, params, rid = msg.get("method"), msg.get("params") or {}, msg.get("id")
                    if not isinstance(method, str) or not isinstance(params, dict):
                        if rid is not None:
                            self._reply(rid, error=RpcError(INVALID_REQUEST, "Invalid request"))
                        continue
                    if rid is None:
                        try:
                            self.on_notification(method, params)
                        except Exception as e:  # noqa: BLE001 - one bad notification must not end the session
                            _log.debug("%s: notification %s failed: %s", self.name, method, e)
                    else:
                        done = threading.Event()

                        def reply(result=None, error=None, _rid=rid, _done=done):
                            if not _done.is_set():
                                _done.set()
                                self._reply(_rid, result, error)
                        try:
                            self.on_request(method, params, reply)
                        except RpcError as e:
                            reply(error=e)
                        except Exception as e:  # noqa: BLE001
                            reply(error=RpcError(INTERNAL_ERROR, f"{type(e).__name__}: {e}"[:500]))
                elif "id" in msg:
                    with self._pending_lock:
                        slot = self._pending.pop(msg.get("id"), None)
                    if slot is not None:
                        slot[1], slot[2] = msg.get("result"), msg.get("error")
                        slot[0].set()
        except ConnectionClosed as e:
            reason = str(e) or "closed"
        except OSError as e:
            reason = f"socket error: {e}"
        finally:
            self.close(reason)

    def close(self, reason: str = "closed") -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self.sock.close()
        except OSError:
            pass
        with self._pending_lock:
            pending, self._pending = self._pending, {}
        for slot in pending.values():
            slot[2] = {"code": UNAVAILABLE, "message": "Connection closed"}
            slot[0].set()
        if self.on_close:
            try:
                self.on_close(reason)
            except Exception as e:  # noqa: BLE001
                _log.debug("%s: close handler failed: %s", self.name, e)
