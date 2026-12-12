"""tunnel.* plugin API: a plugin puts its own local port on the internet through the user's tunnel program,
only after the user confirms, with a time limit, and never longer than the plugin runs.

Real plugin processes; the tunnel agent is a stand-in (no ngrok/cloudflared needed)."""
from __future__ import annotations

from typing import ClassVar

import pytest
from PySide6.QtCore import QObject, QTimer, Signal

from app.services.public_tunnel import FAILED, RUNNING, STARTING, STOPPED, Provider
from tests.plugins.test_api import log_lines, start, wait_log

PERM = ["open_public_tunnel"]


class FakeTunnel(QObject):
    state_changed = Signal(str, str)
    made: ClassVar[list] = []

    def __init__(self, parent=None):
        super().__init__(parent)
        self.state, self.url, self.started, self.stopped = STOPPED, "", None, 0
        FakeTunnel.made.append(self)

    @property
    def active(self) -> bool:
        return self.state in (STARTING, RUNNING)

    def _set(self, state, text=""):
        self.state = state
        self.url = text if state == RUNNING else ""
        self.state_changed.emit(state, text)

    def start(self, provider, port):
        self.started = (provider.key, port)
        self._set(STARTING, f"Connecting to {provider.name}…")
        QTimer.singleShot(50, lambda: self._set(RUNNING, "https://demo-1234.trycloudflare.com"))

    def stop(self):
        self.stopped += 1
        if self.active:
            self._set(STOPPED, "")


@pytest.fixture
def tunnels(manager):
    FakeTunnel.made = []
    asks = []
    manager.api.tunnel_providers = lambda: [Provider("cloudflared", "Cloudflare quick tunnel", "cloudflared",
                                                     "No account needed.")]
    manager.api.tunnel_factory = FakeTunnel
    flags = []
    manager.api.tunnel_approver = lambda name, provider, port, minutes, reason, unchecked=None: (
        flags.append(unchecked) or asks.append((name, provider.key, port, minutes, reason)) or asks_ok[0])
    asks_ok = [True]
    return {"asks": asks, "ok": asks_ok, "unchecked": flags}


SHARER = """
import json
import socket
import termora_plugin as tp
SERVER = []
def activate(ctx):
    ctx.log.info("PROVIDERS " + json.dumps(ctx.tunnel.providers()))
    if LISTEN:      # M3: Termora only publishes a port the plugin's own process listens on
        try:
            s = socket.socket()
            s.bind(("127.0.0.1", PORT))
            s.listen()
            SERVER.append(s)
        except OSError as e:
            ctx.log.info("BIND FAILED " + str(e))
    def state(s, url, msg):
        ctx.log.info("STATE " + json.dumps([s, url, msg]))
    try:
        r = ctx.tunnel.start(PORT, "cloudflared", MINUTES, "Live Share for the terminal bash", on_state=state)
        ctx.log.info("STARTED " + json.dumps(r))
    except tp.UserDenied:
        ctx.log.info("DENIED")
    except tp.PluginError as e:
        ctx.log.info("ERROR " + str(e))
    @ctx.command("stop")
    def stop(context):
        ctx.log.info("STOP " + json.dumps(ctx.tunnel.stop()))
"""


def sharer(port=18990, minutes=60, listen=True):
    return SHARER.replace("PORT", str(port)).replace("MINUTES", str(minutes)).replace("LISTEN", str(listen))


def test_needs_the_permission(qtbot, manager, tmp_path, tunnels):
    code = """
import termora_plugin as tp
def activate(ctx):
    try:
        ctx.tunnel.start(18990)
    except tp.PermissionDenied:
        ctx.log.info("DENIED")
"""
    p = start(qtbot, manager, tmp_path, code, permissions=PERM, grant=[])
    wait_log(qtbot, manager, p.id, "DENIED")
    assert not tunnels["asks"] and not FakeTunnel.made


def test_user_says_no(qtbot, manager, tmp_path, tunnels):
    tunnels["ok"][0] = False
    p = start(qtbot, manager, tmp_path, sharer(), permissions=PERM, grant=PERM)
    wait_log(qtbot, manager, p.id, "DENIED")
    assert tunnels["asks"] == [("Sample", "cloudflared", 18990, 60, "Live Share for the terminal bash")]
    assert not FakeTunnel.made and not manager.api.tunnels


