"""Share over the internet: agent output parsing, lifecycle, and the internet-visitor upload policy."""
from __future__ import annotations

import http.client
import json
import sys
import textwrap

import pytest

from app.services.lan_share import LanShareServer
from app.services.public_tunnel import (FAILED, RUNNING, STOPPED, Provider, PublicTunnel, available_providers,
                                        parse_line)

NGROK_URL = ('{"addr":{"Host":"127.0.0.1:8765","Scheme":"http"},"lvl":"info","msg":"started tunnel",'
             '"name":"command_line","obj":"tunnels","t":"2026-12-08T02:30:00+06:00",'
             '"url":"https://chase-legged-tributary.ngrok-free.dev"}')


def test_parse_ngrok_and_cloudflared_output():
    assert parse_line("ngrok", NGROK_URL) == ("https://chase-legged-tributary.ngrok-free.dev", None)
    assert parse_line("ngrok", '{"lvl":"info","msg":"client session established"}') == (None, None)
    url, err = parse_line("ngrok", '{"lvl":"eror","msg":"session closing","err":"failed to start: '
                                   'ERR_NGROK_108 limited to 1 simultaneous session"}')
    assert url is None and "already running somewhere else" in err
    _, err = parse_line("ngrok", "ERROR:  authentication failed: ERR_NGROK_4018")
    assert "add-authtoken" in err
    cf = "2026-12-08T02:30:00Z INF |  https://quiet-river-1234.trycloudflare.com                    |"
    assert parse_line("cloudflared", cf) == ("https://quiet-river-1234.trycloudflare.com", None)
    assert parse_line("cloudflared", "2026-12-08T02:30:00Z INF Starting tunnel") == (None, None)


def test_provider_detection_and_safe_ngrok_arguments():
    found = available_providers(lambda name: {"ngrok": r"C:\ngrok.exe"}.get(name))
    assert [p.key for p in found] == ["ngrok"]
    args = found[0].args(8765)
    assert args[:3] == [r"C:\ngrok.exe", "http", "127.0.0.1:8765"] and "--inspect=false" in args
    assert available_providers(lambda name: None) == []


AGENT = textwrap.dedent('''
    import json, sys, time
    if sys.argv[1] == "ok":
        print(json.dumps({"lvl": "info", "msg": "started tunnel", "url": "https://abc.ngrok-free.dev"}), flush=True)
        time.sleep(60)
    else:
        print(json.dumps({"lvl": "eror", "msg": "x", "err": "ERR_NGROK_4018 authentication failed"}), flush=True)
        sys.exit(1)
''')


@pytest.fixture
def fake_provider(tmp_path):
    script = tmp_path / "agent.py"
    script.write_text(AGENT, encoding="utf-8")

    class Fake(Provider):
        def args(self, port):
            return [sys.executable, str(script), self.note]
    return lambda mode: Fake("ngrok", "ngrok", sys.executable, mode)


def test_tunnel_lifecycle(qtbot, fake_provider, monkeypatch):
    checks = []
    monkeypatch.setattr(PublicTunnel, "probe", staticmethod(lambda url, timeout=8: checks.append(url) or
                                                            len(checks) >= 2))
    t = PublicTunnel()
    seen = []
    t.state_changed.connect(lambda s, m: seen.append((s, m)))
    t.start(fake_provider("ok"), 8765)
    qtbot.waitUntil(lambda: t.state == RUNNING, timeout=15000)
    assert t.url == "https://abc.ngrok-free.dev" and t.active
    assert len(checks) == 2, "RUNNING only after the public link answered"
    assert any("Almost ready" in m for s, m in seen if s == "starting")
    t.stop()
    qtbot.waitUntil(lambda: t.state == STOPPED, timeout=10000)
    assert t.url == "" and not t.active

    states = []
    t.state_changed.connect(lambda s, m: states.append((s, m)))
    t.start(fake_provider("fail"), 8765)
    qtbot.waitUntil(lambda: t.state == FAILED, timeout=15000)
    assert "add-authtoken" in states[-1][1]


