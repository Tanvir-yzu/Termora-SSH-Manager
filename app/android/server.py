"""Talk to the running ADB server over its local socket instead of starting ``adb.exe`` each time.

The ADB server (started by ``adb start-server``) listens on ``127.0.0.1:5037`` (or
``ANDROID_ADB_SERVER_PORT``). Its host protocol is what ``adb.exe`` itself uses:

* request:  4 hex digits length + ASCII payload, e.g. ``000chost:version``
* response: ``OKAY`` or ``FAIL`` + 4 hex length + message
* ``host:devices-l``           → OKAY + length + the same lines as ``adb devices -l``
* ``host:transport:<serial>`` → OKAY, then the connection talks to that device
* ``shell:<command>``          → OKAY, then raw output until the device closes the stream

Polling the device list this way costs one loopback TCP connection instead of a process launch
(~30-80 ms and a console host on Windows) every two seconds. Only loopback is ever contacted.
"""
from __future__ import annotations

import os
import socket

from app.android.adb import AdbError, validate_serial

DEFAULT_PORT = 5037
MAX_RESPONSE = 32 * 1024 * 1024        # never buffer more than 32 MiB from a shell command


def server_port() -> int:
    try:
        p = int(os.environ.get("ANDROID_ADB_SERVER_PORT", DEFAULT_PORT))
        return p if 1 <= p <= 65535 else DEFAULT_PORT
    except ValueError:
        return DEFAULT_PORT


class AdbServer:
    """Minimal client for the ADB host protocol (loopback only)."""

    def __init__(self, port: int | None = None, timeout: float = 5.0):
        self.host = "127.0.0.1"
        self.port = port or server_port()
        self.timeout = timeout

    # -- protocol -------------------------------------------------------------------------------------------
    def _connect(self, timeout: float | None = None) -> socket.socket:
        try:
            return socket.create_connection((self.host, self.port), timeout=timeout or self.timeout)
        except OSError as e:
            raise ConnectionError(f"ADB server not reachable on port {self.port}: {e}") from e

    @staticmethod
    def _send(sock: socket.socket, request: str) -> None:
        data = request.encode("utf-8")
        if len(data) > 0xFFFF:
            raise AdbError("ADB request too long.")
        sock.sendall(f"{len(data):04x}".encode() + data)

    @staticmethod
    def _read_exact(sock: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("ADB server closed the connection")
            buf += chunk
        return buf

    def _status(self, sock: socket.socket) -> None:
        status = self._read_exact(sock, 4)
        if status == b"OKAY":
            return
        if status == b"FAIL":
            msg = self._read_message(sock)
            from app.android.adb import classify
            raise classify(msg)
        raise ConnectionError(f"Unexpected ADB server reply: {status!r}")

    def _read_message(self, sock: socket.socket) -> str:
        n = int(self._read_exact(sock, 4), 16)
        return self._read_exact(sock, n).decode("utf-8", "replace")

    @staticmethod
    def _read_all(sock: socket.socket) -> bytes:
        chunks, total = [], 0
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_RESPONSE:
                raise AdbError("The device sent too much output.")
            chunks.append(chunk)
        return b"".join(chunks)

    # -- requests -------------------------------------------------------------------------------------------
    def version(self) -> int:
        with self._connect() as s:
            self._send(s, "host:version")
            self._status(s)
            return int(self._read_message(s), 16)

    def devices_text(self) -> str:
        """Same text as ``adb devices -l`` (without the header line)."""
        with self._connect() as s:
            self._send(s, "host:devices-l")
            self._status(s)
            return "List of devices attached\n" + self._read_message(s)

    def shell(self, serial: str, command: str, timeout: float = 20.0) -> str:
        """Run a non-interactive shell command on ``serial`` and return its output (shell v1)."""
        serial = validate_serial(serial)
        if "\x00" in command:
            raise AdbError("Invalid command.")
        with self._connect(timeout) as s:
            s.settimeout(timeout)
            self._send(s, f"host:transport:{serial}")
            self._status(s)
            self._send(s, f"shell:{command}")
            self._status(s)
            try:
                data = self._read_all(s)
            except socket.timeout:
                raise AdbError("The device did not respond in time.", AdbError.TIMEOUT) from None
        return data.decode("utf-8", "replace").replace("\r\n", "\n")

    def exec_bytes(self, serial: str, command: str, timeout: float = 20.0) -> bytes:
        """``exec:<command>`` — like ``adb exec-out``: raw, binary-safe stdout (screenshots)."""
        serial = validate_serial(serial)
        if "\x00" in command:
            raise AdbError("Invalid command.")
        with self._connect(timeout) as s:
            s.settimeout(timeout)
            self._send(s, f"host:transport:{serial}")
            self._status(s)
            self._send(s, f"exec:{command}")
            self._status(s)
            try:
                return self._read_all(s)
            except socket.timeout:
                raise AdbError("The device did not respond in time.", AdbError.TIMEOUT) from None

    def alive(self) -> bool:
        try:
            self.version()
            return True
        except Exception:  # noqa: BLE001 - any failure means "not usable"
            return False
