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
import socket
import threading
import time
import zipfile
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import quote, unquote, urlsplit, parse_qs

log = logging.getLogger(__name__)

DEFAULT_PORT = 8765
DEFAULT_MAX_UPLOAD = 8 * 1024 ** 3          # 8 GB
CHUNK = 256 * 1024
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_upload_name(name: str) -> str:
    """A safe Windows file name from a client-supplied one (no folders, no reserved names)."""
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip().strip(".")
    if not name:
        name = "file"
    stem, dot, ext = name.partition(".")
    if stem.upper() in _RESERVED:
        name = "_" + name
    return name[:180]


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


class LanShareServer:
    """Thread-based HTTP server. ``on_event(kind, info)`` is called from server threads."""

    def __init__(self, receive_dir: str | Path, on_event: Callable[[str, dict], None] | None = None):
        self.receive_dir = Path(receive_dir)
        self.on_event = on_event or (lambda *_: None)
        self.allow_uploads = True
        self.max_upload = DEFAULT_MAX_UPLOAD
        self.token = secrets.token_urlsafe(12)
        self._files: dict[str, SharedFile] = {}
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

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
        handler = type("Handler", (_Handler,), {"share": self})
        last: OSError | None = None
        for candidate in (port, 0):            # fall back to any free port
            try:
                httpd = ThreadingHTTPServer((host, candidate), handler)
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

    def stop(self) -> None:
        httpd, self._httpd = self._httpd, None
        if httpd:
            httpd.shutdown()
            httpd.server_close()
            log.info("LAN share stopped")

    def new_link(self) -> None:
        """Invalidate the current link (devices that had it lose access)."""
        self.token = secrets.token_urlsafe(12)