def _post(port, path, xff=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"X-Forwarded-For": xff} if xff else {}
    c.request("POST", path, body=b"data", headers=headers)
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, body


def test_internet_visitors_cannot_upload_unless_allowed(tmp_path):
    events = []
    srv = LanShareServer(tmp_path / "in", lambda k, i: events.append(i))
    srv.allow_uploads = True            # off by default since M6
    srv.start(port=0, host="127.0.0.1")
    try:
        # M5: internet visitors are whoever arrives through the tunnel's own loopback listener
        public = srv.start_public()
        up = f"/{srv.token}/upload?name=a.txt"
        pup = f"/{srv.public_token}/upload?name=a.txt"           # the internet link has its own secret
        assert _post(public, pup, xff="203.0.113.50")[0] == 403, "internet visitor (via tunnel agent)"
        c = http.client.HTTPConnection("127.0.0.1", public, timeout=10)
        c.request("GET", f"/{srv.public_token}/", headers={"X-Forwarded-For": "203.0.113.50"})
        page = c.getresponse().read().decode()
        assert 'id="fab"' not in page, "no Send button for internet visitors"
        srv.stop_public()
        assert _post(srv.port, up)[0] == 200, "LAN visitors still can"
        public = srv.start_public()
        srv.allow_public_uploads = True
        status, body = _post(public, f"/{srv.public_token}/upload?name=a.txt", xff="203.0.113.50")
        assert status == 200 and events[-1]["client"] == "203.0.113.50 (internet)"
    finally:
        srv.stop()


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring):
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    ctx = AppContext(tmp_path / "p.db", credentials=CredentialStore("PubTest"), openssh=detect(probe_version=False))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    yield w.pages["share"]
    w.shutdown()
    ctx.close()


def test_page_offers_the_internet_link_and_qr(page, monkeypatch):
    import app.ui.pages.share_page as sp
    shown = []
    monkeypatch.setattr(sp, "show_error", lambda *a: shown.append(a))
    page.server.start(port=0, host="127.0.0.1")
    page._refresh_link()
    assert not page.current_url().startswith("https://")
    page.tunnel.url, page.tunnel.state = "https://abc.ngrok-free.dev", RUNNING
    page.tunnel.provider = Provider("ngrok", "ngrok", "ngrok", "")
    page._tunnel_changed(RUNNING, page.tunnel.url)
    assert page.address.currentData() == "public"
    assert page.current_url() == f"https://abc.ngrok-free.dev/{page.server.public_token}/"
    assert page.server.token not in page.current_url(), "the LAN secret never goes through the tunnel"
    assert page.url.text() == page.current_url() and not page.qr.pixmap().isNull()
    assert page._net_timer.isActive(), "auto-stop timer runs"
    assert not page.provider.isEnabled()
    page.tunnel.state, page.tunnel.url = STOPPED, ""
    page._tunnel_changed(STOPPED, "")
    assert page.address.findData("public") < 0 and not page._net_timer.isActive()


def test_setup_helpers(tmp_path):
    from app.services.public_tunnel import install_command, ngrok_token_configured, save_ngrok_token
    assert install_command("cloudflared").startswith("winget install --id Cloudflare.cloudflared -e")
    assert "ngrok.ngrok" in install_command("ngrok")
    cfg = tmp_path / "ngrok.yml"
    cfg.write_text('version: "3"\nagent:\n    authtoken: abc123\n')
    assert ngrok_token_configured([str(cfg)])
    cfg.write_text('version: "3"\nagent: {}\n')
    assert not ngrok_token_configured([str(cfg), str(tmp_path / "missing.yml")])
    with pytest.raises(ValueError):
        save_ngrok_token("ngrok", "not a token; rm -rf /")


