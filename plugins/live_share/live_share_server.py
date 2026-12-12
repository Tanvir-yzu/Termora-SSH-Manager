"""The share itself: a small web server (standard library only) that streams one terminal to browsers.

Security model
--------------
* Nothing is reachable until the host presses Start; every URL carries a random token made for this share
  only (``secrets``, 128 bits). Requests without it get a bare 404. The token dies when the share stops.
* The server binds to the address the host picked (a LAN address by default, never 0.0.0.0 unless chosen).
* A viewer who opens the link is "waiting" until the host lets them in (unless the host chose to let people in
  automatically). Waiting viewers see nothing of the terminal.
* Everyone is watch-only. Typing is allowed per viewer, by the host, and Termora itself must also approve
  typing into that terminal. The host can take typing back, remove a viewer, or stop the share at any time.
* Each viewer gets a private key at join time; input and the stream need it, so one viewer cannot act as
  another who used the same link.
* Plain HTTP: anyone on the same network who sees the link can ask to join. The panel says so.
* Internet sharing (optional, per share): a second listener on 127.0.0.1 only, which Termora's tunnel (ngrok,
  Cloudflare, LocalXpose) forwards to. People who come in through it always wait for the host, even when the
  host chose to let LAN viewers in automatically, and are marked "internet" in the panel.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import queue
import re
import secrets
import socket
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_VIEWERS = 8
MAX_WAITING = 3                  # people asking to watch at the same time
WAITING_TIMEOUT = 60             # seconds a waiting person may be without an open event stream
JOINS_PER_MINUTE = 5             # per client IP (all internet visitors share one budget)
REQUEST_BATCH_SECONDS = 3.0      # further "asking to watch" notifications are combined for this long
MAX_BODY = 16 * 1024
MAX_INPUT = 4000
MAX_QUEUE = 3000                 # messages waiting for one slow viewer before it gets a fresh snapshot
INPUT_PER_SECOND = 60
KEEPALIVE_SECONDS = 15
SOCKET_TIMEOUT = 30              # must stay above KEEPALIVE_SECONDS so the event stream never times out
MAX_CONNECTIONS = 64
STATIC = {"xterm.js": "application/javascript", "xterm.css": "text/css", "viewer.js": "application/javascript",
          "viewer.css": "text/css"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; "
       "img-src 'self' data:; font-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")

WAITING, WATCHING = "waiting", "watching"


# Unicode categories that can disguise a name: format characters (bidi overrides such as U+202E, zero-width
# joiners), controls and line/paragraph separators.
_HIDDEN_CATEGORIES = {"Cf", "Cc", "Zl", "Zp"}


def clean_name(name) -> str:
    """A viewer name safe to show: no markup, brackets (so nobody can fake "(internet, 1.2.3.4)" or
    "[host]"), control, bidi or zero-width characters."""
    text = "".join(c for c in str(name or "")
                   if unicodedata.category(c) not in _HIDDEN_CATEGORIES and c not in "<>()[]")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:32] or "Guest"


def lan_addresses() -> list[str]:
    """Private IPv4 addresses of this computer, best guess first (no packet is sent)."""
    found: list[str] = []

    def add(ip: str) -> None:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return
        if addr.version == 4 and addr.is_private and not addr.is_loopback and not addr.is_link_local \
                and ip not in found:
            found.append(ip)

    for probe in ("10.255.255.255", "192.168.255.255"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((probe, 1))              # UDP connect only picks the outgoing interface
            add(s.getsockname()[0])
        except OSError:
            pass
        finally:
            s.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass
    return found


@dataclass
class Viewer:
    id: str
    key: str
    name: str
    ip: str
    state: str = WAITING
    typing: bool = False
    connected: bool = False
    stream_gen: int = 0
    public: bool = False            # came in through the internet tunnel
    joined: float = field(default_factory=time.time)
    left: float = 0.0               # when the last event stream closed (0 = never connected)
    queue: queue.Queue = field(default_factory=queue.Queue)
    inputs: list = field(default_factory=lambda: [0.0, 0])      # [window start, count]

    @property
    def where(self) -> str:
        return f"internet, {self.ip}" if self.public else self.ip

    @property
    def origin(self) -> str:
        return "INTERNET" if self.public else "LAN"

    @property
    def label(self) -> str:
        """Origin first, so a name can never push it out of view or pretend to be something else."""
        return f"{self.origin} · {self.name}"

    def describe(self) -> str:
        if self.state == WAITING:
            what = "asking to watch"
        else:
            what = "can type" if self.typing else "watching"
        return what + ("" if self.connected else " · not connected")


class LiveShare:
    """One running share. ``snapshot()`` must return {"snapshot", "seq", "cols", "rows"} for the terminal;
    ``write(data)`` types into it; ``on_change()`` runs whenever the viewer list changes (any thread);
    ``on_request(viewer)`` runs when someone asks to watch."""

    def __init__(self, snapshot: Callable[[], dict], write: Callable[[str], None], on_change: Callable[[], None],
                 on_request: Callable[[list[Viewer]], None] | None = None, web_dir: Path | None = None,
                 auto_admit: bool = False, title: str = "Terminal"):
        self._snapshot = snapshot
        self._write = write
        self._on_change = on_change
        self._on_request = on_request or (lambda v: None)
        self.web_dir = Path(web_dir or Path(__file__).with_name("web"))
        self.auto_admit = auto_admit
        self.title = title
        self.token = secrets.token_urlsafe(16)
        self.viewers: dict[str, Viewer] = {}
        self.lock = threading.RLock()
        self._joins: dict[str, list[float]] = {}       # rate-limit key -> recent join times
        self._requests_pending: list[Viewer] = []
        self._requests_quiet_at = 0.0                   # monotonic time the notification window ends
        self._requests_timer: threading.Timer | None = None
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.url = ""
        self.running = False
        self.size = {"cols": 80, "rows": 24}
        self.public_server: ThreadingHTTPServer | None = None
        self.public_url = ""            # set by the plugin once the tunnel has a link

    # -- lifecycle ----------------------------------------------------------------------------------------
    def start(self, host: str, port: int) -> str:
        handler = type("Handler", (_Handler,), {"share": self})
        try:
            self.server = _Server((host, int(port)), handler)
        except OSError:
            if not port:
                raise
            self.server = _Server((host, 0), handler)      # port taken: any free port
        self.server.daemon_threads = True
        self.running = True
        shown = host
        if host == "0.0.0.0":
            shown = (lan_addresses() or ["127.0.0.1"])[0]
        self.url = f"http://{shown}:{self.server.server_address[1]}/s/{self.token}/"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.2},
                                       daemon=True, name="live-share-http")
        self.thread.start()
        threading.Thread(target=self._sweeper, daemon=True, name="live-share-sweeper").start()
        return self.url

    def _sweeper(self) -> None:
        while self.running:
            time.sleep(2)
            self.sweep_waiting()

    def sweep_waiting(self, now: float | None = None) -> int:
        """Remove people still asking to watch who have had no open event stream for WAITING_TIMEOUT."""
        now = time.time() if now is None else now
        with self.lock:
            stale = [v.id for v in self.viewers.values()
                     if v.state == WAITING and not v.connected and now - max(v.joined, v.left) > WAITING_TIMEOUT]
        for vid in stale:
            self.remove(vid, "Your request to watch timed out.")
        return len(stale)

    def start_public(self) -> int:
        """Open the listener the internet tunnel forwards to (127.0.0.1, a free port). Returns the port."""
        if not self.running:
            raise OSError("The share is not running.")
        if self.public_server is not None:
            return self.public_server.server_address[1]
        handler = type("PublicHandler", (_Handler,), {"share": self, "public": True})
        server = _Server(("127.0.0.1", 0), handler)
        self.public_server = server
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True,
                         name="live-share-public").start()
        return server.server_address[1]

    def stop_public(self, reason: str = "The host stopped internet sharing.") -> None:
        """Close the internet listener and remove everyone who came in through it."""
        server, self.public_server, self.public_url = self.public_server, None, ""
        if server is not None:
            server.shutdown()
            server.server_close()
        for v in [v for v in self.list() if v.public]:
            self.remove(v.id, reason)
        self._on_change()

    def stop(self, reason: str = "The host stopped sharing.") -> None:
        with self.lock:
            if not self.running:
                return
            self.running = False
            viewers = list(self.viewers.values())
            self.viewers.clear()
        for v in viewers:
            v.queue.put({"type": "ended", "reason": reason})
            v.queue.put(None)
        if self.public_server is not None:
            self.public_server.shutdown()
            self.public_server.server_close()
            self.public_server = None
            self.public_url = ""
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        self.token = ""          # the link never works again
        self._on_change()

    # -- host actions -------------------------------------------------------------------------------------
    def list(self) -> list[Viewer]:
        with self.lock:
            return sorted(self.viewers.values(), key=lambda v: v.joined)

    def admit(self, vid: str) -> bool:
        with self.lock:
            v = self.viewers.get(vid)
            if v is None or v.state != WAITING:
                return False
            v.state = WATCHING
        self._send_status(v)
        self._send_snapshot(v)
        self._on_change()
        return True

    def remove(self, vid: str, reason: str = "The host removed you from the share.") -> bool:
        with self.lock:
            v = self.viewers.pop(vid, None)
        if v is None:
            return False
        v.queue.put({"type": "ended", "reason": reason})
        v.queue.put(None)
        self._on_change()
        return True

    def set_typing(self, vid: str, allowed: bool) -> bool:
        with self.lock:
            v = self.viewers.get(vid)
            if v is None or v.state != WATCHING or v.typing == allowed:
                return False
            v.typing = allowed
        self._send_status(v)
        self._on_change()
        return True

    def stop_all_typing(self) -> int:
        changed = [v.id for v in self.list() if v.typing]
        for vid in changed:
            self.set_typing(vid, False)
        return len(changed)

    def anyone_typing(self) -> bool:
        return any(v.typing for v in self.list())

    # -- terminal events ----------------------------------------------------------------------------------
    def push_output(self, data: str, info: dict) -> None:
        if info.get("cols") and info.get("rows"):
            self.size = {"cols": int(info["cols"]), "rows": int(info["rows"])}
        msg = {"type": "output", "data": data, "seq": int(info.get("seq") or 0), **self.size}
        for v in self.list():
            if v.state == WATCHING:
                self._enqueue(v, msg)

    def _enqueue(self, v: Viewer, msg: dict) -> None:
        if v.queue.qsize() > MAX_QUEUE:          # a slow viewer: drop the backlog, start again from the screen
            try:
                while True:
                    v.queue.get_nowait()
            except queue.Empty:
                pass
            v.queue.put({"type": "resync"})
            return
        v.queue.put(msg)

    def _send_status(self, v: Viewer) -> None:
        v.queue.put({"type": "status", "state": v.state, "typing": v.typing, "title": self.title})

    def _send_snapshot(self, v: Viewer) -> None:
        try:
            snap = self._snapshot()
        except Exception as e:  # noqa: BLE001 - the viewer just waits for the next output
            v.queue.put({"type": "notice", "text": f"Could not read the screen: {e}"})
            return
        self.size = {"cols": int(snap.get("cols") or 80), "rows": int(snap.get("rows") or 24)}
        v.queue.put({"type": "snapshot", "data": snap.get("snapshot", ""), "seq": int(snap.get("seq") or 0),
                     **self.size})

    # -- viewer requests (HTTP threads) ---------------------------------------------------------------------
    def join(self, name: str, ip: str, public: bool = False) -> Viewer | None:
        self.sweep_waiting()
        # The reported IP of an internet visitor is a header (display only), so all of them share one budget.
        rate_key = "internet" if public else ip
        now = time.monotonic()
        with self.lock:
            if not self.running or len(self.viewers) >= MAX_VIEWERS:
                return None
            recent = [t for t in self._joins.get(rate_key, []) if now - t < 60]
            if len(recent) >= JOINS_PER_MINUTE:
                self._joins[rate_key] = recent
                return None
            self._joins[rate_key] = recent + [now]
            waiting = sum(1 for x in self.viewers.values() if x.state == WAITING)
            admit_now = self.auto_admit and not public      # people from the internet always wait for the host
            if not admit_now and waiting >= MAX_WAITING:
                return None
            v = Viewer(id=secrets.token_hex(4), key=secrets.token_urlsafe(18), name=clean_name(name), ip=ip,
                       public=public)
            self.viewers[v.id] = v
        if admit_now:
            self.admit(v.id)
        else:
            self._send_status(v)
            self._on_change()
            self._request(v)
        return v

    def _request(self, v: Viewer) -> None:
        """Tell the host someone is asking to watch: at once, then at most one combined notice per window."""
        now = time.monotonic()
        with self.lock:
            if now >= self._requests_quiet_at and not self._requests_pending:
                self._requests_quiet_at = now + REQUEST_BATCH_SECONDS
                immediate = True
            else:
                immediate = False
                self._requests_pending.append(v)
                if self._requests_timer is None:
                    self._requests_timer = threading.Timer(max(0.05, self._requests_quiet_at - now),
                                                           self._flush_requests)
                    self._requests_timer.daemon = True
                    self._requests_timer.start()
        if immediate:
            self._on_request([v])

    def _flush_requests(self) -> None:
        with self.lock:
            batch = [v for v in self._requests_pending if self.viewers.get(v.id) is v and v.state == WAITING]
            self._requests_pending = []
            self._requests_timer = None
            self._requests_quiet_at = time.monotonic() + REQUEST_BATCH_SECONDS
        if batch and self.running:
            self._on_request(batch)

    def viewer(self, vid, key) -> Viewer | None:
        if not isinstance(vid, str) or not isinstance(key, str):
            return None
        with self.lock:
            v = self.viewers.get(vid)
        if v is None or not hmac.compare_digest(v.key, key):
            return None
        return v

    def input(self, v: Viewer, data: str) -> bool:
        if not v.typing or v.state != WATCHING or not data or len(data) > MAX_INPUT:
            return False
        now = time.monotonic()
        if now - v.inputs[0] >= 1.0:
            v.inputs[0], v.inputs[1] = now, 0
        v.inputs[1] += 1
        if v.inputs[1] > INPUT_PER_SECOND:
            return False
        self._write(data.replace("\x00", ""))
        return True

    def stream_opened(self, v: Viewer) -> int:
        with self.lock:
            v.stream_gen += 1
            v.connected = True
            gen = v.stream_gen
        self._on_change()
        return gen

    def stream_closed(self, v: Viewer, gen: int) -> None:
        with self.lock:
            if v.stream_gen != gen:
                return
            v.connected = False
            v.left = time.time()
        self._on_change()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    # At most MAX_CONNECTIONS requests are handled at once; extra sockets are closed straight away, so a
    # flood of idle connections cannot exhaust threads. (Handlers also have a socket timeout.)
    max_connections = MAX_CONNECTIONS

    def server_activate(self) -> None:
        self._slots = threading.BoundedSemaphore(self.max_connections)
        super().server_activate()

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address) -> None:      # a viewer that went away is not an error
        pass


class _Handler(BaseHTTPRequestHandler):
    share: LiveShare
    public = False                  # True on the listener the internet tunnel forwards to
    timeout = SOCKET_TIMEOUT
    protocol_version = "HTTP/1.1"
    server_version = "TermoraLiveShare"
    sys_version = ""

    def log_message(self, fmt, *args) -> None:      # no access log (the token is in every path)
        pass

    # -- helpers --------------------------------------------------------------------------------------------
    def _route(self) -> tuple[str, dict] | None:
        parts = urlsplit(self.path)
        token = self.share.token
        m = re.match(r"^/s/([A-Za-z0-9_-]{1,64})(/.*)?$", parts.path)
        if not token or m is None or not hmac.compare_digest(m.group(1), token):
            return None
        return (m.group(2) or ""), parse_qs(parts.query)

    def _client(self) -> str:
        """Who is asking, for the host's list only. Behind the tunnel every request comes from 127.0.0.1, so
        the tunnel's forwarded-for header is shown instead (display only, never used for a decision)."""
        if self.public:
            fwd = self.headers.get("Cf-Connecting-Ip") or (self.headers.get("X-Forwarded-For") or "").split(",")[0]
            fwd = re.sub(r"[^0-9A-Fa-f:.]", "", fwd.strip())[:45]
            return fwd or "unknown"
        return self.client_address[0]

    def _headers(self, code: int, ctype: str, length: int | None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        if ctype.startswith("text/event-stream"):
            self.send_header("Cache-Control", "no-store, no-transform")
            self.send_header("X-Accel-Buffering", "no")     # proxies and tunnels: stream, don't buffer
        else:
            self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8") -> None:
        if code >= 400:
            self.close_connection = True           # never reuse a connection after a refused request
        self._headers(code, ctype, len(body))
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _body(self) -> dict | None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n <= 0 or n > MAX_BODY:
            self.close_connection = True
            return None
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    # -- GET ------------------------------------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        route = self._route()
        if route is None:
            self._send(404, b"Not found")
            return
        sub, query = route
        if sub == "":
            self.send_response(302)
            self.send_header("Location", urlsplit(self.path).path + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        name = sub.lstrip("/")
        if name in ("", "index.html"):
            self._send(200, (self.share.web_dir / "viewer.html").read_bytes(), "text/html; charset=utf-8")
        elif name in STATIC:
            self._send(200, (self.share.web_dir / name).read_bytes(), STATIC[name] + "; charset=utf-8")
        elif name == "events":
            v = self.share.viewer((query.get("id") or [None])[0], (query.get("key") or [None])[0])
            if v is None:
                self._send(403, b"Not allowed")
                return
            self._events(v)
        else:
            self._send(404, b"Not found")

    do_HEAD = do_GET

    def _events(self, v: Viewer) -> None:
        self._headers(200, "text/event-stream; charset=utf-8", None)
        self.close_connection = True
        gen = self.share.stream_opened(v)
        share = self.share
        try:                                       # anything queued for an older connection is stale now
            while True:
                v.queue.get_nowait()
        except queue.Empty:
            pass
        # A (re)connecting viewer always starts from its state and, when watching, a fresh screen.
        share._send_status(v)
        if v.state == WATCHING:
            share._send_snapshot(v)
        floor = -1
        try:
            while share.running and v.stream_gen == gen:
                try:
                    msg = v.queue.get(timeout=KEEPALIVE_SECONDS)
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                    continue
                if msg is None:
                    break
                if msg["type"] == "resync":
                    share._send_snapshot(v)
                    continue
                if msg["type"] == "snapshot":
                    floor = msg["seq"]
                elif msg["type"] == "output" and msg["seq"] <= floor:
                    continue                       # already part of the last snapshot
                self.wfile.write(b"data: " + json.dumps(msg).encode() + b"\n\n")
                self.wfile.flush()
                if msg["type"] == "ended":
                    break
        except OSError:
            pass
        finally:
            share.stream_closed(v, gen)

    # -- POST -----------------------------------------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        body = self._body()                        # read first, so a refused request leaves nothing behind
        route = self._route()
        if route is None:
            self._send(404, b"Not found")
            return
        name = route[0].lstrip("/")
        if body is None:
            self._send(400, b"Bad request")
            return
        if name == "join":
            v = self.share.join(body.get("name"), self._client(), public=self.public)
            if v is None:
                self._json(429, {"error": "This share is full or has ended."})
                return
            self._json(200, {"id": v.id, "key": v.key, "state": v.state})
            return
        v = self.share.viewer(body.get("id"), body.get("key"))
        if v is None:
            self._send(403, b"Not allowed")
            return
        if name == "input":
            data = body.get("data")
            ok = isinstance(data, str) and self.share.input(v, data)
            self._send(204 if ok else 403)
        elif name == "leave":
            self.share.remove(v.id, "You left the share.")
            self._send(204)
        else:
            self._send(404, b"Not found")
