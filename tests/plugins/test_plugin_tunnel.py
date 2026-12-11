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
    manager.api.tunnel_approver = lambda name, provider, port, minutes, reason: asks.append(
        (name, provider.key, port, minutes, reason)) or asks_ok[0]
    asks_ok = [True]
    return {"asks": asks, "ok": asks_ok}


SHARER = """
import json
import termora_plugin as tp
def activate(ctx):
    ctx.log.info("PROVIDERS " + json.dumps(ctx.tunnel.providers()))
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


def sharer(port=18990, minutes=60):
    return SHARER.replace("PORT", str(port)).replace("MINUTES", str(minutes))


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