class _Handler(BaseHTTPRequestHandler):
    share: LanShareServer
    server_version = "Termora"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:   # the token never reaches the log
        msg = (fmt % args).replace(self.share.token, "<token>")
        log.debug("share %s %s", self.client_address[0], msg)

    # -- routing ----------------------------------------------------------------------------------------
    def _route(self) -> tuple[str, list[str], dict]:
        parts = urlsplit(self.path)
        segs = [unquote(s) for s in parts.path.split("/") if s]
        if not segs or not secrets.compare_digest(segs[0].encode(), self.share.token.encode()):
            return "", [], {}
        return "ok", segs[1:], parse_qs(parts.query)

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")

    def _send_simple(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self._common_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _not_found(self) -> None:
        self._send_simple(404, b"Not found")

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        ok, segs, query = self._route()
        if not ok:
            return self._not_found()
        if not segs:
            return self._send_simple(200, self._index_page().encode("utf-8"), "text/html; charset=utf-8")
        if segs[0] == "f" and len(segs) >= 2:
            f = self.share.get(segs[1])
            if not f or f.is_dir:
                return self._not_found()
            return self._send_file(f.path, f.name, download="dl" in query)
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
        if not self.share.allow_uploads:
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
                self.close_connection = True
                return self._send_simple(400, b"Upload interrupted")
            with self.share._lock:                 # unique name + rename atomically w.r.t. other uploads
                target = unique_path(folder, name)
                os.replace(part, target)
        except OSError as e:
            log.warning("LAN share upload failed: %s", e)
            return self._send_simple(500, b"Could not save the file on the PC")
        self.share.on_event("upload", {"name": target.name, "path": str(target), "size": length,
                                       "client": self.client_address[0]})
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
        self.share.on_event("download", {"name": zname, "client": self.client_address[0]})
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
                self.share.on_event("download", {"name": label or name, "client": self.client_address[0]})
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

    # -- page -------------------------------------------------------------------------------------------
    def _index_page(self) -> str:
        files = self.share.files()
        rows = []
        for f in files:
            name = html.escape(f.name)
            if f.is_dir:
                d = f"d/{quote(f.id)}/"
                rows.append(f'''<li><a class="row" href="{d}"><span class="ico">📁</span><span class="name">{name}</span>
<span class="size">Folder ›</span></a>
<div class="acts"><a class="btn" href="{d}">Open folder</a><a class="btn primary" href="z/{quote(f.id)}/">Download all (ZIP)</a></div></li>''')
                continue
            href = f"f/{quote(f.id)}/{quote(f.name)}"
            preview = ""
            if f.kind == "video":
                preview = f'<video controls preload="metadata" playsinline src="{href}"></video>'
            elif f.kind == "audio":
                preview = f'<audio controls preload="none" src="{href}"></audio>'
            elif f.kind == "image":
                preview = f'<a href="{href}"><img loading="lazy" src="{href}" alt=""></a>'
            rows.append(f'''<li><div class="meta"><span class="name">{name}</span>
<span class="size">{fmt_size(f.size)}</span></div>{preview}
<div class="acts"><a class="btn" href="{href}">Open</a><a class="btn primary" href="{href}?dl=1">Download</a></div></li>''')
        listing = "\n".join(rows) or '<p class="empty">Nothing is shared yet.</p>'
        upload = ""
        if self.share.allow_uploads:
            upload = f'''<section class="card"><h2>Send files to this PC</h2>
<label class="pick">Choose files<input id="pick" type="file" multiple></label>
<div id="up"></div><p class="hint">Limit {fmt_size(self.share.max_upload)} per file.</p></section>'''
        sub_text = f"{len(files)} item(s) shared from a PC on your network."
        return self._page("Termora Share", sub_text, f'<section class="card"><h2>Shared</h2><ul>{listing}</ul>'
                                                     f'</section>', upload)

    def _page(self, title: str, sub_text: str, body: str, upload: str = "") -> str:
        values = {"TITLE": html.escape(title), "SUB": html.escape(sub_text), "BODY": body, "UPLOAD": upload,
                  "BASE": "/" + quote(self.share.token) + "/"}
        # single pass: text inside file names is never treated as a placeholder
        return re.sub(r"\{\{(TITLE|SUB|BODY|UPLOAD|BASE)\}\}", lambda m: values[m.group(1)], _PAGE)

    def _folder_page(self, f: SharedFile, rel: list[str], folder: Path) -> str:
        base = f"/{quote(self.share.token)}/d/{quote(f.id)}/"
        crumbs = [f'<a href="/{quote(self.share.token)}/">Shared</a>', f'<a href="{base}">{html.escape(f.name)}</a>']
        for i, seg in enumerate(rel):
            href = base + "/".join(quote(s) for s in rel[:i + 1]) + "/"
            crumbs.append(f'<a href="{href}">{html.escape(seg)}</a>')
        items, truncated = list_folder(folder)
        rows = []
        for name, is_dir, size, _mtime in items:
            q = quote(name)
            esc = html.escape(name)
            if is_dir:
                rows.append(f'<li><a class="row" href="{q}/"><span class="ico">📁</span>'
                            f'<span class="name">{esc}</span><span class="size">›</span></a></li>')
                continue
            kind = kind_of(name)
            icon = {"video": "🎬", "image": "🖼️", "audio": "🎵", "text": "📄"}.get(kind, "📄")
            thumb = f'<img class="thumb" loading="lazy" src="{q}" alt="">' if kind == "image" else \
                f'<span class="ico">{icon}</span>'
            rows.append(f'<li><div class="row">{thumb}<a class="name" href="{q}">{esc}</a>'
                        f'<span class="size">{fmt_size(size)}</span>'
                        f'<a class="mini" href="{q}?dl=1" title="Download">⬇</a></div></li>')
        if truncated:
            rows.append(f'<li class="hint">Showing the first {MAX_LISTING} items. Use “Download all” for '
                        'everything.</li>')
        listing = "\n".join(rows) or '<p class="empty">This folder is empty.</p>'
        zip_href = f"/{quote(self.share.token)}/z/{quote(f.id)}/" + "".join(quote(s) + "/" for s in rel)
        body = (f'<nav class="crumbs">{" / ".join(crumbs)}</nav>'
                f'<div class="acts top"><a class="btn primary" href="{zip_href}">Download all (ZIP)</a></div>'
                f'<section class="card"><ul>{listing}</ul></section>')
        title = rel[-1] if rel else f.name
        return self._page(title, f"{len(items)} item(s)", body)


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{TITLE}}</title>
<style>
:root{color-scheme:light dark;--bg:#f4f6fb;--card:#fff;--text:#111827;--muted:#6b7280;--accent:#3b82f6;--line:#e5e7eb}
@media (prefers-color-scheme:dark){:root{--bg:#0b1020;--card:#141b2d;--text:#e5e7eb;--muted:#9ca3af;--line:#243049}}
*{box-sizing:border-box}body{margin:0;font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--text)}
main{max-width:760px;margin:0 auto;padding:18px 16px 40px}
h1{font-size:22px;margin:4px 0 2px}h2{font-size:17px;margin:0 0 10px}.sub{color:var(--muted);margin:0 0 18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;margin-bottom:14px}
ul{list-style:none;margin:0;padding:0}li{padding:12px 0;border-top:1px solid var(--line)}li:first-child{border-top:0}
.meta{display:flex;gap:10px;justify-content:space-between;align-items:baseline}.name{font-weight:600;word-break:break-all}
.size{color:var(--muted);white-space:nowrap;font-size:13px}
video,img{display:block;width:100%;max-height:60vh;object-fit:contain;background:#000;border-radius:10px;margin-top:10px}
audio{width:100%;margin-top:10px}
.acts{display:flex;gap:8px;margin-top:10px}.btn{flex:1;text-align:center;padding:10px;border-radius:10px;border:1px solid var(--line);color:var(--text);text-decoration:none;font-weight:600}
.btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
.pick{display:block;text-align:center;padding:14px;border:2px dashed var(--line);border-radius:12px;cursor:pointer;font-weight:600}
.pick input{display:none}.hint,.empty{color:var(--muted);font-size:13px}
.row{display:flex;align-items:center;gap:10px;color:var(--text);text-decoration:none;min-height:40px}
.row .name{flex:1;color:var(--text);text-decoration:none}.ico{font-size:22px;width:44px;text-align:center}
.thumb{width:44px;height:44px;object-fit:cover;border-radius:8px;margin:0;background:var(--line)}
.mini{padding:8px 12px;border:1px solid var(--line);border-radius:10px;text-decoration:none;color:var(--text)}
.crumbs{margin:0 0 12px;color:var(--muted);word-break:break-all}.crumbs a{color:var(--accent);text-decoration:none}
.acts.top{margin:0 0 14px}
.job{margin-top:10px;font-size:14px}.bar{height:6px;background:var(--line);border-radius:3px;overflow:hidden;margin-top:4px}
.bar i{display:block;height:100%;width:0;background:var(--accent)}.ok{color:#16a34a}.err{color:#dc2626}
</style></head><body><main>
<h1>{{TITLE}}</h1><p class="sub">{{SUB}}</p>
{{BODY}}
{{UPLOAD}}
</main><script>
const pick=document.getElementById('pick');
if(pick){pick.addEventListener('change',()=>{for(const f of pick.files)send(f);pick.value='';});}
function send(file){
  const box=document.createElement('div');box.className='job';
  const label=document.createElement('div');label.textContent=file.name;
  const bar=document.createElement('div');bar.className='bar';const fill=document.createElement('i');bar.appendChild(fill);
  box.appendChild(label);box.appendChild(bar);document.getElementById('up').appendChild(box);
  const x=new XMLHttpRequest();x.open('POST','{{BASE}}upload?name='+encodeURIComponent(file.name));
  x.upload.onprogress=e=>{if(e.lengthComputable)fill.style.width=(100*e.loaded/e.total)+'%';};
  x.onload=()=>{const s=document.createElement('div');
    if(x.status===200){s.className='ok';s.textContent='Sent ✓';fill.style.width='100%';}
    else{s.className='err';s.textContent='Failed: '+x.responseText;}box.appendChild(s);};
  x.onerror=()=>{const s=document.createElement('div');s.className='err';s.textContent='Connection lost';box.appendChild(s);};
  x.send(file);
}
</script></body></html>"""
