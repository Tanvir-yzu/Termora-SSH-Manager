"""Native SSH in a real SSH pane: password from the keyring, strict known_hosts, accept-new, errors."""
from __future__ import annotations

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.models.models import AuthMethod, Server
from app.security.credentials import CredentialStore
from app.terminal.engine.native_ssh import NativeSshParams, available, params_for
from app.terminal.engine.rust_backend import RustBackend
from tests.integration.fake_sshd import FakeSSHServer

MOD = RustBackend()._load()
pytestmark = pytest.mark.skipif(not available(MOD), reason="native engine with ssh is not installed")
PW = "pane-Secret-77"


@pytest.fixture
def server(tmp_path):
    srv = FakeSSHServer(tmp_path / "root", password=PW).start()
    yield srv
    srv.stop()


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring, server):
    ctx = AppContext(tmp_path / "n.db", credentials=CredentialStore("NativeSshTest"), openssh=detect(probe_version=False))
    s = ctx.settings
    s.set("confirm_on_close_sessions", False)
    s.set("terminal_engine", "rust")
    s.set("terminal_native_ssh", True)
    s.set("known_hosts_file", str(tmp_path / "known_hosts"))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1200, 800)
    w.show()
    yield w
    w.shutdown()
    ctx.close()


def add_server(ctx, srv) -> Server:
    s = ctx.servers.create(Server(name="fake", host="127.0.0.1", port=srv.port, username=srv.username,
                                  auth_method=AuthMethod.PASSWORD, connect_timeout=5))
    ctx.credentials.set_password(s.id, PW)
    return s


def _text(pane) -> str:
    v = pane.term.view
    return "\n".join(v.screen.line_text(i) for i in range(v.screen.total_lines))


def test_native_ssh_pane_session(qtbot, window, server, tmp_path):
    ctx = window.ctx
    (tmp_path / "known_hosts").write_text(server.host_key_line + "\n")
    s = add_server(ctx, server)
    pane = window.pages["terminal"].open_server(s.id)
    qtbot.waitUntil(lambda: "Welcome to fake-sshd" in _text(pane), timeout=20000)
    assert pane.engine == "rust" and pane.state == "connected"
    assert "native Rust SSH" in _text(pane) and "Host key verified: SHA256:" in _text(pane)
    assert type(pane.session._inner).__name__ == "NativeSshSession"
    pane.term.view.send_input("hello\r")
    qtbot.waitUntil(lambda: "you typed: hello" in _text(pane), timeout=10000)
    pane.term.view._apply_resize()
    pane.term.view.send_input("exit\r")
    qtbot.waitUntil(lambda: pane.state == "disconnected", timeout=10000)


def test_accept_new_saves_unknown_key(qtbot, window, server, tmp_path):
    ctx = window.ctx
    ctx.settings.set("strict_host_key_checking", "accept-new")      # the user's explicit TOFU choice
    s = add_server(ctx, server)
    pane = window.pages["terminal"].open_server(s.id)
    qtbot.waitUntil(lambda: "Welcome to fake-sshd" in _text(pane), timeout=20000)
    assert server.host_key.get_base64() in (tmp_path / "known_hosts").read_text()


def test_changed_key_is_refused_in_the_pane(qtbot, window, server, tmp_path):
    import paramiko

    other = paramiko.ECDSAKey.generate()
    (tmp_path / "known_hosts").write_text(f"[127.0.0.1]:{server.port} {other.get_name()} {other.get_base64()}\n")
    s = add_server(window.ctx, server)
    pane = window.pages["terminal"].open_server(s.id)
    qtbot.waitUntil(lambda: pane.state == "error", timeout=20000)
    assert "CHANGED" in _text(pane) and "intercepting" in _text(pane)
    assert PW not in _text(pane)


def test_params_need_saved_password_and_never_print_it(window, server):
    ctx = window.ctx
    s = ctx.servers.create(Server(name="np", host="h", username="u", auth_method=AuthMethod.PASSWORD))
    with pytest.raises(ValueError, match="saved password"):
        params_for(ctx, s)
    ctx.credentials.set_password(s.id, PW)
    p = params_for(ctx, s)
    assert p.password == PW and PW not in repr(p)
    agent = ctx.servers.create(Server(name="ag", host="h", username="u", auth_method=AuthMethod.AGENT))
    assert params_for(ctx, agent).use_agent and params_for(ctx, agent).password is None
    assert isinstance(p, NativeSshParams)


def test_native_off_keeps_openssh(window, server):
    window.ctx.settings.set("terminal_native_ssh", False)
    (window.ctx.host_keys.known_hosts_path()).write_text(server.host_key_line + "\n")
    s = add_server(window.ctx, server)
    pane = window.pages["terminal"].open_server(s.id)
    assert pane._native_ssh_module() is None             # the OpenSSH (ssh.exe) path is used
