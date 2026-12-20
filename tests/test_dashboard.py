"""Modern home dashboard: stats, server cards and quick actions."""
from __future__ import annotations

import pytest

from app.models.models import AuthMethod, MonitoringSnapshot, Server


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring):
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    ctx = AppContext(tmp_path / "d.db", credentials=CredentialStore("DashTest"), openssh=detect(probe_version=False))
    a = ctx.servers.create(Server(name="web", host="203.0.113.5", username="u", auth_method=AuthMethod.AGENT,
                                  favorite=True))
    ctx.servers.create(Server(name="db", host="203.0.113.6", username="u", auth_method=AuthMethod.AGENT))
    ctx.monitoring_repo.add(MonitoringSnapshot(server_id=a.id, ts="2026-12-08T10:00:00", ssh_ok=True,
                                               cpu_percent=40, mem_percent=95, disk_percent=10))
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1400, 900)
    w.show()
    yield w
    w.shutdown()
    ctx.close()


def test_dashboard_shows_stats_cards_and_actions(qtbot, window, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QPushButton

    from app.ui.components.dashboard_widgets import ActionTile, Meter, ServerCard
    d = window.pages["dashboard"]
    d.refresh()
    assert d.s_servers.value.text() == "2" and "1 favorite" in d.s_servers.caption.text()
    assert "LAN Share off" in d.s_services.caption.text()
    assert d.ring.total == 2 and d.greeting.text().startswith("Good")
    cards = d.servers.items
    assert len(cards) == 2 and all(isinstance(c, ServerCard) for c in cards)
    assert cards[0].findChild(type(cards[0].findChildren(Meter)[0])).name == "CPU", "favorite first, with meters"
    assert [m.pct for m in cards[0].findChildren(Meter)] == [40, 95, 10]

    opened = []
    window.ctx.bus.open_terminal.connect(opened.append)
    next(b for b in cards[0].findChildren(QPushButton) if b.text() == "Terminal").click()
    assert opened == [window.ctx.servers.get_by_name("web").id]

    actions = d.findChildren(ActionTile)
    assert len(actions) == 6
    devices = next(t for t in actions if t.accessibleName() == "Remote Devices")
    assert "Android" in devices.toolTip()
    navigated = []
    window.ctx.bus.navigate.connect(navigated.append)
    qtbot.keyClick(devices, Qt.Key_Return)
    assert navigated[-1] == "devices"
    share = next(t for t in actions if any(lbl.text() == "LAN Share" for lbl in t.findChildren(type(d.greeting))))
    share.clicked.emit()
    assert navigated[-1] == "share"
    calls = []
    monkeypatch.setattr(window.pages["terminal"], "open_local", lambda kind, cwd="": calls.append(kind))
    d._open_local("cmd")
    assert calls == ["cmd"] and navigated[-1] == "terminal"


def test_responsive_grid_reflows_and_caps_columns(qtbot):
    from PySide6.QtWidgets import QWidget

    from app.ui.components.dashboard_widgets import ResponsiveGrid
    g = ResponsiveGrid(min_width=300, spacing=14)
    qtbot.addWidget(g)
    g.set_widgets([QWidget() for _ in range(3)])
    g.resize(2000, 300)
    g.show()
    qtbot.waitUntil(lambda: g._cols == 3, timeout=3000)          # 6 would fit, but only 3 cards
    g.resize(640, 300)
    qtbot.waitUntil(lambda: g._cols == 2, timeout=3000)
    g.resize(400, 300)
    qtbot.waitUntil(lambda: g._cols == 1, timeout=3000)
    assert all(g.grid.indexOf(w) >= 0 for w in g.items)


def test_dashboard_grid_redistributes_hidden_gpu_and_wraps_shortcuts(qtbot):
    from PySide6.QtWidgets import QWidget

    from app.ui.components.dashboard_widgets import ResponsiveGrid
    grid = ResponsiveGrid(min_width=150, spacing=12, balanced=True)
    qtbot.addWidget(grid)
    tiles = [QWidget() for _ in range(5)]
    grid.set_widgets(tiles)
    grid.resize(802, 350)
    grid.show()
    qtbot.waitUntil(lambda: grid._cols == 5)
    gpu = tiles[-1]
    grid.set_item_visible(gpu, False)
    assert grid._cols == 4 and gpu.isHidden()
    assert grid.grid.indexOf(gpu) == -1
    grid.set_item_visible(gpu, True)
    assert grid._cols == 5 and not gpu.isHidden()
    grid.set_widgets([QWidget() for _ in range(6)])
    assert grid._cols == 3
    assert grid.grid.itemAtPosition(1, 2).widget() is grid.items[-1]
