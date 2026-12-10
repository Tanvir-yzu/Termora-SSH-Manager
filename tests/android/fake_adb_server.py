"""In-process fake of the ADB server's host protocol (loopback), backed by the fake adb's state.

Supports host:version, host:devices-l, host:transport:<serial> and shell:<cmd> (the shell output is
produced by ``fake_adb.py`` so it matches the subprocess path exactly).
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).parent


class FakeAdbServer:
    def __init__(self, base: Path):
        self.base = base
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.requests: list[str] = []
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        self._stop = True
        self.sock.close()

    def _state(self) -> dict:
        p = self.base / "state.json"
        return json.loads(p.read_text("utf-8")) if p.exists() else {}

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    @staticmethod
    def _read(conn: socket.socket) -> str:
        n = int(conn.recv(4).decode(), 16)
        data = b""
        while len(data) < n:
            data += conn.recv(n - len(data))
        return data.decode()

    @staticmethod
    def _okay(conn, payload: str | None = None) -> None:
        msg = b"OKAY"
        if payload is not None:
            b = payload.encode()
            msg += f"{len(b):04x}".encode() + b
        conn.sendall(msg)

    @staticmethod
    def _fail(conn, text: str) -> None:
        b = text.encode()
        conn.sendall(b"FAIL" + f"{len(b):04x}".encode() + b)

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            try:
                req = self._read(conn)
                self.requests.append(req)
                st = self._state()
                if st.get("fail") == "server":
                    return                                   # close without answering
                if req == "host:version":
                    self._okay(conn, "0029")
                elif req == "host:devices-l":
                    lines = []
                    for d in st.get("devices", []):
                        extra = f" usb:{d['usb']}" if d.get("usb") else ""
                        if d["state"] == "device":
                            extra += f" product:panther model:{d.get('model', 'Pixel_7')} device:panther"
                        lines.append(f"{d['serial']}\t{d['state']}{extra} transport_id:{d.get('tid', 1)}")
                    self._okay(conn, "\n".join(lines) + ("\n" if lines else ""))
                elif req.startswith("host:transport:"):
                    serial = req.split(":", 2)[2]
                    dev = next((d for d in st.get("devices", []) if d["serial"] == serial), None)
                    if dev is None:
                        self._fail(conn, f"device '{serial}' not found")
                        return
                    if dev["state"] == "unauthorized":
                        self._fail(conn, "device unauthorized.")
                        return
                    self._okay(conn)
                    cmd = self._read(conn)
                    self.requests.append(cmd)
                    if not cmd.startswith("shell:"):
                        self._fail(conn, "unsupported")
                        return
                    self._okay(conn)
                    r = subprocess.run([sys.executable, str(HERE / "fake_adb.py"), "-s", serial, "shell", cmd[6:]],
                                       capture_output=True, env={**__import__("os").environ,
                                                                 "FAKE_ADB_DIR": str(self.base)})
                    conn.sendall(r.stdout.replace(b"\n", b"\r\n"))     # like a pty-style device
                else:
                    self._fail(conn, f"unknown host service {req}")
            except (OSError, ValueError):
                pass
