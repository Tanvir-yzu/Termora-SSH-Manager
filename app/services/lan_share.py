"""LAN Share: a small web server so phones and other devices on the same network can open, stream and
download files you pick on this PC — and send files back to it.

Security model
--------------
* Nothing is shared until the user starts sharing; it stops when they stop it or Termora closes.
* Every URL contains a random 96-bit token (``secrets``). Requests without it get a bare 404, so other
  devices on the network cannot discover anything by guessing paths.
* Only files and folders the user added are served, addressed by an opaque id. Inside a shared folder,
  every requested path is resolved and must stay inside that folder (``..``, ``:`` streams, links or
  junctions that lead elsewhere are refused); hidden and system files are never listed or served.
* Uploads are off unless enabled, limited in size, streamed to a ``.part`` file and then renamed to a
  sanitised, unique name in the receive folder. Existing files are never overwritten.
* Served files carry ``Content-Security-Policy: sandbox`` and ``nosniff`` so a shared HTML/SVG file
  cannot run script with access to the share page.
* Plain HTTP: anyone on the same network who sees the link can use it. The UI says so.
"""
from __future__ import annotations

import html
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import threading
import time
import zipfile
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, quote, unquote, urlsplit

log = logging.getLogger(__name__)

DEFAULT_PORT = 8765
DEFAULT_MAX_UPLOAD = 8 * 1024 ** 3          # 8 GB
DEFAULT_UPLOAD_QUOTA = 20 * 1024 ** 3       # total received per sharing session
MIN_FREE_SPACE = 1024 ** 3                  # never fill the disk: keep at least 1 GB free
MAX_PARALLEL_UPLOADS = 4
MAX_CONNECTIONS = 64                        # requests handled at once per listener
SOCKET_TIMEOUT = 30                         # seconds a client may stay silent mid-request
CHUNK = 256 * 1024
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
             *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10)),
             # Windows also treats the superscript digits as device numbers
             *(f"{dev}{sup}" for dev in ("COM", "LPT") for sup in ("¹", "²", "³"))}
# Received files with these endings run code or follow links when double-clicked in Explorer: ".txt" is
# appended so opening one shows its text instead.
RISKY_SUFFIXES = (".url", ".lnk", ".library-ms", ".scf", ".search-ms", ".exe", ".bat", ".cmd", ".com", ".ps1",
                  ".vbs", ".js", ".jse", ".wsf", ".hta", ".msi", ".reg",
                  ".scr", ".pif", ".cpl", ".jar", ".vbe", ".chm", ".msc", ".appref-ms", ".application",
                  ".settingcontent-ms", ".gadget", ".ps1xml", ".psm1", ".psd1", ".msp", ".mst", ".cab", ".appx",
                  ".msix", ".appxbundle", ".msixbundle", ".xll", ".wsh")
RISKY_NAMES = ("desktop.ini",)
_ZONE_IDENTIFIER = "[ZoneTransfer]\r\nZoneId=3\r\n"     # 3 = Internet zone (Mark of the Web)


def safe_upload_name(name: str) -> str:
    """A safe Windows file name from a client-supplied one (no folders, no reserved names)."""
    name = name.replace("\\", "/").split("/")[-1]
    # Windows drops trailing dots and spaces ("evil.exe. " opens as "evil.exe"), so they are removed here too.
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip().strip(".").rstrip(" .")
    if not name:
        name = "file"
    stem, dot, ext = name.partition(".")
    if stem.rstrip(" ").upper() in _RESERVED:      # "CON .txt" is the console device as well
        name = "_" + name
    name = name[:180].rstrip(" .")
    lower = name.lower()
    if lower.endswith(RISKY_SUFFIXES) or lower in RISKY_NAMES:
        name += ".txt"
    return name


def mark_from_internet(path: Path) -> None:
    """Windows: add the Mark of the Web (Zone.Identifier stream, Internet zone) to a received file, so
    SmartScreen and Office Protected View treat it like a download. Ignored where streams don't exist."""
    import sys
    if sys.platform != "win32":
        return
    try:
        with open(f"{path}:Zone.Identifier", "w", encoding="ascii", newline="") as f:
            f.write(_ZONE_IDENTIFIER)
    except OSError as e:          # FAT32 / exFAT / network shares without alternate data streams
        log.debug("Could not mark %s as downloaded from the internet: %s", path, e)


def unique_path(folder: Path, name: str) -> Path:
    target = folder / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 2
    while True:
        cand = folder / f"{stem} ({n}){suffix}"
        if not cand.exists():
            return cand
        n += 1


_VIRTUAL = re.compile(r"tun|tap|vpn|virtual|vethernet|hyper-v|vmware|vbox|wsl|docker|wintun|wireguard|"
                      r"tailscale|zerotier|karing|clash|v2ray|loopback|bluetooth", re.I)


def _rank(name: str, kind: str, ip: str) -> int:
    """Lower is better: real Wi-Fi/Ethernet with a private address first, VPN/virtual adapters last."""
    score = 0
    if _VIRTUAL.search(name):
        score += 100
    if kind not in ("wifi", "ethernet"):
        score += 10
    if not ip.startswith(("192.168.", "10.", "172.")):
        score += 5
    if kind == "wifi":
        score -= 1
    return score


def lan_addresses() -> list[str]:
    """IPv4 addresses other devices on the network can reach, best first.

    The Wi-Fi / Ethernet adapter comes first; VPN and virtual adapters (TUN proxies, Hyper-V, WSL …)
    are listed last because phones on the Wi-Fi cannot reach them."""
    found: list[tuple[int, str]] = []
    try:
        from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface
        for iface in QNetworkInterface.allInterfaces():
            flags = iface.flags()
            if not (flags & QNetworkInterface.IsUp and flags & QNetworkInterface.IsRunning) or                     flags & QNetworkInterface.IsLoopBack:
                continue
            kind = iface.type().name.lower()
            for entry in iface.addressEntries():
                ip = entry.ip()
                if ip.protocol() != QAbstractSocket.IPv4Protocol:
                    continue
                text = ip.toString()
                if text.startswith(("127.", "169.254.", "0.")):
                    continue
                found.append((_rank(iface.humanReadableName() + " " + iface.name(), kind, text), text))
    except Exception:  # noqa: BLE001 - fall back to the socket view below
        pass
    if not found:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("192.0.2.1", 9))           # no packet is sent
                found.append((50, s.getsockname()[0]))
            finally:
                s.close()
        except OSError:
            pass
    out: list[str] = []
    for _score, ip in sorted(found):
        if ip not in out and not ip.startswith(("127.", "169.254.")):
            out.append(ip)
    return out


def fmt_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


@dataclass
class SharedFile:
    id: str
    path: str
    name: str
    size: int
    added: float = field(default_factory=time.time)
    is_dir: bool = False

    @property
    def kind(self) -> str:
        return "folder" if self.is_dir else kind_of(self.name)


def kind_of(name: str) -> str:
    mime = mimetypes.guess_type(name)[0] or ""
    return mime.split("/")[0] if mime else ""


