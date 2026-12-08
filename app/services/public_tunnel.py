"""Share over the internet (ngrok-style): run a tunnel agent that gives LAN Share a public https link.

Supported agents (whichever is installed): **ngrok** (``ngrok http``, needs a free account token),
**Cloudflare quick tunnels** (``cloudflared tunnel --url``, no account) and **LocalXpose**
(``loclx tunnel http --to``, free account; the user logs in once with ``loclx account login``). The agent connects *out* to its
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
START_TIMEOUT = 40          # until the agent prints a link
LIVE_TIMEOUT = 120
FRESH_NAME_DELAY = {"loclx": 5.0, "cloudflared": 5.0}   # seconds to wait before the first check          # until that link actually answers (new trycloudflare names take ~10–60 s)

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
# loclx prints the bare host: "2026/12/08 10:45:38 (http, us) abc.loclx.io => [running]"
_LOCLX_URL = re.compile(r"(?:(https?)://)?((?:[a-z0-9-]+\.)+loclx\.io)", re.I)
_LOCLX_STATUS = re.compile(r"=>\s*\[([^\]]*)\]")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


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
        if self.key == "loclx":
            # --raw-mode: plain log lines instead of the interactive terminal UI
            return [self.exe, "tunnel", "--raw-mode", "http", "--to", target]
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


# Agents without an installer (LocalXpose ships a bare loclx.exe): the user points Termora at the file.
_custom_paths: dict[str, str] = {}


def set_custom_agent_path(name: str, path: str | None) -> None:
    if path:
        _custom_paths[name] = path
    else:
        _custom_paths.pop(name, None)


def find_agent(name: str, which: Callable[[str], str | None] = shutil.which) -> str | None:
    import os
    custom = _custom_paths.get(name)
    if custom and which is shutil.which and os.path.isfile(custom):
        return custom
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
    exe = find_agent("loclx", which)
    if exe:
        out.append(Provider("loclx", "LocalXpose", exe, "Free plan: visitors see a LocalXpose notice once and tap "
                                                        "“Visit”."))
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
    if provider == "loclx":
        clean = _ANSI.sub("", line)
        low = clean.lower()
        m = _LOCLX_URL.search(clean)
        status = _LOCLX_STATUS.search(clean)
        if m and status and status.group(1).strip().lower() != "running":
            return None, f"LocalXpose: {status.group(1).strip()[:200]}"
        if m and (status or m.group(1)):
            return "https://" + m.group(2).lower(), None      # LocalXpose serves every http tunnel on https too
        if any(k in low for k in ("unauthorized", "not logged", "login first", "access token", "authenticate")):
            return None, ("LocalXpose needs you to log in once: Settings → Internet Sharing → LocalXpose → "
                          "“Log in”.")
        if low.startswith(("error", "fatal")) or " error:" in low:
            return None, clean.strip()[:300]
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
        self._pending_url = ""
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
        self._pending_url = ""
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
        while time.monotonic() < end and proc.poll() is None and self.state == STARTING and not self._pending_url:
            time.sleep(0.2)
        if proc.poll() is None and self.state == STARTING and not self._pending_url and proc is self._proc:
            self._error = "The tunnel service did not answer in time. Check your internet connection."
            proc.terminate()

    def _read(self, proc: subprocess.Popen, provider: Provider) -> None:
        self._error = ""
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace")
            url, err = parse_line(provider.key, line)
            if url and self.state == STARTING and not self._pending_url:
                self._pending_url = url
                self.state_changed.emit(STARTING, "Almost ready — waiting for the link to go live…")
                threading.Thread(target=self._await_live, args=(proc, url), daemon=True,
                                 name="public-tunnel-live").start()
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

    @staticmethod
    def probe(url: str, timeout: float = 8) -> bool:
        """True once the public link reaches Termora (any HTTP answer, e.g. our 404 for the bare host)."""
        import urllib.error
        import urllib.request
        req = urllib.request.Request(url + "/", headers={"ngrok-skip-browser-warning": "1",
                                                         "User-Agent": "Termora-link-check"})
        try:
            with urllib.request.urlopen(req, timeout=timeout):
                return True
        except urllib.error.HTTPError:
            return True
        except Exception:  # noqa: BLE001 - not reachable yet
            return False

    def _await_live(self, proc: subprocess.Popen, url: str) -> None:
        end = time.monotonic() + LIVE_TIMEOUT
        live = False
        # Brand-new subdomains (LocalXpose, trycloudflare) need a moment in DNS. Asking too early makes Windows
        # cache "name not found" for minutes, so the link looks dead long after it works.
        settle = FRESH_NAME_DELAY.get(self.provider.key if self.provider else "", 0)
        deadline = time.monotonic() + settle
        while time.monotonic() < deadline and proc.poll() is None and not self._stopping:
            time.sleep(0.2)
        while time.monotonic() < end and proc.poll() is None and proc is self._proc and not self._stopping:
            if self.probe(url):
                live = True
                break
            time.sleep(2)
        if proc.poll() is not None or proc is not self._proc or self._stopping:
            return
        if not live:
            log.info("Public link %s did not answer a check from this PC; showing it anyway", url.split("//")[-1])
        self.url = url
        self._set(RUNNING, url)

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


# -- setup helpers (Settings → Internet Sharing) ------------------------------------------------------------
NGROK_SIGNUP_URL = "https://dashboard.ngrok.com/signup"
NGROK_TOKEN_URL = "https://dashboard.ngrok.com/get-started/your-authtoken"
LOCLX_DOWNLOAD_URL = "https://localxpose.io/download"
LOCLX_SIGNUP_URL = "https://localxpose.io/signup"
LOCLX_TOKEN_URL = "https://localxpose.io/dashboard/access"
CLOUDFLARED_DOCS_URL = "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/"
WINGET_IDS = {"ngrok": "ngrok.ngrok", "cloudflared": "Cloudflare.cloudflared"}
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{20,200}$")


def install_command(key: str) -> str:
    return (f"winget install --id {WINGET_IDS[key]} -e --accept-source-agreements "
            "--accept-package-agreements")


def agent_version(exe: str, key: str) -> str:
    """Short version string ("3.39.11"), or "" if the agent does not answer."""
    args = [exe, "version"] if key == "ngrok" else [exe, "--version"]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"version\s+([0-9][\w.\-]*)", (r.stdout or "") + (r.stderr or ""), re.I)
    return m.group(1) if m else ""


def loclx_logged_in(exe: str) -> bool:
    """``loclx account status`` succeeds only when an access token is stored (nothing is printed to the UI)."""
    try:
        r = subprocess.run([exe, "account", "status"], capture_output=True, text=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    text = _ANSI.sub("", (r.stdout or "") + (r.stderr or "")).lower()
    if r.returncode != 0:
        return False
    return not any(k in text for k in ("not logged", "unauthorized", "no access token", "login first"))


def looks_like_loclx(path: str) -> bool:
    import os
    name = os.path.basename(path).lower()
    return name.endswith(".exe") and name.startswith("loclx") and os.path.isfile(path)


def ngrok_config_paths() -> list[str]:
    """Where ngrok v3 keeps ngrok.yml (classic install, Microsoft Store install, legacy v2)."""
    import glob
    import os
    local = os.environ.get("LOCALAPPDATA", "")
    home = os.path.expanduser("~")
    paths = [os.path.join(local, "ngrok", "ngrok.yml")]
    paths += glob.glob(os.path.join(local, "Packages", "ngrok.ngrok_*", "LocalCache", "Local", "ngrok", "ngrok.yml"))
    paths.append(os.path.join(home, ".ngrok2", "ngrok.yml"))
    paths.append(os.path.join(home, ".config", "ngrok", "ngrok.yml"))
    return paths


def ngrok_token_configured(paths: list[str] | None = None) -> bool:
    """True if an ngrok config file has an authtoken (the token itself is never read into the UI)."""
    import os
    for path in paths if paths is not None else ngrok_config_paths():
        try:
            if not os.path.isfile(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    key, _, value = line.strip().partition(":")
                    if key.strip() == "authtoken" and value.strip().strip("'\""):
                        return True
        except OSError:
            continue
    return False


def save_ngrok_token(exe: str, token: str) -> None:
    """``ngrok config add-authtoken`` — ngrok stores the token in its own config file, not Termora."""
    token = token.strip()
    if not _TOKEN_RE.match(token):
        raise ValueError("That doesn't look like an ngrok authtoken. Copy it again from your ngrok dashboard.")
    try:
        r = subprocess.run([exe, "config", "add-authtoken", token], capture_output=True, text=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        raise RuntimeError(f"Could not run ngrok: {e}") from e
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").replace(token, "<token>").strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"ngrok exited with code {r.returncode}")
