"""Single running instance per user and data folder.

A second start (e.g. typing ``termora`` in another Explorer window) hands its request to the
running Termora over a local named pipe and exits, so the terminal opens as a new tab in the
existing window. The pipe is restricted to the current user, messages are small JSON objects, and
the receiver validates every field.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import logging

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

log = logging.getLogger(__name__)

MAX_MESSAGE = 8192


def server_name(data_dir: str) -> str:
    digest = hashlib.sha1(data_dir.lower().encode("utf-8")).hexdigest()[:10]
    user = "".join(c for c in getpass.getuser() if c.isalnum())[:32] or "user"
    return f"Termora-{user}-{digest}"


def send_to_running(name: str, payload: dict, timeout_ms: int = 1500) -> bool:
    """Deliver ``payload`` to a running instance. Returns False if none is running."""
    sock = QLocalSocket()
    sock.connectToServer(name)
    if not sock.waitForConnected(timeout_ms):
        return False
    data = (json.dumps(payload) + "\n").encode("utf-8")
    if len(data) > MAX_MESSAGE:
        return False
    sock.write(data)
    sock.flush()
    ok = sock.waitForReadyRead(timeout_ms) and bytes(sock.readAll()).strip() == b"ok"
    sock.disconnectFromServer()
    return ok


class InstanceServer(QObject):
    received = Signal(dict)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.UserAccessOption)
        self._server.newConnection.connect(self._accept)

    def listen(self, name: str) -> bool:
        if self._server.listen(name):
            return True
        QLocalServer.removeServer(name)          # stale pipe from a crashed instance
        ok = self._server.listen(name)
        if not ok:
            log.warning("Single-instance server could not listen: %s", self._server.errorString())
        return ok

    def close(self) -> None:
        self._server.close()

    def _accept(self) -> None:
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(sock.deleteLater)

    def _read(self, sock: QLocalSocket) -> None:
        raw = bytes(sock.readAll())
        if len(raw) > MAX_MESSAGE:
            sock.abort()
            return
        try:
            payload = json.loads(raw.decode("utf-8").strip() or "{}")
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            sock.abort()
            return
        sock.write(b"ok\n")
        sock.flush()
        self.received.emit(payload)