_FILE_ATTRIBUTE_HIDDEN, _FILE_ATTRIBUTE_SYSTEM = 0x2, 0x4
_BAD_SEGMENT = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
MAX_LISTING = 3000
PAGE_CSP = ("default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
            "frame-ancestors 'none'")


def is_hidden(st: os.stat_result, name: str) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & (_FILE_ATTRIBUTE_HIDDEN | _FILE_ATTRIBUTE_SYSTEM)) or name.startswith(".") \
        or name.lower() in ("desktop.ini", "thumbs.db")


def _is_link(entry: os.DirEntry) -> bool:
    try:
        return entry.is_symlink() or bool(getattr(entry, "is_junction", lambda: False)())
    except OSError:
        return True


def resolve_inside(root: str | Path, segments: list[str]) -> Path | None:
    """The real path for ``segments`` under ``root``, or None if it does not exist, is hidden, or would
    leave ``root`` (through ``..``, a drive letter, an NTFS stream, a symbolic link or a junction)."""
    base = Path(root).resolve()
    for s in segments:
        if s in ("", ".", "..") or _BAD_SEGMENT.search(s):
            return None
    try:
        real = base.joinpath(*segments).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if real != base and base not in real.parents:
        return None
    probe = real
    while probe != base:                       # no hidden/system folder on the way
        try:
            if is_hidden(probe.stat(), probe.name):
                return None
        except OSError:
            return None
        probe = probe.parent
    return real