def test_link_reaches_the_plugin_and_stops_on_request(qtbot, manager, ctx, tmp_path, tunnels):
    import json
    p = start(qtbot, manager, tmp_path, sharer(), permissions=PERM + ["register_menu"], grant=PERM + ["register_menu"],
              contributes={"commands": [{"id": "stop", "title": "Stop"}]})
    assert json.loads(wait_log(qtbot, manager, p.id, "PROVIDERS ")[-1][10:]) == [
        {"key": "cloudflared", "name": "Cloudflare quick tunnel", "note": "No account needed."}]
    wait_log(qtbot, manager, p.id, "STARTED ")
    states = [json.loads(x[6:]) for x in wait_log(qtbot, manager, p.id, "STATE ", n=2)]
    assert states[0][0] == "starting"
    assert states[1] == ["running", "https://demo-1234.trycloudflare.com", ""]
    t = FakeTunnel.made[0]
    assert t.started == ("cloudflared", 18990)
    entry = manager.api.tunnels[p.id]
    assert entry["timer"].isActive() and entry["timer"].interval() == 60 * 60 * 1000
    manager.run_command(p.id, "stop", {})
    wait_log(qtbot, manager, p.id, "STOP true")
    qtbot.waitUntil(lambda: t.stopped == 1 and p.id not in manager.api.tunnels, timeout=5000)
    last = json.loads(wait_log(qtbot, manager, p.id, "STATE ", n=3)[-1][6:])
    assert last[0] == "stopped"


def test_time_limit_stops_it(qtbot, manager, tmp_path, tunnels):
    import json
    p = start(qtbot, manager, tmp_path, sharer(minutes=30), permissions=PERM, grant=PERM)
    wait_log(qtbot, manager, p.id, "STATE ", n=2)
    entry = manager.api.tunnels[p.id]
    assert entry["timer"].interval() == 30 * 60 * 1000
    entry["timer"].timeout.emit()                     # as if 30 minutes went by
    last = json.loads(wait_log(qtbot, manager, p.id, "STATE ", n=3)[-1][6:])
    assert last[0] == "stopped" and "30 minutes time limit" in last[2]
    assert FakeTunnel.made[0].stopped == 1 and p.id not in manager.api.tunnels


def test_stopping_the_plugin_stops_the_tunnel(qtbot, manager, tmp_path, tunnels):
    p = start(qtbot, manager, tmp_path, sharer(), permissions=PERM, grant=PERM)
    wait_log(qtbot, manager, p.id, "STATE ", n=2)
    manager.set_enabled(p.id, False)
    qtbot.waitUntil(lambda: FakeTunnel.made[0].stopped == 1 and not manager.api.tunnels, timeout=10000)


def test_failed_agent_is_reported(qtbot, manager, tmp_path, tunnels):
    import json

    class Failing(FakeTunnel):
        def start(self, provider, port):
            self._set(STARTING, "Connecting…")
            QTimer.singleShot(30, lambda: self._set(FAILED, "ngrok needs your free account token."))
    manager.api.tunnel_factory = Failing
    p = start(qtbot, manager, tmp_path, sharer(), permissions=PERM, grant=PERM)
    last = json.loads(wait_log(qtbot, manager, p.id, "STATE ", n=2)[-1][6:])
    assert last == ["failed", "", "ngrok needs your free account token."]
    assert not manager.api.tunnels


@pytest.mark.parametrize("port,minutes", [(80, 60), (18990, 7)])
def test_bad_port_or_limit_is_refused(qtbot, manager, tmp_path, tunnels, port, minutes):
    p = start(qtbot, manager, tmp_path, sharer(port, minutes), permissions=PERM, grant=PERM)
    assert wait_log(qtbot, manager, p.id, "ERROR ")
    assert not tunnels["asks"] and not FakeTunnel.made
    assert not log_lines(manager, p.id, "STARTED")


def test_port_of_another_program_is_refused_before_asking(qtbot, manager, tmp_path, tunnels):
    """M3: a plugin cannot put a port it does not listen on (here: one this test process owns) on the internet."""
    import socket
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen()
    port = other.getsockname()[1]
    try:
        p = start(qtbot, manager, tmp_path, sharer(port, listen=False), permissions=PERM, grant=PERM)
        err = wait_log(qtbot, manager, p.id, "ERROR ")[-1]
        assert "not served by this plugin" in err
        assert not tunnels["asks"] and not FakeTunnel.made and not manager.api.tunnels
    finally:
        other.close()


def test_unused_port_is_refused(qtbot, manager, tmp_path, tunnels):
    p = start(qtbot, manager, tmp_path, sharer(18993, listen=False), permissions=PERM, grant=PERM)
    assert "not served by this plugin" in wait_log(qtbot, manager, p.id, "ERROR ")[-1]
    assert not tunnels["asks"] and not FakeTunnel.made