def test_settings_tab_shows_status(qtbot, page, monkeypatch):
    from app.services import public_tunnel as ptm
    panel = page.shell.pages["settings"].tunnel_setup
    panel._apply({"cloudflared": {"exe": None, "version": "", "token": True},
                  "ngrok": {"exe": r"C:\ngrok.exe", "version": "3.39.11-msix-stable", "token": False}})
    assert panel.cf_status.text() == "Not installed" and panel.ng_status.text() == "Needs authtoken"
    assert panel.ng_steps[0].badge.text() == "✓" and panel.ng_steps[2].badge.text() == "3"
    assert panel.token.isEnabled() and panel.cf_install.property("variant") == "primary"
    panel._apply({"cloudflared": {"exe": r"C:\cf.exe", "version": "2026.12.0", "token": True},
                  "ngrok": {"exe": r"C:\ngrok.exe", "version": "3.39.11-msix-stable", "token": True}})
    assert panel.cf_status.text() == "Ready · v2026.12.0" and panel.ng_status.text() == "Ready · v3.39.11"
    assert all(s.badge.text() == "✓" for s in panel.ng_steps)


def test_localxpose_provider(tmp_path):
    from app.services import public_tunnel as ptm
    line = "\x1b[32m✓\x1b[0m Tunneling http://abc123.us.loclx.io --> 127.0.0.1:8765"
    assert parse_line("loclx", line) == ("https://abc123.us.loclx.io", None)
    assert parse_line("loclx", "https://Zed-9.loclx.io")[0] == "https://zed-9.loclx.io"
    _, err = parse_line("loclx", "Error: unauthorized, please login first")
    assert "log in once" in err
    assert parse_line("loclx", "Creating HTTP tunnel...") == (None, None)

    exe = tmp_path / "loclx.exe"
    exe.write_bytes(b"MZ")
    assert ptm.looks_like_loclx(str(exe)) and not ptm.looks_like_loclx(str(tmp_path / "evil.exe"))
    ptm.set_custom_agent_path("loclx", str(exe))
    try:
        found = {p.key: p for p in available_providers()}
        assert found["loclx"].exe == str(exe) and found["loclx"].name == "LocalXpose"
        assert found["loclx"].args(8765) == [str(exe), "tunnel", "--raw-mode", "http", "--to", "127.0.0.1:8765"]
    finally:
        ptm.set_custom_agent_path("loclx", None)
    assert "loclx" not in {p.key for p in available_providers(lambda n: None)}


def test_settings_tab_localxpose_states(qtbot, page):
    panel = page.shell.pages["settings"].tunnel_setup
    base = {"cloudflared": {"exe": None, "version": "", "token": True},
            "ngrok": {"exe": None, "version": "", "token": False}}
    panel._apply({**base, "loclx": {"exe": None, "version": "", "token": False}})
    assert panel.lx_status.text() == "Not set up" and not panel.lx_login.isEnabled()
    panel._apply({**base, "loclx": {"exe": r"C:\tools\loclx.exe", "version": "", "token": False}})
    assert panel.lx_status.text() == "Needs login" and panel.lx_login.isEnabled()
    assert panel.lx_steps[0].badge.text() == "✓" and panel.lx_steps[2].badge.text() == "3"
    panel._apply({**base, "loclx": {"exe": r"C:\tools\loclx.exe", "version": "3.1.0", "token": True}})
    assert panel.lx_status.text() == "Ready · v3.1.0" and all(s.badge.text() == "✓" for s in panel.lx_steps)


def test_localxpose_real_output_line():
    real = "\x1b[?25l2026/12/08 10:51:02 (http, us) nfgyfsymua.loclx.io => [running]"
    assert parse_line("loclx", real) == ("https://nfgyfsymua.loclx.io", None)
    url, err = parse_line("loclx", "2026/12/08 10:51:02 (http, us) x.loclx.io => [error: tunnel limit reached]")
    assert url is None and "tunnel limit" in err


