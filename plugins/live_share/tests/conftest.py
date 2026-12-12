"""Test helpers: a tiny HTTP / Server-Sent-Events client (standard library only)."""
from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

TESTS = Path(__file__).resolve().parent
PLUGIN_DIR = TESTS.parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(PLUGIN_DIR))


def request(url: str, method: str = "GET", body=None, path_suffix: str = "",
            headers: dict | None = None) -> tuple[int, dict, bytes]:
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    data = json.dumps(body).encode() if body is not None else None
    headers = dict(headers or {})
    if data is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, parts.path + path_suffix + (("?" + parts.query) if parts.query else ""), data, headers)
    r = conn.getresponse()
    out = (r.status, dict(r.getheaders()), r.read())
    conn.close()
    return out


class Stream:
    """Reads a viewer's event stream in the background; ``messages`` collects the decoded events."""

    def __init__(self, base_url: str, viewer_id: str, key: str):
        parts = urlsplit(base_url)
        self.conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
        self.conn.request("GET", f"{parts.path}events?id={viewer_id}&key={key}")
        self.response = self.conn.getresponse()
        self.status = self.response.status
        self.messages: list[dict] = []
        self.closed = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        try:
            while True:
                line = self.response.fp.readline()
                if not line:
                    break
                if line.startswith(b"data: "):
                    self.messages.append(json.loads(line[6:]))
        except (OSError, ValueError):
            pass
        finally:
            self.closed.set()

    def wait_for(self, predicate, timeout: float = 5.0) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            for m in list(self.messages):
                if predicate(m):
                    return m
            time.sleep(0.02)
        raise AssertionError(f"no matching event; got {self.messages}")

    def close(self) -> None:
        try:
            self.conn.sock.close()
        except (OSError, AttributeError):
            pass


def wait_until(predicate, timeout: float = 5.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")