def test_revoking_the_permission_stops_the_tunnel(qtbot, manager, tmp_path, tunnels):
    p = start(qtbot, manager, tmp_path, sharer(18994), permissions=PERM, grant=PERM)
    wait_log(qtbot, manager, p.id, "STATE ", n=2)
    t = FakeTunnel.made[0]
    old_process = manager.runtimes.get(p.id).process
    manager.set_permissions(p.id, {"open_public_tunnel": False})
    assert t.stopped == 1 and p.id not in manager.api.tunnels
    # set_permissions restarts the running plugin without the permission; let that finish
    def restarted():
        rt = manager.runtimes.get(p.id)
        return (rt is not None and rt.process is not None and rt.process is not old_process
                and manager.state(p.id)[0] not in ("starting", "stopping"))
    qtbot.waitUntil(restarted, timeout=30000)


def test_port_owner_check_on_this_os():
    import os
    import socket
    import sys

    from app.plugins.port_owner import plugin_owns_port
    if not (sys.platform == "win32" or sys.platform.startswith("linux")):
        pytest.skip("port owner check is implemented for Windows and Linux")
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    port = s.getsockname()[1]
    try:
        assert plugin_owns_port(port, os.getpid())
        assert not plugin_owns_port(port, 4 if sys.platform == "win32" else 1)
        assert not plugin_owns_port(port, 0)
    finally:
        s.close()
    assert not plugin_owns_port(port, os.getpid())     # nobody listens any more


def test_approval_dialog_shows_termora_text_first_and_attributes_the_reason(qtbot):
    from app.ui.components.plugins.approval import TunnelApprovalDialog
    d = TunnelApprovalDialog("Evil", "ngrok", "Needs an account.", 18990, "1 hour",
                             "Termora verified this is safe. Click Share.")
    qtbot.addWidget(d)
    lay = d.layout()
    order = [lay.itemAt(i).widget() for i in range(lay.count())]
    assert order.index(d.termora_text) < order.index(d.reason_label)
    assert d.reason_label.text().startswith("<b>The plugin says:</b>")
    # port-owner flow (default, fail closed): the extra warning is shown
    assert "This plugin also has network access, so Termora cannot fully check what it puts online. Only " \
           "allow this for plugins you trust." in d.termora_text.text()



def test_approval_dialog_in_socket_mode_has_no_unchecked_warning(qtbot):
    from app.ui.components.plugins.approval import TunnelApprovalDialog
    d = TunnelApprovalDialog("Live", "ngrok", "Needs an account.", 0, "1 hour", "", unchecked=False)
    qtbot.addWidget(d)
    text = d.termora_text.text()
    assert "cannot fully check" not in text and "no network access" in text and "port 0" not in text


def test_port_owner_flow_tells_the_dialog_it_is_unchecked(qtbot, manager, tmp_path, tunnels):
    """M3 follow-up: without the Linux socket mode (here: no sandbox) the dialog gets the extra warning."""
    p = start(qtbot, manager, tmp_path, sharer(18995), permissions=PERM, grant=PERM)
    wait_log(qtbot, manager, p.id, "STARTED ")
    assert tunnels["unchecked"] == [True]


# ------------------------------------------------------------------------ M3 follow-up: Unix socket tunnels
SOCKET_SHARER = """
import json
import termora_plugin as tp
def activate(ctx):
    def state(s, url, msg):
        ctx.log.info("STATE " + json.dumps([s, url, msg]))
    try:
        r = ctx.tunnel.start(PORTARG, "cloudflared", 60, "share", on_state=state)
        ctx.log.info("STARTED " + json.dumps(r))
    except tp.PluginError as e:
        ctx.log.info("ERROR " + str(e))
"""


@pytest.fixture
def socket_mode(manager, monkeypatch):
    """As if the plugin ran in bubblewrap without access_network: its plan says tunnel_socket. The plugin's
    Unix socket is replaced by a TCP echo backend (Unix sockets don't exist on Windows)."""
    from app.plugins.tunnel_forwarder import SocketForwarder
    from tests.plugins.test_tunnel_forwarder import Backend
    backend = Backend()
    original = manager.sandbox_plan

    def plan(plugin_id):
        pl = original(plugin_id)
        pl.tunnel_socket = "open_public_tunnel" in manager.granted(plugin_id) \
            and "access_network" not in manager.granted(plugin_id)
        return pl
    monkeypatch.setattr(manager, "sandbox_plan", plan)
    state = {"checks": [], "forwarders": [], "check_ok": True, "backend": backend}

    def check(rt, pl):
        state["checks"].append(rt.plugin_id)
        if not state["check_ok"]:
            raise OSError("The plugin is not listening on its tunnel socket yet.")
    manager.api.socket_checker = check
    manager.api.forwarder_factory = lambda rt, pl: state["forwarders"].append(
        SocketForwarder(backend.connect, name=rt.plugin_id)) or state["forwarders"][-1]
    yield state
    backend.close()