def test_visit_notice_redirect_back_to_secret_link(tmp_path):
    srv = LanShareServer(tmp_path / "in")
    srv.start(port=0, host="127.0.0.1")
    try:
        def get(path, headers, port=None):
            c = http.client.HTTPConnection("127.0.0.1", port or srv.port, timeout=10)
            c.request("GET", path, headers=headers)
            r = c.getresponse()
            body = r.read().decode()
            c.close()
            return r, body
        host = "abc.loclx.io"
        public = srv.start_public()            # internet visitors arrive on the tunnel's listener (M5)
        tunnel = {"Host": host, "X-Forwarded-For": "203.0.113.9"}
        tok = srv.public_token                 # the internet link's own secret
        r, _ = get("/", {**tunnel, "Referer": f"https://{host}/{tok}/d/xyz/"}, public)
        assert r.status == 302 and r.getheader("Location") == f"/{tok}/d/xyz/"
        for bad_ref in (f"https://evil.example/{tok}/", f"https://{host}/wrongtoken/",
                        f"https://{host}/{srv.token}/", ""):
            r, body = get("/", {**tunnel, "Referer": bad_ref} if bad_ref else tunnel, public)
            assert r.status == 200 and "Almost there" in body and tok not in body and srv.token not in body
        srv.stop_public()
        r, _ = get("/", {"Host": "192.168.0.103:8765"})
        assert r.status == 404, "LAN visitors without the link still get a bare 404"
    finally:
        srv.stop()


def test_internet_decision_is_by_listener_never_by_headers(tmp_path):
    """M5: X-Forwarded-For neither makes a LAN visitor public nor a tunnel visitor local."""
    srv = LanShareServer(tmp_path / "in")
    srv.allow_uploads = True
    srv.start(port=0, host="127.0.0.1")
    try:
        up = f"/{srv.token}/upload?name=a.txt"
        public = srv.start_public()
        assert srv.public_running and public != srv.port
        pup = f"/{srv.public_token}/upload?name=a.txt"
        for xff in (None, "192.168.0.50", "127.0.0.1"):
            assert _post(public, pup, xff=xff)[0] == 403, f"public listener, XFF={xff}"
        # while internet sharing is on, loopback clients of the LAN listener count as internet visitors too
        assert _post(srv.port, up)[0] == 403
        srv.stop_public()
        assert not srv.public_running
        assert _post(srv.port, up, xff="203.0.113.7")[0] == 200, "a forged header doesn't make a LAN visitor public"
        with pytest.raises(OSError):
            c = http.client.HTTPConnection("127.0.0.1", public, timeout=2)
            c.request("GET", "/")
            c.getresponse()
    finally:
        srv.stop()
    assert not srv.public_running


def test_public_listener_is_loopback_only(tmp_path):
    srv = LanShareServer(tmp_path / "in")
    srv.start(port=0, host="127.0.0.1")
    try:
        srv.start_public()
        assert srv._public_httpd.server_address[0] == "127.0.0.1"
    finally:
        srv.stop()



def test_internet_link_has_its_own_token_rotated_each_time(tmp_path):
    """Info item: the LAN secret never works through the tunnel, and every internet session gets a new link."""
    srv = LanShareServer(tmp_path / "in")
    srv.start(port=0, host="127.0.0.1")
    try:
        public = srv.start_public()
        first = srv.public_token
        assert first != srv.token

        def status(port, token):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", f"/{token}/")
            r = c.getresponse()
            r.read()
            c.close()
            return r.status
        assert status(public, first) == 200
        assert status(public, srv.token) == 404, "the LAN link does not open through the tunnel"
        assert status(srv.port, first) == 404, "the internet link does not open on the LAN listener"
        srv.stop_public()
        public = srv.start_public()
        assert srv.public_token != first and status(public, first) == 404
        srv.new_link()
        assert status(public, srv.public_token) == 200
    finally:
        srv.stop()


def test_ngrok_start_never_carries_the_authtoken(monkeypatch):
    """Info item: the token is stored once by `ngrok config add-authtoken`; starting a tunnel never passes it."""
    monkeypatch.setenv("NGROK_AUTHTOKEN", "2abcDEFghiJKLmnoPQRstuVWXyz_0123456789ABCDEFGH")
    args = Provider("ngrok", "ngrok", "ngrok", "").args(8765)
    assert args[:3] == ["ngrok", "http", "127.0.0.1:8765"]
    assert not any("authtoken" in a.lower() or "2abcDEF" in a for a in args)
