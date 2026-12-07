"""Rejected logins: monitoring pauses instead of retrying, and the terminal explains what to check."""
from __future__ import annotations

from datetime import datetime

import pytest

from app.core.context import AppContext
from app.core.errors import SSHError
from app.core.openssh import detect
from app.models.models import AuthMethod, MonitoringSnapshot, Server
from app.security.credentials import CredentialStore


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    c = AppContext(tmp_path / "a.db", credentials=CredentialStore("AuthFailTest"), openssh=detect(probe_version=False))
    yield c
    c.close()


def _snap(server_id: int, kind: str) -> MonitoringSnapshot:
    return MonitoringSnapshot(server_id=server_id, ts=datetime.now().isoformat(timespec="seconds"), ssh_ok=False,
                              error="Authentication failed. Check the username, key, agent or password.",
                              error_kind=kind)


@pytest.mark.parametrize("kind, paused", [(SSHError.AUTH, True), (SSHError.HOST_KEY_CHANGED, True),
                                          (SSHError.TIMEOUT, False)])
def test_monitoring_pauses_on_rejected_login(qtbot, ctx, kind, paused):
    from app.workers.managers import MonitorManager

    s = ctx.servers.create(Server(name="us", host="192.0.2.10", username="root", auth_method=AuthMethod.PASSWORD))
    calls = []
    ctx.monitoring.collect = lambda server, prev, cancel_event=None: (calls.append(1), _snap(server.id, kind))[1]
    toasts = []
    ctx.bus.toast.connect(lambda m, lvl: toasts.append((lvl, m)))
    mm = MonitorManager(ctx)
    mm.start(s.id, 60)
    mm.collect(s.id)
    qtbot.waitUntil(lambda: s.id not in mm.inflight, timeout=3000)
    assert mm.is_monitored(s.id) is (not paused)
    if paused:
        assert toasts and toasts[-1][0] == "warning" and "paused" in toasts[-1][1]
    mm.stop_all()
    # Let Qt process the timers' deleteLater() before `mm` (unparented here, unlike in the app) is
    # garbage-collected; otherwise the pending deletes abort a later test's event loop.
    qtbot.wait(50)


def test_terminal_explains_rejected_root_password(qtbot, ctx):
    from app.ui.main_window import MainWindow
    from app.ui.pages.terminal_page import TerminalTab

    w = MainWindow(ctx)
    qtbot.addWidget(w)
    s = ctx.servers.create(Server(name="us", host="192.0.2.10", username="root", auth_method=AuthMethod.PASSWORD))
    ctx.credentials.set_password(s.id, "wrong-pw")
    tab = TerminalTab(w.pages["terminal"], s)
    tab._tail = "root@192.0.2.10: Permission denied (publickey,gssapi-keyex,gssapi-with-mic,password).\r\n"
    tab._set_state("connecting")
    tab._on_exit(255)
    text = "\n".join(line.rstrip() for line in tab.term.view.screen.display)
    assert "saved password was sent and refused" in text
    assert "PermitRootLogin" in text and "wrong-pw" not in text
    assert tab.state == "error"
    w.shutdown()