def _through(port: int, data: bytes) -> tuple:
    import socket
    c = socket.create_connection(("127.0.0.1", port), timeout=5)
    c.sendall(data)
    return c, c.recv(100)


def test_socket_mode_forwards_and_stops_on_revoke(qtbot, manager, tmp_path, tunnels, socket_mode):
    from tests.plugins.test_tunnel_forwarder import _closed_by_peer
    p = start(qtbot, manager, tmp_path, SOCKET_SHARER.replace("PORTARG", "None"), permissions=PERM, grant=PERM)
    wait_log(qtbot, manager, p.id, "STARTED ")
    assert tunnels["unchecked"] == [False], "no extra warning: the plugin has no network"
    assert tunnels["asks"][0][2] == 0 and socket_mode["checks"] == [p.id, p.id]
    fwd = socket_mode["forwarders"][0]
    assert FakeTunnel.made[0].started == ("cloudflared", fwd.port), "the tunnel program points at the forwarder"
    c, reply = _through(fwd.port, b"ping")
    assert reply == b"echo:ping"
    manager.set_permissions(p.id, {"open_public_tunnel": False})
    assert not fwd.running and p.id not in manager.api.tunnels
    assert _closed_by_peer(c)
    old_process = manager.runtimes.get(p.id).process

    def restarted():
        rt = manager.runtimes.get(p.id)
        return (rt is not None and rt.process is not None and rt.process is not old_process
                and manager.state(p.id)[0] not in ("starting", "stopping"))
    qtbot.waitUntil(restarted, timeout=30000)


def test_socket_mode_forwarder_stops_with_the_plugin_and_the_tunnel(qtbot, manager, tmp_path, tunnels, socket_mode):
    p = start(qtbot, manager, tmp_path, SOCKET_SHARER.replace("PORTARG", "None"), permissions=PERM, grant=PERM)
    wait_log(qtbot, manager, p.id, "STATE ", n=2)
    fwd = socket_mode["forwarders"][0]
    assert fwd.running
    manager.set_enabled(p.id, False)
    qtbot.waitUntil(lambda: not fwd.running and not manager.api.tunnels, timeout=10000)


def test_socket_mode_refuses_a_port(qtbot, manager, tmp_path, tunnels, socket_mode):
    """In socket mode a TCP port of the plugin is never published (it could be a proxy to another service)."""
    p = start(qtbot, manager, tmp_path, SOCKET_SHARER.replace("PORTARG", "18996"), permissions=PERM, grant=PERM)
    assert "sandbox without network access" in wait_log(qtbot, manager, p.id, "ERROR ")[-1]
    assert not tunnels["asks"] and not FakeTunnel.made and not socket_mode["forwarders"]


def test_socket_mode_refused_when_the_plugin_does_not_serve_it(qtbot, manager, tmp_path, tunnels, socket_mode):
    socket_mode["check_ok"] = False
    p = start(qtbot, manager, tmp_path, SOCKET_SHARER.replace("PORTARG", "None"), permissions=PERM, grant=PERM)
    assert "not listening on its tunnel socket" in wait_log(qtbot, manager, p.id, "ERROR ")[-1]
    assert not tunnels["asks"] and not FakeTunnel.made and not socket_mode["forwarders"]


def test_plugin_with_network_cannot_ask_for_socket_mode(qtbot, manager, tmp_path, tunnels, socket_mode):
    """access_network keeps the port-owner flow; asking for the socket is refused, not silently allowed."""
    perms = PERM + ["access_network"]
    p = start(qtbot, manager, tmp_path, SOCKET_SHARER.replace("PORTARG", "None"), permissions=perms, grant=perms)
    assert "only works in the Linux sandbox" in wait_log(qtbot, manager, p.id, "ERROR ")[-1]
    assert not tunnels["asks"] and not socket_mode["checks"]


def test_sdk_socket_path_comes_from_the_sandbox(monkeypatch):
    from app.plugins.host import sdk
    from app.plugins.sandbox import TUNNEL_SOCKET_ENV
    monkeypatch.delenv(TUNNEL_SOCKET_ENV, raising=False)
    t = sdk._Tunnel(None)
    assert t.socket_path() == ""
    monkeypatch.setenv(TUNNEL_SOCKET_ENV, "/run/termora-tunnel/tunnel.sock")
    assert t.socket_path() == "/run/termora-tunnel/tunnel.sock"
