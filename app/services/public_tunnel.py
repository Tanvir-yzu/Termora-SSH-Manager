"""Share over the internet (ngrok-style): run a tunnel agent that gives LAN Share a public https link.

Supported agents (whichever is installed): **ngrok** (``ngrok http``, needs a free account token) and
**Cloudflare quick tunnels** (``cloudflared tunnel --url``, no account). The agent connects *out* to its
service; nothing is opened in the Windows firewall or on the router. Traffic passes through the provider,
which the UI states before every start. The agent runs in the terminal cleanup job, so it stops when
Termora closes, and a timer stops it automatically after the chosen time.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QObject, Signal

log = logging.getLogger(__name__)

STOPPED, STARTING, RUNNING, FAILED = "stopped", "starting", "running", "failed"
START_TIMEOUT = 40

_NGROK_ERRORS = {
    "ERR_NGROK_108": "ngrok is already running somewhere else with your account (the free plan allows one "
                     "tunnel at a time). Stop the other one and try again.",
    "ERR_NGROK_4018": "ngrok needs your free account token. Sign up at ngrok.com, then run: "
                      "ngrok config add-authtoken <your token>",
    "ERR_NGROK_105": "Your ngrok account token is not valid. Run: ngrok config add-authtoken <your token>",
    "ERR_NGROK_107": "Your ngrok account token is not valid. Run: ngrok config add-authtoken <your token>",
    "ERR_NGROK_8012": "ngrok could not reach Termora on this PC.",
}
_CF_URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


@dataclass(frozen=True)
class Provider:
    key: str
    name: str
    exe: str
    note: str

    def args(self, port: int) -> list[str]:
        target = f"127.0.0.1:{port}"
        if self.key == "ngrok":
            # --inspect=false: the local web inspector would otherwise record every request (with the link)
            return [self.exe, "http", target, "--inspect=false", "--log", "stdout", "--log-format", "json"]
        return [self.exe, "tunnel", "--no-autoupdate", "--url", f"http://{target}"]


def _known_locations(name: str) -> list[str]:
    """Where winget/MSI installs put the agents (a fresh install is not on a running app's PATH yet)."""
    import os
    pf = [os.environ.get(k, "") for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    out = []
    for base in filter(None, pf):
        out.append(os.path.join(base, "cloudflared", f"{name}.exe"))
        out.append(os.path.join(base, "Microsoft", "WinGet", "Links", f"{name}.exe"))
    return out


def find_agent(name: str, which: Callable[[str], str | None] = shutil.which) -> str | None:
    import os
    exe = which(name)
    if exe:
        return exe
    if which is not shutil.which:          # tests pass their own lookup
        return None
    return next((p for p in _known_locations(name) if os.path.isfile(p)), None)


def available_providers(which: Callable[[str], str | None] = shutil.which) -> list[Provider]:
    out = []
    exe = find_agent("ngrok", which)
    if exe:
        out.append(Provider("ngrok", "ngrok", exe, "Free plan: visitors see an ngrok notice once and tap "
                                                    "“Visit Site”."))
    exe = find_agent("cloudflared", which)
    if exe:
        out.append(Provider("cloudflared", "Cloudflare quick tunnel", exe, "No account needed; the link changes "
                                                                            "every time."))
    return out


def parse_line(provider: str, line: str) -> tuple[str | None, str | None]:
    """(public url, error message) found in one line of agent output."""
    line = line.strip()
    if not line:
        return None, None
    if provider == "ngrok":
        try:
            rec = json.loads(line)
        except ValueError:
            m = re.search(r"ERR_NGROK_\d+", line)
            return None, (_NGROK_ERRORS.get(m.group(0), line[:200]) if m else None)
        url = rec.get("url")
        if isinstance(url, str) and url.startswith("https://"):
            return url.rstrip("/"), None
        if rec.get("lvl") in ("eror", "crit") or (rec.get("err") and rec.get("err") != "<nil>"):
            text = str(rec.get("err") or rec.get("msg") or "ngrok reported an error")
            m = re.search(r"ERR_NGROK_\d+", text)
            if m and m.group(0) in _NGROK_ERRORS:
                return None, _NGROK_ERRORS[m.group(0)]
            if rec.get("lvl") in ("eror", "crit"):
                return None, text.strip().splitlines()[0][:300]
        return None, None
    m = _CF_URL.search(line)
    if m:
        return m.group(0), None
    if " ERR " in line and "failed to" in line.lower():
        return None, line.split(" ERR ", 1)[1][:300]
    return None, None


class PublicTunnel(QObject):
    """One running tunnel agent. ``state_changed(state, url_or_message)`` is emitted from worker threads
    (delivered queued on the GUI thread)."""

    state_changed = Signal(str, str)

    def __init__(self, parent: QObject | None = None, job=None):
        super().__init__(parent)
        self._job = job
        self._proc: subprocess.Popen | None = None
        self._stopping = False
        self.state = STOPPED
        self.url = ""
        self.provider: Provider | None = None

    @property
    def active(self) -> bool:
        return self.state in (STARTING, RUNNING)

    def _set(self, state: str, text: str = "") -> None:
        self.state = state
        if state != RUNNING:
            self.url = ""
        self.state_changed.emit(state, text)

    def start(self, provider: Provider, port: int) -> None:
        if self.active:
            return
        self.provider = provider
        self._stopping = False
        log.info("Starting public tunnel via %s for port %s", provider.key, port)
        proc = subprocess.Popen(provider.args(port), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        from app.terminal.jobs import session_job
        (self._job or session_job()).assign(proc.pid)
        self._proc = proc
        self._set(STARTING, f"Connecting to {provider.name}…")
        threading.Thread(target=self._read, args=(proc, provider), daemon=True, name="public-tunnel").start()
        threading.Thread(target=self._deadline, args=(proc,), daemon=True, name="public-tunnel-timeout").start()

    def _deadline(self, proc: subprocess.Popen) -> None:
        end = time.monotonic() + START_TIMEOUT
        while time.monotonic() < end and proc.poll() is None and self.state == STARTING:
            time.sleep(0.2)
        if proc.poll() is None and self.state == STARTING and proc is self._proc:
            self._error = "The tunnel service did not answer in time. Check your internet connection."
            proc.terminate()

    def _read(self, proc: subprocess.Popen, provider: Provider) -> None:
        self._error = ""
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace")
            url, err = parse_line(provider.key, line)
            if url and self.state == STARTING:
                self.url = url
                self._set(RUNNING, url)
            elif err and not self._error:
                self._error = err
        proc.wait()
        if proc is not self._proc:
            return
        self._proc = None
        if self._stopping:
            self._set(STOPPED, "")
        else:
            msg = self._error or f"{provider.name} stopped unexpectedly (exit {proc.returncode})."
            log.info("Public tunnel ended: %s", msg)
            self._set(FAILED, msg)

    def stop(self) -> None:
        proc = self._proc
        if not proc:
            if self.state == FAILED:
                self._set(STOPPED, "")
            return
        self._stopping = True
        try:
            proc.terminate()
            proc.wait(3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
