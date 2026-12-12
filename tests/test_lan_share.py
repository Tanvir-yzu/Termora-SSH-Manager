"""LAN Share web server: secret link, streaming with Range (video seeking), uploads, and the safety rules."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
from urllib.parse import quote

import pytest

from app.services.lan_share import LanShareServer, safe_upload_name, unique_path


@pytest.fixture
def share(tmp_path):
    events = []
    srv = LanShareServer(tmp_path / "received", lambda k, i: events.append((k, i)))
    srv.start(port=0, host="127.0.0.1")
    srv._events = events
    yield srv
    srv.stop()


def req(srv, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r, data


def test_token_required_and_only_shared_files_served(share, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("do not leak")
    video = tmp_path / "Tom & Jerry's movie.mp4"
    video.write_bytes(bytes(range(256)) * 40)
    f = share.add(video)
    for path in ("/", "/wrong/", f"/wrong/f/{f.id}/x", "/../", f"/{share.token}x/"):
        r, body = req(share, "GET", path)
        assert r.status == 404 and b"movie" not in body
    r, body = req(share, "GET", f"/{share.token}/")
    page = body.decode()
    assert r.status == 200 and "Tom &amp; Jerry&#x27;s movie.mp4" in page and 'data-kind="video"' in page, "names are HTML-escaped"
    assert "secret.txt" not in page
    # ids are opaque; paths in the URL are never used to find files
    for path in (f"/{share.token}/f/{quote(str(secret))}", f"/{share.token}/f/../../secret.txt",
                 f"/{share.token}/f/nope/secret.txt"):
        assert req(share, "GET", path)[0].status == 404
    r, data = req(share, "GET", f"/{share.token}/list")
    assert json.loads(data) == [{"id": f.id, "name": video.name, "size": 10240, "kind": "video"}]


def test_streaming_supports_range_requests(share, tmp_path):
    video = tmp_path / "clip.mp4"
    payload = bytes(range(256)) * 400
    video.write_bytes(payload)
    f = share.add(video)
    url = f"/{share.token}/f/{f.id}/clip.mp4"
    r, data = req(share, "GET", url)
    assert r.status == 200 and data == payload and r.getheader("Accept-Ranges") == "bytes"
    assert r.getheader("Content-Type") == "video/mp4" and "sandbox" in r.getheader("Content-Security-Policy")
    assert r.getheader("X-Content-Type-Options") == "nosniff"
    r, data = req(share, "GET", url, headers={"Range": "bytes=1000-1999"})
    assert r.status == 206 and data == payload[1000:2000]
    assert r.getheader("Content-Range") == f"bytes 1000-1999/{len(payload)}"
    r, data = req(share, "GET", url, headers={"Range": "bytes=-100"})
    assert r.status == 206 and data == payload[-100:]
    r, data = req(share, "GET", url, headers={"Range": "bytes=50000-"})
    assert r.status == 206 and data == payload[50000:]
    r, _ = req(share, "GET", url, headers={"Range": f"bytes={len(payload) + 5}-"})
    assert r.status == 416
    r, data = req(share, "GET", url + "?dl=1")
    assert r.getheader("Content-Disposition").startswith("attachment") and data == payload
    r, data = req(share, "HEAD", url)
    assert r.status == 200 and data == b"" and r.getheader("Content-Length") == str(len(payload))
    assert ("download", {"name": "clip.mp4", "client": "127.0.0.1"}) in share._events


def test_uploads_are_sanitised_unique_and_limited(share, tmp_path):
    share.allow_uploads = True          # off by default since M6
    up = f"/{share.token}/upload?name="
    r, data = req(share, "POST", up + quote("../../evil.txt"), body=b"one")
    assert r.status == 200 and json.loads(data) == {"saved": "evil.txt"}
    received = tmp_path / "received"
    assert (received / "evil.txt").read_bytes() == b"one" and not (tmp_path / "evil.txt").exists()
    r, data = req(share, "POST", up + "evil.txt", body=b"two")
    assert json.loads(data) == {"saved": "evil (2).txt"}, "never overwrites"
    assert (received / "evil.txt").read_bytes() == b"one"
    assert req(share, "POST", up + "CON", body=b"x")[1] == b'{"saved": "_CON"}'
    assert not list(received.glob("*.part")) and not list(received.glob(".*.part"))
    upload = [i for k, i in share._events if k == "upload"]
    assert upload[0]["name"] == "evil.txt" and upload[0]["size"] == 3

    share.max_upload = 10
    assert req(share, "POST", up + "big.bin", body=b"x" * 11)[0].status == 413
    share.allow_uploads = False
    assert req(share, "POST", up + "a.txt", body=b"x")[0].status == 403
    assert req(share, "POST", "/wrong/upload?name=a", body=b"x")[0].status == 404


def test_new_link_revokes_old_one(share, tmp_path):
    old = share.token
    share.new_link()
    assert req(share, "GET", f"/{old}/")[0].status == 404
    assert req(share, "GET", f"/{share.token}/")[0].status == 200


def test_name_helpers(tmp_path):
    assert safe_upload_name(r"C:\Users\x\photo.jpg") == "photo.jpg"
    assert safe_upload_name('a<b>:"c|?*.png') == "a_b___c___.png"
    assert safe_upload_name("...") == "file" and safe_upload_name("nul.txt") == "_nul.txt"
    (tmp_path / "a.txt").write_text("x")
    assert unique_path(tmp_path, "a.txt").name == "a (2).txt"
    assert unique_path(tmp_path, "b.txt").name == "b.txt"


def test_stopped_server_is_unreachable(tmp_path):
    srv = LanShareServer(tmp_path)
    port = srv.start(port=0, host="127.0.0.1")
    srv.stop()
    with pytest.raises(OSError):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        c.request("GET", "/")
        c.getresponse()


def test_wifi_is_preferred_over_vpn_adapters():
    from app.services.lan_share import _rank
    wifi = _rank("Wi-Fi", "wifi", "192.168.0.103")
    assert wifi < _rank("Ethernet", "ethernet", "192.168.1.5")
    for name in ("Karing TUN Network Adapter", "vEthernet (WSL)", "Tailscale", "OpenVPN TAP-Windows6"):
        assert _rank(name, "unknown", "10.20.0.1") > wifi + 50, name


# -- folders --------------------------------------------------------------------------------------------
import io
import subprocess
import sys
import zipfile


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "Holiday 2026"
    (root / "Day 1" / "Beach").mkdir(parents=True)
    (root / "Day 1" / "clip.mp4").write_bytes(b"v" * 5000)
    (root / "Day 1" / "Beach" / "sun & sea.jpg").write_bytes(b"\xff\xd8jpg")
    (root / "notes.txt").write_text("hello")
    (root / ".secret").write_text("dotfile")
    if sys.platform == "win32":             # Linux has no hidden attribute; ".secret" covers dotfiles there
        hidden = root / "hidden.txt"
        hidden.write_text("hidden")
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 0x2)
    outside = tmp_path / "private"
    outside.mkdir()
    (outside / "passwords.txt").write_text("top secret")
    import os
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "escape"), str(outside)], capture_output=True)
        assert os.path.isjunction(root / "escape"), "a real junction pointing outside the shared folder"
    else:
        os.symlink(outside, root / "escape")
        assert os.path.islink(root / "escape"), "a real symlink pointing outside the shared folder"
    return root


def test_shared_folder_can_be_browsed(share, tree):
    f = share.add(tree)
    assert f.is_dir and f.kind == "folder"
    r, body = req(share, "GET", f"/{share.token}/")
    page = body.decode()
    assert "Holiday 2026" in page and f"d/{f.id}/" in page and f"z/{f.id}/" in page
    r, body = req(share, "GET", f"/{share.token}/d/{f.id}/")
    page = body.decode()
    assert r.status == 200 and "Day 1" in page and "notes.txt" in page
    for invisible in (".secret", "hidden.txt", "escape", "passwords"):
        assert invisible not in page, invisible
    # folder URL without the trailing slash redirects so relative links work
    r, _ = req(share, "GET", f"/{share.token}/d/{f.id}/Day%201")
    assert r.status == 301 and r.getheader("Location").endswith("/Day%201/")
    r, body = req(share, "GET", f"/{share.token}/d/{f.id}/Day%201/Beach/")
    assert "sun &amp; sea.jpg" in body.decode() and "Day 1</a>" in body.decode(), "breadcrumbs"
    r, data = req(share, "GET", f"/{share.token}/d/{f.id}/Day%201/clip.mp4", headers={"Range": "bytes=10-19"})
    assert r.status == 206 and data == b"v" * 10 and r.getheader("Content-Type") == "video/mp4"
    r, data = req(share, "GET", f"/{share.token}/d/{f.id}/notes.txt?dl=1")
    assert data == b"hello" and r.getheader("Content-Disposition").startswith("attachment")


@pytest.mark.parametrize("path", [
    "../private/passwords.txt", "..%2Fprivate%2Fpasswords.txt", "Day%201%2F..%2F..%2Fprivate%2Fpasswords.txt",
    "%2E%2E/private/passwords.txt", "..%5Cprivate%5Cpasswords.txt", "escape/passwords.txt", "escape/",
    "hidden.txt", ".secret", "notes.txt:secret", "notes.txt%3A%3A%24DATA", "C:%5CWindows%5Cwin.ini",
    "nope.txt",
])
def test_folder_paths_cannot_escape_or_reveal_hidden_files(share, tree, path):
    f = share.add(tree)
    r, body = req(share, "GET", f"/{share.token}/d/{f.id}/{path}")
    assert r.status == 404 and b"top secret" not in body and b"hidden" not in body
    assert req(share, "GET", f"/{share.token}/z/{f.id}/{path}")[0].status == 404


def test_folder_downloads_as_zip(share, tree):
    f = share.add(tree)
    r, data = req(share, "GET", f"/{share.token}/z/{f.id}/")
    assert r.status == 200 and r.getheader("Content-Type") == "application/zip"
    assert "Holiday 2026.zip" in r.getheader("Content-Disposition")
    zf = zipfile.ZipFile(io.BytesIO(data))
    assert sorted(zf.namelist()) == ["Day 1/Beach/sun & sea.jpg", "Day 1/clip.mp4", "notes.txt"], \
        "no hidden files, no junction contents"
    assert zf.read("Day 1/clip.mp4") == b"v" * 5000 and zf.testzip() is None
    r, data = req(share, "GET", f"/{share.token}/z/{f.id}/Day%201/Beach/")
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["sun & sea.jpg"]
    assert ("download", {"name": "Holiday 2026.zip", "client": "127.0.0.1"}) in share._events


def test_folder_items_are_not_served_as_files_and_drives_are_refused(share, tree):
    f = share.add(tree)
    assert req(share, "GET", f"/{share.token}/f/{f.id}/x")[0].status == 404
    with pytest.raises(ValueError):
        share.add(Path(tree.anchor))


def test_photo_thumbnails_are_small_and_follow_the_same_rules(qapp, share, tree):
    from PySide6.QtGui import QColor, QImage
    big = QImage(3000, 2000, QImage.Format_RGB32)
    big.fill(QColor("#3b82f6"))
    big.save(str(tree / "Day 1" / "photo.jpg"), "JPEG", 95)
    f = share.add(tree)
    r, data = req(share, "GET", f"/{share.token}/t/{f.id}/Day%201/photo.jpg")
    assert r.status == 200 and r.getheader("Content-Type") == "image/jpeg"
    thumb = QImage.fromData(data)
    assert max(thumb.width(), thumb.height()) <= 540 and len(data) < (tree / "Day 1" / "photo.jpg").stat().st_size
    for bad in ("notes.txt", "../private/passwords.txt", "hidden.txt", "Day%201/clip.mp4"):
        assert req(share, "GET", f"/{share.token}/t/{f.id}/{bad}")[0].status == 404, bad
    page = req(share, "GET", f"/{share.token}/d/{f.id}/Day%201/")[1].decode()
    assert f"/t/{f.id}/Day%201/photo.jpg" in page, "grid uses thumbnails"
    r, _ = req(share, "GET", f"/{share.token}/")
    assert "default-src 'none'" in r.getheader("Content-Security-Policy")



# ----------------------------------------------------------------------------------------- M6: received files
def test_uploads_are_off_by_default(tmp_path, memory_keyring):
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    srv = LanShareServer(tmp_path / "received")
    assert srv.allow_uploads is False
    srv.start(port=0, host="127.0.0.1")
    try:
        assert req(srv, "POST", f"/{srv.token}/upload?name=a.txt", body=b"x")[0].status == 403
    finally:
        srv.stop()
    ctx = AppContext(tmp_path / "s.db", credentials=CredentialStore("ShareDefault"), openssh=detect(probe_version=False))
    try:
        assert ctx.settings.get("share_allow_uploads") is False          # new install
        ctx.settings.set("share_allow_uploads", True)                    # an existing user's saved choice
        ctx.settings.reload()
        assert ctx.settings.get("share_allow_uploads") is True
    finally:
        ctx.close()


@pytest.mark.parametrize("name,expected", [
    ("evil.lnk", "evil.lnk.txt"), ("Report.PDF.exe", "Report.PDF.exe.txt"), ("a.URL", "a.URL.txt"),
    ("x.library-ms", "x.library-ms.txt"), ("y.search-ms", "y.search-ms.txt"), ("s.scf", "s.scf.txt"),
    ("run.ps1", "run.ps1.txt"), ("b.bat", "b.bat.txt"), ("c.cmd", "c.cmd.txt"), ("d.com", "d.com.txt"),
    ("v.vbs", "v.vbs.txt"), ("j.js", "j.js.txt"), ("j.jse", "j.jse.txt"), ("w.wsf", "w.wsf.txt"),
    ("h.hta", "h.hta.txt"), ("i.msi", "i.msi.txt"), ("r.reg", "r.reg.txt"), ("desktop.ini", "desktop.ini.txt"),
    ("Desktop.INI", "Desktop.INI.txt"), ("evil.exe.", "evil.exe.txt"), ("photo.jpg", "photo.jpg"),
    ("notes.json", "notes.json"),
])
def test_risky_received_names_get_txt(name, expected):
    assert safe_upload_name(name) == expected


def test_received_file_is_saved_with_txt_and_mark_of_the_web(share, tmp_path):
    import sys
    share.allow_uploads = True
    r, data = req(share, "POST", f"/{share.token}/upload?name=invoice.lnk", body=b"payload")
    assert r.status == 200 and json.loads(data) == {"saved": "invoice.lnk.txt"}
    target = tmp_path / "received" / "invoice.lnk.txt"
    assert target.read_bytes() == b"payload"
    if sys.platform == "win32":
        with open(f"{target}:Zone.Identifier", encoding="ascii", newline="") as f:
            assert f.read() == "[ZoneTransfer]\r\nZoneId=3\r\n"


def test_mark_of_the_web_failure_is_ignored(tmp_path, monkeypatch):
    import builtins

    from app.services import lan_share
    real_open = builtins.open

    def no_streams(path, *a, **k):
        if str(path).endswith(":Zone.Identifier"):
            raise OSError("no alternate data streams on this drive")
        return real_open(path, *a, **k)
    monkeypatch.setattr(builtins, "open", no_streams)
    f = tmp_path / "x.txt"
    f.write_text("x")
    lan_share.mark_from_internet(f)          # must not raise


# ----------------------------------------------------------------------------------------- L2: upload limits
def test_upload_refused_when_the_disk_would_get_too_full(share, tmp_path, monkeypatch):
    from collections import namedtuple

    from app.services import lan_share
    share.allow_uploads = True
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(lan_share.shutil, "disk_usage", lambda p: usage(10 * 1024 ** 3, 0, 1024 ** 3 + 5))
    up = f"/{share.token}/upload?name="
    assert req(share, "POST", up + "small.bin", body=b"x" * 5)[0].status == 200
    r, data = req(share, "POST", up + "big.bin", body=b"x" * 6)
    assert r.status == 507 and b"free space" in data
    assert not (tmp_path / "received" / "big.bin").exists()


def test_upload_quota_per_sharing_session(tmp_path):
    srv = LanShareServer(tmp_path / "received")
    srv.allow_uploads = True
    srv.upload_quota = 10
    srv.start(port=0, host="127.0.0.1")
    try:
        up = f"/{srv.token}/upload?name="
        assert req(srv, "POST", up + "a.bin", body=b"x" * 6)[0].status == 200
        r, data = req(srv, "POST", up + "b.bin", body=b"x" * 6)
        assert r.status == 413 and b"limit" in data
        assert req(srv, "POST", up + "c.bin", body=b"x" * 4)[0].status == 200, "the rest of the quota is usable"
        assert srv.received_bytes == 10
    finally:
        srv.stop()
    srv.start(port=0, host="127.0.0.1")              # a new session starts with a fresh quota
    try:
        assert srv.received_bytes == 0
        assert req(srv, "POST", f"/{srv.token}/upload?name=d.bin", body=b"x" * 6)[0].status == 200
    finally:
        srv.stop()


def test_concurrent_uploads_are_capped(share):
    from app.services.lan_share import MAX_PARALLEL_UPLOADS
    share.allow_uploads = True
    assert MAX_PARALLEL_UPLOADS == 4
    for _ in range(MAX_PARALLEL_UPLOADS):                     # four uploads in progress
        assert share._upload_slots.acquire(blocking=False)
    try:
        r, _ = req(share, "POST", f"/{share.token}/upload?name=x.bin", body=b"x")
        assert r.status == 503 and share.received_bytes == 0, "refused and the quota was given back"
    finally:
        for _ in range(MAX_PARALLEL_UPLOADS):
            share._upload_slots.release()
    assert req(share, "POST", f"/{share.token}/upload?name=x.bin", body=b"x")[0].status == 200


def _idle_connections_are_capped(server_cls, start, port_of, stop):
    """L3: with every slot taken by idle sockets, the next connection is closed at once."""
    import socket
    import time
    old = server_cls.max_connections
    server_cls.max_connections = 2
    try:
        srv = start()
        try:
            idle = [socket.create_connection(("127.0.0.1", port_of(srv)), timeout=5) for _ in range(2)]
            time.sleep(0.3)                                    # let the server accept both
            extra = socket.create_connection(("127.0.0.1", port_of(srv)), timeout=5)
            extra.settimeout(5)
            assert extra.recv(1) == b"", "the extra connection was closed by the server"
            extra.close()
            for s in idle:
                s.close()
            time.sleep(0.3)                                    # slots come back when requests end
            ok = socket.create_connection(("127.0.0.1", port_of(srv)), timeout=5)
            ok.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            ok.settimeout(5)
            assert ok.recv(12).startswith(b"HTTP/1."), "a free slot serves requests again"
            ok.close()
        finally:
            stop(srv)
    finally:
        server_cls.max_connections = old


# ----------------------------------------------------------------------------------- L3: timeouts and connection cap
def test_handlers_have_a_socket_timeout():
    from app.services import lan_share
    assert lan_share._Handler.timeout == 30


def test_lan_share_caps_concurrent_connections(tmp_path):
    from app.services import lan_share

    def start():
        srv = LanShareServer(tmp_path / "in")
        srv.start(port=0, host="127.0.0.1")
        return srv
    _idle_connections_are_capped(lan_share._QuietServer, start, lambda s: s.port, lambda s: s.stop())


# ----------------------------------------------------------------------------------------- L12: Windows names
@pytest.mark.parametrize("name,expected", [
    ("report.pdf. . ", "report.pdf"),
    ("evil.exe. ", "evil.exe.txt"),                 # trailing dot/space would otherwise hide ".exe"
    ("CON .txt", "_CON .txt"),
    ("con", "_con"),
    ("CONIN$", "_CONIN$"), ("conout$.log", "_conout$.log"),
    ("COM\u00b9", "_COM\u00b9"), ("lpt\u00b2.txt", "_lpt\u00b2.txt"), ("COM\u00b3.dat", "_COM\u00b3.dat"),
    ("COM10.txt", "COM10.txt"), ("console.txt", "console.txt"),
])
def test_windows_reserved_names_and_trailing_dots(name, expected):
    assert safe_upload_name(name) == expected


def test_truncation_never_leaves_a_trailing_dot():
    name = "a" * 179 + ". .bin"
    out = safe_upload_name(name)
    assert not out.endswith((".", " ")) and len(out) <= 180



NEW_RISKY = (".scr", ".pif", ".cpl", ".jar", ".vbe", ".chm", ".msc", ".appref-ms", ".application",
             ".settingcontent-ms", ".gadget", ".ps1xml", ".psm1", ".psd1", ".msp", ".mst", ".cab", ".appx",
             ".msix", ".appxbundle", ".msixbundle", ".xll", ".wsh")


@pytest.mark.parametrize("suffix", NEW_RISKY + (".exe", ".lnk", ".reg"))
def test_risky_received_types_get_txt_appended(suffix):
    """M6 follow-up: these open or run something when double-clicked, so they are saved as text."""
    assert safe_upload_name("report" + suffix) == "report" + suffix + ".txt"
    assert safe_upload_name("REPORT" + suffix.upper()) == "REPORT" + suffix.upper() + ".txt", "case-insensitive"


@pytest.mark.parametrize("name", ["photo.jpg", "notes.txt", "archive.zip", "song.mp3", "script.jsx"])
def test_safe_received_types_are_left_alone(name):
    assert safe_upload_name(name) == name
