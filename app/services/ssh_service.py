"""Non-interactive SSH operations (connection test, read-only remote commands)."""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass

from app.core import process
from app.core.errors import SSHError
from app.core.process import ProcessResult
from app.models.models import Server
from app.services.ssh_command import SSHCommandBuilder

log = logging.getLogger(__name__)

_RULES: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"REMOTE HOST IDENTIFICATION HAS CHANGED|Host key for .* has changed", re.I),
     SSHError.HOST_KEY_CHANGED,
     "The server's host key has CHANGED. This could indicate a man-in-the-middle attack. "
     "Connection refused for your safety."),
    (re.compile(r"No .* host key is known for|Host key verification failed", re.I),
     SSHError.HOST_KEY_UNKNOWN,
     "The server's host key is not trusted yet. Verify and trust its fingerprint first."),
    (re.compile(r"Permission denied|Too many authentication failures|Authentication failed", re.I),
     SSHError.AUTH, "Authentication failed. Check the username, key, agent or password."),
    (re.compile(r"timed out|Operation timed out", re.I), SSHError.TIMEOUT, "Connection timed out."),
    (re.compile(r"Connection refused", re.I), SSHError.REFUSED, "Connection refused by the server."),
    (re.compile(r"Could not resolve hostname|Name or service not known|No such host", re.I),
     SSHError.DNS, "Could not resolve the hostname."),
    (re.compile(r"Network is unreachable|No route to host|Connection reset|connection closed by", re.I),
     SSHError.UNREACHABLE, "The server is unreachable or closed the connection."),
]


def classify_error(stderr: str, returncode: int, timed_out: bool = False) -> SSHError:
    text = stderr or ""
    if timed_out:
        return SSHError("The operation timed out.", SSHError.TIMEOUT, detail=text)
    for pattern, kind, message in _RULES:
        if pattern.search(text):
            return SSHError(message, kind, detail=text.strip())
    last = next((ln for ln in reversed(text.strip().splitlines()) if ln.strip()), "")
    if returncode == 255:
        return SSHError(f"SSH connection failed. {last}".strip(), SSHError.UNKNOWN, detail=text.strip())
    return SSHError(f"Remote command failed (exit {returncode}). {last}".strip(), SSHError.REMOTE,
                    detail=text.strip())


@dataclass
class TestResult:
    ok: bool
    message: str
    elapsed_ms: float
    kind: str = ""


class SSHService:
    def __init__(self, builder: SSHCommandBuilder):
        self.builder = builder

    def run(self, server: Server, command: str, timeout: float | None = None,
            cancel_event: threading.Event | None = None, input_text: str | None = None) -> ProcessResult:
        """Run a *constant* remote command. Untrusted data must be passed via ``input_text``
        (stdin), never interpolated into ``command``."""
        inv = self.builder.ssh_exec(server, command)
        limit = timeout or (server.connect_timeout + 30)
        r = process.run(inv.args, timeout=limit, env=process.build_env(inv.env), cancel_event=cancel_event,
                        input_text=input_text)
        if r.cancelled:
            raise SSHError("Operation cancelled.", SSHError.CANCELLED)
        if not r.ok:
            raise classify_error(r.stderr, r.returncode, r.timed_out)
        return r

    def test_connection(self, server: Server, cancel_event: threading.Event | None = None) -> TestResult:
        marker = "__osm_ok__"
        try:
            r = self.run(server, f"echo {marker}", timeout=server.connect_timeout + 20, cancel_event=cancel_event)
        except SSHError as e:
            return TestResult(False, e.user_message, 0.0, e.kind)
        if marker not in r.stdout:
            return TestResult(False, "Connected but the remote shell did not respond as expected.",
                              r.elapsed * 1000, SSHError.REMOTE)
        return TestResult(True, f"Connected successfully in {r.elapsed * 1000:.0f} ms.", r.elapsed * 1000)