def list_folder(path: Path) -> tuple[list[tuple[str, bool, int, float]], bool]:
    """(name, is_dir, size, mtime) of visible entries, folders first; and whether it was truncated."""
    items: list[tuple[str, bool, int, float]] = []
    truncated = False
    try:
        with os.scandir(path) as it:
            for entry in it:
                if _is_link(entry):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_hidden(st, entry.name):
                    continue
                items.append((entry.name, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
                if len(items) >= MAX_LISTING:
                    truncated = True
                    break
    except OSError:
        return [], False
    items.sort(key=lambda x: (not x[1], x[0].lower()))
    return items, truncated


def walk_files(root: Path):
    """Visible regular files under ``root`` (no links/junctions, no hidden items): yields (path, arcname)."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        keep = []
        for d in dirnames:
            full = os.path.join(dirpath, d)
            try:
                st = os.stat(full, follow_symlinks=False)
            except OSError:
                continue
            if os.path.islink(full) or getattr(os.path, "isjunction", lambda p: False)(full) or is_hidden(st, d):
                continue
            keep.append(d)
        dirnames[:] = sorted(keep, key=str.lower)
        for name in sorted(filenames, key=str.lower):
            full = os.path.join(dirpath, name)
            try:
                st = os.stat(full, follow_symlinks=False)
            except OSError:
                continue
            if os.path.islink(full) or is_hidden(st, name):
                continue
            yield Path(full), os.path.relpath(full, root).replace(os.sep, "/")


class _ZipSink:
    """Write-only stream for zipfile (unseekable, so entries use data descriptors)."""

    def __init__(self, out):
        self.out = out

    def write(self, data) -> int:
        self.out.write(data)
        return len(data)

    def flush(self) -> None:
        pass


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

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

    def handle_error(self, request, client_address) -> None:
        """Phones and tunnel agents drop connections all the time (seeking, closing a tab): log quietly."""
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            log.debug("share connection from %s closed: %s", client_address[0], exc)
        else:
            log.warning("share request from %s failed: %r", client_address[0], exc)


class LanShareServer:
    """Thread-based HTTP server. ``on_event(kind, info)`` is called from server threads."""

    def __init__(self, receive_dir: str | Path, on_event: Callable[[str, dict], None] | None = None):
        self.receive_dir = Path(receive_dir)
        self.on_event = on_event or (lambda *_: None)
        self.allow_uploads = False              # off unless the user turns "Receive files" on
        self.allow_public_uploads = False       # visitors arriving through an internet tunnel (ngrok …)
        self.max_upload = DEFAULT_MAX_UPLOAD
        self.upload_quota = DEFAULT_UPLOAD_QUOTA    # bytes per sharing session (reset by start())
        self.received_bytes = 0
        self._upload_slots = threading.BoundedSemaphore(MAX_PARALLEL_UPLOADS)
        self.token = secrets.token_urlsafe(12)
        # The internet link has its own secret (new each time internet sharing starts), so the LAN link
        # never travels through the tunnel provider and an old internet link stops working.
        self.public_token = secrets.token_urlsafe(12)
        self._files: dict[str, SharedFile] = {}
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        # Second listener, 127.0.0.1 only, for the internet tunnel agent. Whether a visitor counts as
        # "internet" is decided by which listener accepted the connection, never by request headers.
        self._public_httpd: ThreadingHTTPServer | None = None

    # -- files ------------------------------------------------------------------------------------------
    def add(self, path: str | Path) -> SharedFile:
        p = Path(path).resolve()
        if p.is_dir():
            if p.parent == p:
                raise ValueError("A whole drive can't be shared. Choose a folder on it.")
            size, is_dir = 0, True
        elif p.is_file():
            size, is_dir = p.stat().st_size, False
        else:
            raise FileNotFoundError(str(p))
        with self._lock:
            for f in self._files.values():
                if f.path == str(p):
                    f.size = size
                    return f
            f = SharedFile(secrets.token_hex(6), str(p), p.name, size, is_dir=is_dir)
            self._files[f.id] = f
            return f

    def remove(self, file_id: str) -> None:
        with self._lock:
            self._files.pop(file_id, None)

    def files(self) -> list[SharedFile]:
        with self._lock:
            return sorted(self._files.values(), key=lambda f: f.added)

    def get(self, file_id: str) -> SharedFile | None:
        with self._lock:
            return self._files.get(file_id)

    # -- lifecycle --------------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else 0

    def url(self, host: str) -> str:
        return f"http://{host}:{self.port}/{self.token}/"

    def start(self, port: int = DEFAULT_PORT, host: str = "0.0.0.0") -> int:
        if self._httpd:
            return self.port
        self.received_bytes = 0                 # a new sharing session gets a fresh quota
        handler = type("Handler", (_Handler,), {"share": self})
        last: OSError | None = None
        for candidate in (port, 0):            # fall back to any free port
            try:
                httpd = _QuietServer((host, candidate), handler)
                break
            except OSError as e:
                last = e
        else:
            raise OSError(f"Could not open a port for sharing: {last}")
        httpd.daemon_threads = True
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.3},
                                        daemon=True, name="lan-share")
        self._thread.start()
        log.info("LAN share started on port %s", self.port)
        return self.port

    @property
    def public_running(self) -> bool:
        return self._public_httpd is not None

    @property
    def public_port(self) -> int:
        return self._public_httpd.server_address[1] if self._public_httpd else 0

    def start_public(self) -> int:
        """Open the loopback-only listener the internet tunnel points at; returns its port."""
        if self._public_httpd:
            return self.public_port
        self.public_token = secrets.token_urlsafe(12)
        handler = type("PublicHandler", (_Handler,), {"share": self, "public": True})
        httpd = _QuietServer(("127.0.0.1", 0), handler)
        httpd.daemon_threads = True
        self._public_httpd = httpd
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.3}, daemon=True,
                         name="lan-share-public").start()
        log.info("LAN share internet listener started on 127.0.0.1:%s", self.public_port)
        return self.public_port

    def stop_public(self) -> None:
        httpd, self._public_httpd = self._public_httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()
            log.info("LAN share internet listener stopped")

    def stop(self) -> None:
        self.stop_public()
        httpd, self._httpd = self._httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()
            log.info("LAN share stopped")

    def new_link(self) -> None:
        """Invalidate the current links, LAN and internet (devices that had them lose access)."""
        self.token = secrets.token_urlsafe(12)
        self.public_token = secrets.token_urlsafe(12)


class _Handler(BaseHTTPRequestHandler):
    share: LanShareServer
    public = False          # True on the loopback listener the internet tunnel connects to
    timeout = SOCKET_TIMEOUT
    server_version = "Termora"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    @property
    def _token(self) -> str:
        """The secret of the listener this request came in on (the internet link has its own)."""
        return self.share.public_token if self.public else self.share.token

    def log_message(self, fmt: str, *args) -> None:   # the tokens never reach the log
        msg = (fmt % args).replace(self.share.token, "<token>").replace(self.share.public_token, "<token>")
        log.debug("share %s %s", self.client_address[0], msg)

    # -- routing ----------------------------------------------------------------------------------------
    def _route(self) -> tuple[str, list[str], dict]:
        parts = urlsplit(self.path)
        segs = [unquote(s) for s in parts.path.split("/") if s]
        if not segs or not secrets.compare_digest(segs[0].encode(), self._token.encode()):
            return "", [], {}
        return "ok", segs[1:], parse_qs(parts.query)

    def _is_public(self) -> bool:
        """True for internet visitors: everything accepted by the tunnel's loopback listener. Headers such
        as X-Forwarded-For are never trusted for this. While internet sharing is on, loopback clients of the
        LAN listener count as internet visitors too (a tunnel agent pointed at the wrong port)."""
        if self.public:
            return True
        return self.client_address[0] in ("127.0.0.1", "::1") and self.share.public_running

    def _client(self) -> str:
        if self._is_public():
            reported = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()[:64]   # display only
            return (reported or "visitor") + " (internet)"
        return self.client_address[0]

    def _uploads_allowed(self) -> bool:
        return self.share.allow_uploads and (self.share.allow_public_uploads or not self._is_public())

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")

    def _send_simple(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self._common_headers()
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", PAGE_CSP)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _not_found(self) -> None:
        self._send_simple(404, b"Not found")

    def do_HEAD(self) -> None:
        self.do_GET()

    def _back_to_link(self) -> str | None:
        """Tunnel services with a "Visit" notice (LocalXpose, ngrok free) send the visitor to "/" afterwards,
        dropping the secret path. The browser still names the page it came from (Referer); if that page was
        the current secret link on this same host, send the visitor back there. Nothing is revealed: the
        Referer already contains the token, and any other value gets the plain page below."""
        ref = self.headers.get("Referer", "")
        if not ref:
            return None
        parts = urlsplit(ref)
        host = (self.headers.get("Host") or "").lower()
        segs = [s for s in parts.path.split("/") if s]
        if (parts.netloc.lower() == host and segs
                and secrets.compare_digest(unquote(segs[0]).encode(), self._token.encode())):
            return parts.path + (f"?{parts.query}" if parts.query else "")
        return None

    def _root_page(self) -> None:
        target = self._back_to_link()
        if target:
            self.send_response(302)
            self._common_headers()
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not self._is_public():
            return self._not_found()
        body = _PLAIN_PAGE.encode("utf-8")
        self._send_simple(200, body, "text/html; charset=utf-8")

    def do_GET(self) -> None:
        ok, segs, query = self._route()
        if not ok:
            if urlsplit(self.path).path in ("", "/"):
                return self._root_page()
            return self._not_found()
        if not segs:
            return self._send_simple(200, self._index_page().encode("utf-8"), "text/html; charset=utf-8")
        if segs[0] == "f" and len(segs) >= 2:
            f = self.share.get(segs[1])
            if not f or f.is_dir:
                return self._not_found()
            return self._send_file(f.path, f.name, download="dl" in query)
        if segs[0] == "t" and len(segs) >= 2:
            f = self.share.get(segs[1])
            if not f:
                return self._not_found()
            target = resolve_inside(f.path, segs[2:]) if f.is_dir else (Path(f.path) if len(segs) == 2 else None)
            if target is None or not target.is_file() or file_kind(target.name) != "image":
                return self._not_found()
            return self._send_thumb(target)
        if segs[0] in ("d", "z") and len(segs) >= 2:
            f = self.share.get(segs[1])
            if not f or not f.is_dir:
                return self._not_found()
            rel = segs[2:]
            target = resolve_inside(f.path, rel)
            if target is None:
                return self._not_found()
            if segs[0] == "z":
                return self._send_zip(target, f.name if not rel else rel[-1]) if target.is_dir() \
                    else self._not_found()
            if target.is_dir():
                if not urlsplit(self.path).path.endswith("/"):      # keep relative links working
                    self.send_response(301)
                    self._common_headers()
                    self.send_header("Location", urlsplit(self.path).path + "/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                page = self._folder_page(f, rel, target)
                return self._send_simple(200, page.encode("utf-8"), "text/html; charset=utf-8")
            return self._send_file(str(target), target.name, download="dl" in query,
                                   label=f"{f.name}/{'/'.join(rel)}")
        if segs[0] == "list" and len(segs) == 1:
            data = [{"id": f.id, "name": f.name, "size": f.size, "kind": f.kind} for f in self.share.files()]
            return self._send_simple(200, json.dumps(data).encode(), "application/json")
        self._not_found()

    def do_POST(self) -> None:
        ok, segs, query = self._route()
        if not ok or segs != ["upload"]:
            return self._not_found()
        if not self._uploads_allowed():
            return self._send_simple(403, b"Sending files to this PC is turned off.")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._send_simple(411, b"Content-Length required")
        if length < 0 or length > self.share.max_upload:
            return self._send_simple(413, f"File too large (limit {fmt_size(self.share.max_upload)}).".encode())
        name = safe_upload_name((query.get("name") or ["file"])[0])
        folder = self.share.receive_dir
        try:
            folder.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(folder).free
        except OSError as e:
            log.warning("LAN share upload failed: %s", e)
            return self._send_simple(500, b"Could not save the file on the PC")
        if free - length < MIN_FREE_SPACE:
            self.close_connection = True
            return self._send_simple(507, b"Not enough free space on the PC.")
        with self.share._lock:                     # reserve the bytes against this session's quota
            if self.share.received_bytes + length > self.share.upload_quota:
                self.close_connection = True
                return self._send_simple(413, f"This sharing session has reached its limit of "
                                              f"{fmt_size(self.share.upload_quota)} received.".encode())
            self.share.received_bytes += length
        if not self.share._upload_slots.acquire(blocking=False):
            with self.share._lock:
                self.share.received_bytes -= length
            self.close_connection = True
            return self._send_simple(503, b"Too many files are being sent at once. Try again shortly.")
        try:
            return self._receive(folder, name, length)
        finally:
            self.share._upload_slots.release()

    def _receive(self, folder: Path, name: str, length: int) -> None:
        def unreserve() -> None:
            with self.share._lock:
                self.share.received_bytes -= length
        try:
            part = folder / f".{secrets.token_hex(6)}.part"
            remaining = length
            with open(part, "xb") as out:
                while remaining > 0:
                    chunk = self.rfile.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    out.write(chunk)
                    remaining -= len(chunk)
            if remaining:
                part.unlink(missing_ok=True)
                unreserve()
                self.close_connection = True
                return self._send_simple(400, b"Upload interrupted")
            with self.share._lock:                 # unique name + rename atomically w.r.t. other uploads
                target = unique_path(folder, name)
                os.replace(part, target)
            mark_from_internet(target)
        except OSError as e:
            log.warning("LAN share upload failed: %s", e)
            unreserve()
            return self._send_simple(500, b"Could not save the file on the PC")
        self.share.on_event("upload", {"name": target.name, "path": str(target), "size": length,
                                       "client": self._client()})
        self._send_simple(200, json.dumps({"saved": target.name}).encode(), "application/json")

    # -- files ------------------------------------------------------------------------------------------
    def _send_zip(self, folder: Path, name: str) -> None:
        """Stream a folder as a ZIP (stored, no compression: photos and videos don't shrink)."""
        self.send_response(200)
        self._common_headers()
        self.send_header("Content-Type", "application/zip")
        zname = (name or "folder") + ".zip"
        ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", zname)
        self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; "
                                                f"filename*=UTF-8''{quote(zname)}")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if self.command == "HEAD":
            return
        self.share.on_event("download", {"name": zname, "client": self._client()})
        try:
            with zipfile.ZipFile(_ZipSink(self.wfile), "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
                for path, arc in walk_files(folder):
                    try:
                        info = zipfile.ZipInfo.from_file(path, arc)
                        info.compress_type = zipfile.ZIP_STORED
                        with open(path, "rb") as src, zf.open(info, "w", force_zip64=info.file_size > 2 ** 31) as dst:
                            while True:
                                chunk = src.read(CHUNK)
                                if not chunk:
                                    break
                                dst.write(chunk)
                    except PermissionError:
                        continue                        # locked/protected file: skip it
        except (ConnectionError, OSError) as e:
            log.debug("ZIP download stopped: %s", e)

    def _send_file(self, path: str, name: str, download: bool, label: str = "") -> None:
        try:
            fh = open(path, "rb")
        except OSError:
            return self._not_found()
        with fh:
            size = os.fstat(fh.fileno()).st_size
            start, end = 0, size - 1
            code = 200
            rng = self.headers.get("Range", "")
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip()) if rng else None
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:                                   # suffix range: last N bytes
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self._common_headers()
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 206
            length = end - start + 1 if size else 0
            self.send_response(code)
            self._common_headers()
            self.send_header("Content-Security-Policy", "sandbox")
            self.send_header("Content-Type", mimetypes.guess_type(name)[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if code == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            disp = "attachment" if download else "inline"
            ascii_name = re.sub(r'[^A-Za-z0-9._ -]', "_", name) or "file"
            self.send_header("Content-Disposition", f"{disp}; filename=\"{ascii_name}\"; "
                                                    f"filename*=UTF-8''{quote(name)}")
            self.end_headers()
            if self.command == "HEAD":
                return
            if start == 0 and (download or code == 200):
                self.share.on_event("download", {"name": label or name, "client": self._client()})
            fh.seek(start)
            remaining = length
            try:
                while remaining > 0:
                    chunk = fh.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (ConnectionError, OSError):
                self.close_connection = True       # the phone stopped playback / seeked

    # -- thumbnails -------------------------------------------------------------------------------------
    def _send_thumb(self, path: Path) -> None:
        """Small JPEG preview of a photo (so a phone does not download every full-size image)."""
        data = make_thumbnail(path)
        if data is None:                                  # unsupported format: fall back to the file
            return self._send_file(str(path), path.name, download=False, label="-")
        self.send_response(200)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "private, max-age=600")
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    # -- pages ------------------------------------------------------------------------------------------
    def _base(self) -> str:
        return "/" + quote(self._token) + "/"

    def _index_page(self) -> str:
        base = self._base()
        tiles = []
        for f in self.share.files():
            try:
                st = os.stat(f.path)
            except OSError:
                continue
            if f.is_dir:
                tiles.append(_tile(f"{base}d/{quote(f.id)}/", f"{base}z/{quote(f.id)}/", f.name, "folder",
                                   "Folder", st.st_mtime, thumb=None))
            else:
                href = f"{base}f/{quote(f.id)}/{quote(f.name)}"
                kind = file_kind(f.name)
                thumb = f"{base}t/{quote(f.id)}/" if kind == "image" else None
                tiles.append(_tile(href, href + "?dl=1", f.name, kind, fmt_size(st.st_size), st.st_mtime, thumb))
        n = len(tiles)
        body = (f'<section class="hero"><h1>Shared with you</h1><p>{n} item{"s" if n != 1 else ""} from '
                f'<b>{html.escape(socket.gethostname())}</b> on your network.</p></section>'
                + _toolbar([])
                + (f'<div class="grid" id="items">{"".join(tiles)}</div>' if tiles else
                   '<div class="empty">' + _ICON["folder"] + '<p>Nothing is shared yet.</p></div>'))
        return self._page("Termora Share", body)

    def _folder_page(self, f: SharedFile, rel: list[str], folder: Path) -> str:
        base = self._base()
        root = f"{base}d/{quote(f.id)}/"
        here = root + "".join(quote(s) + "/" for s in rel)
        thumbs = f"{base}t/{quote(f.id)}/" + "".join(quote(s) + "/" for s in rel)
        crumbs = [("Shared", base), (f.name, root)]
        for i, seg in enumerate(rel):
            crumbs.append((seg, root + "".join(quote(s) + "/" for s in rel[:i + 1])))
        items, truncated = list_folder(folder)
        tiles = []
        for name, is_dir, size, mtime in items:
            q = quote(name)
            if is_dir:
                zip_href = f"{base}z/{quote(f.id)}/" + "".join(quote(s) + "/" for s in rel) + q + "/"
                tiles.append(_tile(here + q + "/", zip_href, name, "folder", "Folder", mtime, None))
            else:
                kind = file_kind(name)
                tiles.append(_tile(here + q, here + q + "?dl=1", name, kind, fmt_size(size), mtime,
                                   thumbs + q if kind == "image" else None))
        zip_href = f"{base}z/{quote(f.id)}/" + "".join(quote(s) + "/" for s in rel)
        title = rel[-1] if rel else f.name
        n = len(items)
        note = (f'<p class="note">Showing the first {MAX_LISTING} items — use “Download all” to get everything.</p>'
                if truncated else "")
        body = (f'<section class="hero"><h1>{html.escape(title)}</h1><p>{n} item{"s" if n != 1 else ""}</p>'
                f'</section>' + _toolbar(crumbs, zip_href)
                + (f'<div class="grid" id="items">{"".join(tiles)}</div>' if tiles else
                   '<div class="empty">' + _ICON["folder"] + '<p>This folder is empty.</p></div>') + note)
        return self._page(title, body)

    def _page(self, title: str, body: str) -> str:
        upload = ""
        if self._uploads_allowed():
            upload = _UPLOAD.replace("{{LIMIT}}", fmt_size(self.share.max_upload))
        values = {"TITLE": html.escape(title), "BODY": body, "UPLOAD": upload, "BASE": self._base(),
                  "HOST": html.escape(socket.gethostname()), "LOGO": _LOGO}
        # single pass: text inside file names is never treated as a placeholder
        return re.sub(r"\{\{(TITLE|BODY|UPLOAD|BASE|HOST|LOGO)\}\}", lambda m: values[m.group(1)], _PAGE)


# -- rendering helpers ----------------------------------------------------------------------------------
_EXT_KIND = {
    "pdf": ("pdf",), "archive": ("zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "iso"),
    "doc": ("doc", "docx", "odt", "rtf", "txt", "md", "pages"),
    "sheet": ("xls", "xlsx", "ods", "csv", "numbers"), "slide": ("ppt", "pptx", "odp", "key"),
    "code": ("py", "js", "ts", "html", "htm", "css", "json", "xml", "yml", "yaml", "sh", "ps1", "bat", "c", "cpp",
             "h", "java", "go", "rs", "php", "rb", "sql", "ini", "conf", "log"),
    "app": ("apk", "exe", "msi", "dmg", "deb", "rpm", "appimage"),
}


def file_kind(name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    for kind, exts in _EXT_KIND.items():
        if ext in exts:
            return kind
    base = kind_of(name)
    return base if base in ("image", "video", "audio") else "other"


def _when(ts: float) -> str:
    now = time.time()
    if now - ts < 86400 and time.localtime(ts).tm_yday == time.localtime(now).tm_yday:
        return "Today " + time.strftime("%H:%M", time.localtime(ts))
    if time.localtime(ts).tm_year == time.localtime(now).tm_year:
        return time.strftime("%d %b", time.localtime(ts))
    return time.strftime("%d %b %Y", time.localtime(ts))


def _tile(href: str, dl_href: str, name: str, kind: str, size_text: str, mtime: float, thumb: str | None) -> str:
    esc = html.escape(name)
    ext = name.rsplit(".", 1)[-1][:4].upper() if "." in name and kind not in ("folder",) else ""
    if thumb:
        visual = f'<img loading="lazy" src="{thumb}" alt="">'
    else:
        visual = _ICON.get(kind, _ICON["other"]) + (f'<span class="ext">{html.escape(ext)}</span>' if ext else "")
    badge = f'<span class="play">{_ICON["play"]}</span>' if kind == "video" else ""
    dl_label = "Download as ZIP" if kind == "folder" else "Download"
    return (f'<div class="item" data-name="{html.escape(name.lower())}" data-kind="{kind}" data-src="{href}" '
            f'data-dl="{dl_href}" data-title="{esc}">'
            f'<a class="hit" href="{href}"><div class="thumb k-{kind}">{visual}{badge}</div>'
            f'<div class="info"><div class="nm">{esc}</div><div class="meta">{size_text} · {_when(mtime)}</div>'
            f'</div></a><a class="dl" href="{dl_href}" title="{dl_label}" aria-label="{dl_label} {esc}">'
            f'{_ICON["download"]}</a></div>')


def _toolbar(crumbs: list[tuple[str, str]], zip_href: str = "") -> str:
    chips = "".join(
        f'<a class="chip{" cur" if i == len(crumbs) - 1 else ""}" href="{href}">{html.escape(text)}</a>'
        + ('<span class="sep">›</span>' if i < len(crumbs) - 1 else "")
        for i, (text, href) in enumerate(crumbs))
    zip_btn = (f'<a class="btn primary" href="{zip_href}">{_ICON["download"]}<span>Download all</span></a>'
               if zip_href else "")
    return (f'<div class="toolbar">'
            f'<label class="search">{_ICON["search"]}<input id="q" type="search" placeholder="Search" '
            f'autocomplete="off"></label>'
            f'<div class="seg" role="group" aria-label="View"><button data-view="grid" title="Tiles">{_ICON["grid"]}'
            f'</button><button data-view="list" title="List">{_ICON["list"]}</button></div>{zip_btn}</div>'
            + (f'<nav class="crumbs">{chips}</nav>' if crumbs else ""))


_thumb_cache: dict[tuple, bytes] = {}
_thumb_lock = threading.Lock()


def make_thumbnail(path: Path, size: int = 360) -> bytes | None:
    """JPEG bytes of a downscaled image (cached), or None if Qt cannot read it."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_mtime_ns, st.st_size)
    with _thumb_lock:
        if key in _thumb_cache:
            return _thumb_cache[key]
    try:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QSize
        from PySide6.QtGui import QImageReader
        reader = QImageReader(str(path))
        reader.setAutoTransform(True)
        src = reader.size()
        if src.isValid() and max(src.width(), src.height()) > size:
            reader.setScaledSize(src.scaled(QSize(size, size), Qt_KeepAspectRatioByExpanding()))
        img = reader.read()
        if img.isNull():
            return None
        buf = QByteArray()
        dev = QBuffer(buf)
        dev.open(QIODevice.WriteOnly)
        img.save(dev, "JPEG", 78)
        data = bytes(buf.data())
    except Exception:  # noqa: BLE001 - previews are best effort
        return None
    with _thumb_lock:
        if len(_thumb_cache) > 400:
            _thumb_cache.clear()
        _thumb_cache[key] = data
    return data


def Qt_KeepAspectRatioByExpanding():  # noqa: N802 - small indirection keeps Qt imports lazy
    from PySide6.QtCore import Qt
    return Qt.KeepAspectRatioByExpanding


def _svg(path: str, extra: str = "") -> str:
    return (f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
            f'stroke-linejoin="round" aria-hidden="true"{extra}>{path}</svg>')


_ICON = {
    "folder": _svg('<path d="M3 7.5A2.5 2.5 0 0 1 5.5 5h3.6a2 2 0 0 1 1.6.8l1 1.2a2 2 0 0 0 1.6.8h5.2A2.5 2.5 0 0 1 21 '
                   '10.3v7.2A2.5 2.5 0 0 1 18.5 20h-13A2.5 2.5 0 0 1 3 17.5z"/>'),
    "image": _svg('<rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="2"/>'
                  '<path d="m21 16-5-5-9 9"/>'),
    "video": _svg('<rect x="3" y="5" width="14" height="14" rx="3"/><path d="m17 10 4-2.5v9L17 14"/>'),
    "audio": _svg('<path d="M9 18V6l11-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/>'),
    "pdf": _svg('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>'),
    "archive": _svg('<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M12 3v2m0 2v2m0 2v2"/>'
                    '<rect x="10.5" y="13" width="3" height="4" rx="1"/>'),
    "doc": _svg('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>'),
    "sheet": _svg('<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M4 9h16M4 15h16M10 3v18"/>'),
    "slide": _svg('<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M12 17v3M8 20h8"/>'),
    "code": _svg('<path d="m8 8-4 4 4 4M16 8l4 4-4 4M14 5l-4 14"/>'),
    "app": _svg('<rect x="6" y="2" width="12" height="20" rx="3"/><path d="M11 18h2"/>'),
    "other": _svg('<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/>'),
    "play": _svg('<path d="M8 5.5v13l11-6.5z" fill="currentColor"/>'),
    "download": _svg('<path d="M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19h14"/>'),
    "search": _svg('<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>'),
    "grid": _svg('<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/>'
                 '<rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>'),
    "list": _svg('<path d="M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01"/>'),
}
_LOGO = ('<svg viewBox="0 0 32 32" aria-hidden="true"><defs><linearGradient id="lg" x1="0" y1="0" x2="1" y2="1">'
         '<stop offset="0" stop-color="#5b8cff"/><stop offset="1" stop-color="#8b5cf6"/></linearGradient></defs>'
         '<rect width="32" height="32" rx="9" fill="url(#lg)"/><path d="m9 11 5 5-5 5" fill="none" stroke="#fff" '
         'stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/><path d="M16.5 21H23" stroke="#fff" '
         'stroke-width="2.6" stroke-linecap="round"/></svg>')

_UPLOAD = """<button class="fab" id="fab" type="button"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"
stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M12 19V8m0 0-4.5 4.5M12 8l4.5 4.5M5 4h14"/></svg>
<span>Send files</span></button>
<div class="sheet" id="sheet" hidden><div class="sheet-card" role="dialog" aria-modal="true" aria-label="Send files">
<div class="grab"></div><div class="sheet-head"><h2>Send to this PC</h2><button class="icon-btn" id="close-sheet"
type="button" aria-label="Close">✕</button></div>
<label class="drop" id="drop"><input id="pick" type="file" multiple><svg viewBox="0 0 24 24" fill="none"
stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M7 18a4.5 4.5 0 0 1-.6-8.96
A6 6 0 0 1 18 8.5a4 4 0 0 1-.5 9.5M12 12v8m0-8-3 3m3-3 3 3"/></svg><b>Choose files</b><span>or drop them here ·
up to {{LIMIT}} each</span></label><div id="jobs"></div></div></div>"""

_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b1020" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="#f5f7fb" media="(prefers-color-scheme: light)">
<title>{{TITLE}} · Termora Share</title>
<style>
:root{color-scheme:light dark;--bg:#f5f7fb;--surface:#ffffff;--surface2:#eef2f9;--text:#0f172a;--muted:#64748b;
--line:rgba(15,23,42,.08);--accent:#4f7cff;--accent2:#8b5cf6;--shadow:0 1px 2px rgba(15,23,42,.06),0 8px 24px rgba(15,23,42,.06);
--glass:rgba(255,255,255,.72);--radius:18px}
@media (prefers-color-scheme:dark){:root{--bg:#070b16;--surface:#0f1626;--surface2:#162036;--text:#e7ecf5;
--muted:#8c98ae;--line:rgba(255,255,255,.07);--shadow:0 1px 2px rgba(0,0,0,.3),0 10px 30px rgba(0,0,0,.35);
--glass:rgba(10,15,28,.72)}}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0}body{font:15px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
color:var(--text);background:var(--bg);min-height:100vh;
background-image:radial-gradient(60rem 30rem at 110% -10%,rgba(139,92,246,.16),transparent 60%),
radial-gradient(50rem 30rem at -20% -10%,rgba(79,124,255,.16),transparent 60%);background-attachment:fixed}
a{color:inherit;text-decoration:none}svg{width:20px;height:20px;flex:none}
.bar{position:sticky;top:0;z-index:20;display:flex;align-items:center;gap:12px;
padding:calc(12px + env(safe-area-inset-top)) 18px 12px;background:var(--glass);
-webkit-backdrop-filter:saturate(1.6) blur(18px);backdrop-filter:saturate(1.6) blur(18px);border-bottom:1px solid var(--line)}
.bar .logo{display:flex;align-items:center;gap:10px;font-weight:700;letter-spacing:-.01em}
.bar .logo svg{width:30px;height:30px}.bar .host{margin-left:auto;font-size:12.5px;color:var(--muted);
padding:5px 10px;border:1px solid var(--line);border-radius:999px;background:var(--surface);white-space:nowrap;
overflow:hidden;text-overflow:ellipsis;max-width:48vw}
.bar .host i{display:inline-block;width:7px;height:7px;border-radius:50%;background:#22c55e;margin-right:6px;
box-shadow:0 0 0 3px rgba(34,197,94,.18)}
main{max-width:1100px;margin:0 auto;padding:18px 18px calc(110px + env(safe-area-inset-bottom))}
.hero{padding:10px 2px 14px}.hero h1{font-size:clamp(24px,5vw,32px);line-height:1.15;margin:0 0 4px;
letter-spacing:-.02em;word-break:break-word}.hero p{margin:0;color:var(--muted)}
.toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:6px 0 12px}
.search{flex:1 1 220px;display:flex;align-items:center;gap:8px;padding:0 14px;height:44px;border-radius:14px;
background:var(--surface);border:1px solid var(--line);box-shadow:var(--shadow);color:var(--muted)}
.search input{all:unset;flex:1;color:var(--text);font-size:15px;min-width:0}
.seg{display:flex;padding:4px;gap:4px;border-radius:14px;background:var(--surface);border:1px solid var(--line);
box-shadow:var(--shadow)}.seg button{all:unset;cursor:pointer;display:grid;place-items:center;width:36px;height:34px;
border-radius:10px;color:var(--muted)}.seg button.on{background:var(--surface2);color:var(--text)}
.btn{display:inline-flex;align-items:center;gap:8px;height:44px;padding:0 16px;border-radius:14px;font-weight:600;
border:1px solid var(--line);background:var(--surface);box-shadow:var(--shadow)}
.btn.primary{color:#fff;border:0;background:linear-gradient(135deg,var(--accent),var(--accent2));
box-shadow:0 8px 24px rgba(79,124,255,.35)}
.crumbs{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:0 0 16px}
.chip{padding:6px 12px;border-radius:999px;background:var(--surface);border:1px solid var(--line);font-size:13.5px;
color:var(--muted);max-width:60vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chip.cur{color:var(--text);font-weight:600;background:var(--surface2)}.sep{color:var(--muted);opacity:.6}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(158px,1fr));gap:14px}
.item{position:relative;border-radius:var(--radius);background:var(--surface);border:1px solid var(--line);
box-shadow:var(--shadow);overflow:hidden;transition:transform .18s ease,box-shadow .18s ease}
.item:hover{transform:translateY(-2px)}.item .hit{display:block}
.thumb{position:relative;aspect-ratio:1/1;display:grid;place-items:center;overflow:hidden;color:#fff}
.thumb img{width:100%;height:100%;object-fit:cover;display:block;background:var(--surface2)}
.thumb>svg{width:42%;height:42%;opacity:.95;filter:drop-shadow(0 6px 14px rgba(0,0,0,.18))}
.thumb .ext{position:absolute;bottom:10px;left:50%;transform:translateX(-50%);font-size:11px;font-weight:700;
letter-spacing:.06em;padding:3px 8px;border-radius:999px;background:rgba(0,0,0,.22)}
.play{position:absolute;inset:auto auto 10px 10px;display:grid;place-items:center;width:34px;height:34px;
border-radius:50%;background:rgba(0,0,0,.45);-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px)}
.play svg{width:16px;height:16px;margin-left:2px}
.k-folder{background:linear-gradient(140deg,#fbbf24,#f59e0b)}.k-image{background:linear-gradient(140deg,#38bdf8,#0ea5e9)}
.k-video{background:linear-gradient(140deg,#a78bfa,#7c3aed)}.k-audio{background:linear-gradient(140deg,#f472b6,#db2777)}
.k-pdf{background:linear-gradient(140deg,#fb7185,#e11d48)}.k-archive{background:linear-gradient(140deg,#fdba74,#ea580c)}
.k-doc{background:linear-gradient(140deg,#60a5fa,#2563eb)}.k-sheet{background:linear-gradient(140deg,#4ade80,#16a34a)}
.k-slide{background:linear-gradient(140deg,#fb923c,#dc2626)}.k-code{background:linear-gradient(140deg,#2dd4bf,#0d9488)}
.k-app{background:linear-gradient(140deg,#94a3b8,#475569)}.k-other{background:linear-gradient(140deg,#94a3b8,#64748b)}
.info{padding:10px 12px 12px}.nm{font-weight:600;font-size:14px;line-height:1.3;display:-webkit-box;
-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word;min-height:2.6em}
.meta{font-size:12px;color:var(--muted);margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dl{position:absolute;top:8px;right:8px;display:grid;place-items:center;width:36px;height:36px;border-radius:12px;
color:#fff;background:rgba(0,0,0,.32);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);opacity:.92}
.dl svg{width:18px;height:18px}
body.list .grid{grid-template-columns:1fr;gap:8px}
body.list .item .hit{display:flex;align-items:center;gap:12px;padding:8px 56px 8px 8px}
body.list .thumb{width:52px;height:52px;aspect-ratio:auto;border-radius:12px;flex:none}
body.list .thumb>svg{width:26px;height:26px}body.list .thumb .ext,body.list .play{display:none}
body.list .info{padding:0;min-width:0}body.list .nm{min-height:0;-webkit-line-clamp:1}
body.list .dl{top:50%;transform:translateY(-50%);right:10px;color:var(--text);background:var(--surface2)}
.empty{display:grid;place-items:center;gap:8px;padding:60px 20px;color:var(--muted);text-align:center}
.empty svg{width:48px;height:48px;opacity:.5}.note,.nomatch{color:var(--muted);font-size:13px;text-align:center;margin:18px 0}
.fab{position:fixed;right:18px;bottom:calc(18px + env(safe-area-inset-bottom));z-index:30;display:flex;
align-items:center;gap:10px;height:54px;padding:0 22px;border:0;border-radius:999px;cursor:pointer;color:#fff;
font:600 15px/1 inherit;font-family:inherit;background:linear-gradient(135deg,var(--accent),var(--accent2));
box-shadow:0 12px 30px rgba(79,124,255,.45)}.fab svg{width:20px;height:20px}
.sheet{position:fixed;inset:0;z-index:40;display:flex;align-items:flex-end;justify-content:center;
background:rgba(2,6,23,.5);-webkit-backdrop-filter:blur(4px);backdrop-filter:blur(4px)}
.sheet[hidden]{display:none}.sheet-card{width:min(560px,100%);max-height:88vh;overflow:auto;background:var(--surface);
border-radius:24px 24px 0 0;padding:10px 18px calc(22px + env(safe-area-inset-bottom));
box-shadow:0 -10px 40px rgba(0,0,0,.25);animation:up .22s ease}
@media (min-width:700px){.sheet{align-items:center}.sheet-card{border-radius:24px}}
@keyframes up{from{transform:translateY(30px);opacity:0}to{transform:none;opacity:1}}
.grab{width:42px;height:5px;border-radius:9px;background:var(--line);margin:4px auto 10px}
.sheet-head{display:flex;align-items:center;justify-content:space-between}.sheet-head h2{margin:0;font-size:19px}
.icon-btn{all:unset;cursor:pointer;display:grid;place-items:center;width:36px;height:36px;border-radius:12px;
background:var(--surface2);color:var(--muted)}
.drop{display:grid;place-items:center;gap:6px;text-align:center;margin:16px 0 6px;padding:28px 16px;
border:2px dashed var(--line);border-radius:18px;background:var(--surface2);cursor:pointer;color:var(--muted)}
.drop svg{width:40px;height:40px;color:var(--accent)}.drop b{color:var(--text);font-size:16px}.drop input{display:none}
.drop.over,body.dragging .drop{border-color:var(--accent);background:rgba(79,124,255,.08)}
.job{display:grid;grid-template-columns:1fr auto;gap:4px 10px;align-items:center;padding:12px 0;
border-top:1px solid var(--line);font-size:14px}.job .n{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.job .s{color:var(--muted);font-size:12.5px}.job .s.ok{color:#16a34a}.job .s.err{color:#e11d48}
.bar2{grid-column:1/-1;height:6px;border-radius:9px;background:var(--surface2);overflow:hidden}
.bar2 i{display:block;height:100%;width:0;border-radius:9px;background:linear-gradient(90deg,var(--accent),var(--accent2));
transition:width .2s}
.lb{position:fixed;inset:0;z-index:50;background:#000;display:flex;flex-direction:column}.lb[hidden]{display:none}
.lb-top{display:flex;align-items:center;gap:10px;padding:calc(10px + env(safe-area-inset-top)) 12px 10px;color:#fff;
background:linear-gradient(#000c,#0000)}.lb-top .t{flex:1;font-weight:600;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}.lb-top a,.lb-top button{all:unset;cursor:pointer;display:grid;place-items:center;width:40px;
height:40px;border-radius:12px;background:rgba(255,255,255,.12)}
.lb-stage{flex:1;display:grid;place-items:center;min-height:0;position:relative;touch-action:pan-y}
.lb-stage img,.lb-stage video{max-width:100%;max-height:100%;object-fit:contain}
.lb-nav{position:absolute;top:50%;transform:translateY(-50%);all:unset;cursor:pointer;width:44px;height:44px;
border-radius:50%;display:grid;place-items:center;color:#fff;background:rgba(255,255,255,.14)}
.lb-prev{position:absolute;left:12px;top:50%}.lb-next{position:absolute;right:12px;top:50%}
.lb-count{color:#fff9;font-size:13px;text-align:center;padding:8px 0 calc(12px + env(safe-area-inset-bottom))}
.toast{position:fixed;left:50%;bottom:calc(90px + env(safe-area-inset-bottom));transform:translateX(-50%);z-index:60;
padding:12px 18px;border-radius:14px;background:#0f172a;color:#fff;box-shadow:0 10px 30px rgba(0,0,0,.3);
font-weight:600;font-size:14px;max-width:90vw}
</style></head><body>
<header class="bar"><a class="logo" href="{{BASE}}">{{LOGO}}<span>Termora Share</span></a>
<span class="host"><i></i>{{HOST}}</span></header>
<main>{{BODY}}<p class="nomatch" id="nomatch" hidden>No matching files.</p></main>
{{UPLOAD}}
<div class="lb" id="lb" hidden><div class="lb-top"><button id="lb-close" aria-label="Close">✕</button>
<div class="t" id="lb-title"></div><a id="lb-dl" href="#" aria-label="Download">⬇</a></div>
<div class="lb-stage" id="lb-stage"><button class="lb-nav lb-prev" id="lb-prev" aria-label="Previous">‹</button>
<button class="lb-nav lb-next" id="lb-next" aria-label="Next">›</button></div><div class="lb-count" id="lb-count"></div></div>
<script>
(function(){
const $=s=>document.querySelector(s),$$=s=>Array.from(document.querySelectorAll(s));
function store(k,v){try{if(v===undefined)return localStorage.getItem(k);localStorage.setItem(k,v)}catch(e){return null}}
// view
function setView(v){document.body.classList.toggle('list',v==='list');
 $$('.seg button').forEach(b=>b.classList.toggle('on',b.dataset.view===v));store('termora-view',v)}
$$('.seg button').forEach(b=>b.addEventListener('click',()=>setView(b.dataset.view)));
setView(store('termora-view')||'grid');
// search
const q=$('#q');if(q){q.addEventListener('input',()=>{const t=q.value.trim().toLowerCase();let n=0;
 $$('.item').forEach(it=>{const show=!t||it.dataset.name.includes(t);it.hidden=!show;if(show)n++});
 $('#nomatch').hidden=n>0||!$$('.item').length})}
// viewer
const lb=$('#lb'),stage=$('#lb-stage');let gallery=[],idx=0;
function show(i){idx=(i+gallery.length)%gallery.length;const it=gallery[idx];
 stage.querySelectorAll('img,video').forEach(e=>{if(e.pause)e.pause();e.remove()});
 let el;if(it.dataset.kind==='video'){el=document.createElement('video');el.controls=true;el.autoplay=true;
 el.playsInline=true}else{el=document.createElement('img');el.alt=''}
 el.src=it.dataset.src;stage.prepend(el);$('#lb-title').textContent=it.dataset.title;$('#lb-dl').href=it.dataset.dl;
 $('#lb-count').textContent=gallery.length>1?(idx+1)+' / '+gallery.length:'';
 $('#lb-prev').hidden=$('#lb-next').hidden=gallery.length<2}
function open(it){gallery=$$('.item').filter(x=>!x.hidden&&(x.dataset.kind==='image'||x.dataset.kind==='video'));
 lb.hidden=false;document.body.style.overflow='hidden';show(gallery.indexOf(it))}
function close(){stage.querySelectorAll('img,video').forEach(e=>{if(e.pause)e.pause();e.remove()});lb.hidden=true;
 document.body.style.overflow=''}
$$('.item').forEach(it=>{if(it.dataset.kind==='image'||it.dataset.kind==='video'){
 it.querySelector('.hit').addEventListener('click',e=>{e.preventDefault();open(it)})}});
$('#lb-close').onclick=close;$('#lb-prev').onclick=()=>show(idx-1);$('#lb-next').onclick=()=>show(idx+1);
document.addEventListener('keydown',e=>{if(lb.hidden)return;if(e.key==='Escape')close();
 if(e.key==='ArrowLeft')show(idx-1);if(e.key==='ArrowRight')show(idx+1)});
let sx=null;stage.addEventListener('touchstart',e=>{sx=e.touches[0].clientX},{passive:true});
stage.addEventListener('touchend',e=>{if(sx===null)return;const dx=e.changedTouches[0].clientX-sx;sx=null;
 if(Math.abs(dx)>50&&gallery.length>1)show(idx+(dx<0?1:-1))});
// toast
function toast(t){const d=document.createElement('div');d.className='toast';d.textContent=t;document.body.append(d);
 setTimeout(()=>d.remove(),2600)}
// upload
const sheet=$('#sheet');if(!sheet)return;
const openSheet=()=>{sheet.hidden=false},closeSheet=()=>{sheet.hidden=true};
$('#fab').onclick=openSheet;$('#close-sheet').onclick=closeSheet;
sheet.addEventListener('click',e=>{if(e.target===sheet)closeSheet()});
const pick=$('#pick'),drop=$('#drop'),queue=[];let busy=false;
pick.addEventListener('change',()=>{add(pick.files);pick.value=''});
['dragenter','dragover'].forEach(t=>document.addEventListener(t,e=>{if(e.dataTransfer&&
 Array.from(e.dataTransfer.types||[]).includes('Files')){e.preventDefault();openSheet();drop.classList.add('over')}}));
['dragleave','drop'].forEach(t=>document.addEventListener(t,()=>drop.classList.remove('over')));
document.addEventListener('drop',e=>{if(e.dataTransfer&&e.dataTransfer.files.length){e.preventDefault();
 add(e.dataTransfer.files)}});
function add(files){for(const f of files){const row=document.createElement('div');row.className='job';
 row.innerHTML='<span class="n"></span><span class="s">Waiting…</span><div class="bar2"><i></i></div>';
 row.querySelector('.n').textContent=f.name;$('#jobs').prepend(row);queue.push([f,row])}next()}
function next(){if(busy||!queue.length)return;busy=true;const [f,row]=queue.shift(),s=row.querySelector('.s'),
 bar=row.querySelector('i');const x=new XMLHttpRequest();
 x.open('POST','{{BASE}}upload?name='+encodeURIComponent(f.name));
 x.upload.onprogress=e=>{if(e.lengthComputable){const p=Math.round(100*e.loaded/e.total);bar.style.width=p+'%';
  s.textContent=p+'%'}};
 const done=(ok,msg)=>{s.textContent=msg;s.className='s '+(ok?'ok':'err');if(ok)bar.style.width='100%';busy=false;
  if(ok&&!queue.length)toast('Sent to the PC ✓');next()};
 x.onload=()=>x.status===200?done(true,'Sent ✓'):done(false,x.responseText||'Failed');
 x.onerror=()=>done(false,'Connection lost');s.textContent='Uploading…';x.send(f)}
})();
</script></body></html>"""

# Shown at "/" to internet visitors who arrive without the secret part of the link.
_PLAIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Termora Share</title>
<style>:root{color-scheme:light dark}body{margin:0;min-height:100vh;display:grid;place-items:center;
font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0b1020;color:#e7ecf5}
@media (prefers-color-scheme:light){body{background:#f5f7fb;color:#0f172a}}
.card{max-width:420px;margin:24px;padding:28px;border-radius:20px;background:rgba(127,127,127,.12);text-align:center}
h1{font-size:21px;margin:0 0 8px}p{margin:0;opacity:.8}</style></head><body><div class="card">
<h1>Almost there</h1><p>Please open the link you were sent once more (or scan the QR code again) — it works now.</p>
</div></body></html>"""
