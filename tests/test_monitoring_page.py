"""Monitoring controls, manual collection and historical chart data."""
from datetime import datetime, timedelta
from math import isnan
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QProgressBar

from app.core.context import AppContext
from app.core.errors import SSHError
from app.core.openssh import detect
from app.models.models import MonitoringSnapshot, Server
from app.security.credentials import CredentialStore
from app.ui.pages.monitoring_page import MonitoringPage
from app.workers.managers import MonitorManager


@pytest.fixture
def page(qtbot, tmp_path, memory_keyring, monkeypatch):
    ctx = AppContext(tmp_path / "metrics.db", credentials=CredentialStore("MonitorTest"),
                     openssh=detect(probe_version=False))
    ctx.servers.create(Server(name="API", host="192.0.2.1", username="ops"))
    monitors = MonitorManager(ctx)
    monkeypatch.setattr(ctx.monitoring, "collect", lambda s, prev, **kw: sample(s.id))
    view = MonitoringPage(SimpleNamespace(ctx=ctx, monitors=monitors))
    qtbot.addWidget(view)
    view.resize(860, 650)
    view.show()
    view.on_show()
    yield view
    monitors.stop_all()
    qtbot.wait(50)
    ctx.close()


def sample(sid, minutes=0, cpu=32.0):
    return MonitoringSnapshot(
        server_id=sid, ts=(datetime.now() - timedelta(minutes=minutes)).isoformat(timespec="seconds"),
        ssh_ok=True, cpu_percent=cpu, cpu_count=4, mem_percent=72, load1=1.25, load5=1.12,
        mounts=[{"mount": "/", "fs": "/dev/sda1", "total_kb": 10000, "used_kb": 8900, "percent": 89}])


def test_manual_collection_while_paused(page, qtbot):
    sid = page.current.id
    assert page.no_data.isVisible()
    with qtbot.waitSignal(page.ctx.bus.snapshot, timeout=5000):
        page.btn_refresh.click()
    assert not page.shell.monitors.is_monitored(sid)
    assert page.h_state.text() == "Paused" and page.m_cpu.value.text() == "32%"
    assert page.ctx.monitoring_repo.latest(sid).cpu_percent == 32
    assert page.history_panel.isVisible() and page.net_chart.empty.isVisible()
    assert page.mounts.cellWidget(0, 4).findChild(QProgressBar).value() == 89
    qtbot.waitUntil(lambda: page.scroll.horizontalScrollBar().maximum() == 0, timeout=1500)


def test_schedule_and_server_switch(page, qtbot):
    first = page.current.id
    second = page.ctx.servers.create(Server(name="Web", host="192.0.2.2", username="ops"))
    page.ctx.bus.servers_changed.emit()
    page.interval.setCurrentIndex(page.interval.findData(30))
    with qtbot.waitSignal(page.ctx.bus.snapshot, timeout=5000):
        page.btn_toggle.click()
    assert page.shell.monitors.intervals == {first: 30}
    assert page.active_count.text() == "1 active"
    with qtbot.waitSignal(page.ctx.bus.snapshot, timeout=5000):
        page.interval.setCurrentIndex(page.interval.findData(60))
    page.open_server(second.id)
    assert page.current.id == second.id and page.no_data.isVisible()
    assert page.m_cpu.value.text() == "—" and page.mounts.rowCount() == 0
    page.ctx.bus.snapshot.emit(first, sample(first))
    assert page.no_data.isVisible()
    page.open_server(first)
    assert page.interval.currentData() == 60 and page.m_cpu.value.text() == "32%"
    page.btn_toggle.click()
    assert not page.shell.monitors.is_monitored(first) and page.active_count.text() == "0 active"
    page.ctx.servers.delete(first)
    page.ctx.bus.servers_changed.emit()
    assert page.current.id == second.id
    page.ctx.servers.delete(second.id)
    page.ctx.bus.servers_changed.emit()
    assert page.current is None and page.empty.isVisible() and not page.btn_toggle.isVisible()


def test_range_hover_and_gaps(page, qtbot):
    sid = page.current.id
    readings = [sample(sid, 30), sample(sid, 10, 0), sample(sid, 8), sample(sid, 6, None), sample(sid, 3)]
    readings[2].ssh_ok = False
    readings[-1].net_rx_rate = 2048
    for reading in readings:
        page.ctx.monitoring_repo.add(reading)
    page.on_show()
    assert len(page.cpu_chart.times) == 5
    page.ranges.button(15).click()
    qtbot.waitUntil(lambda: page.cpu_chart.isVisible())
    _, values = page.cpu_chart.curves[0].getData()
    assert len(values) == 4 and values[0] == 0 and values[-1] == 32
    assert isnan(values[1]) and isnan(values[2])
    assert page.net_chart.curves[0].getData()[1][-1] == 2
    assert page.sample_count.text().startswith("3 readings")
    chart = page.cpu_chart
    chart._hover(chart.plot.getViewBox().sceneBoundingRect().center())
    assert chart.guide.isVisible() and chart.guide.value() in chart.times
    page.ranges.button(60).click()
    assert len(chart.times) == 5 and not chart.guide.isVisible()


def test_failed_manual_collection_shows_error_and_recovery(page, qtbot, monkeypatch):
    def failed(server, previous, **kwargs):
        s = sample(server.id)
        s.ssh_ok = False
        s.error = "Check the saved credentials"
        s.error_kind = SSHError.AUTH
        return s

    with monkeypatch.context() as patch:
        patch.setattr(page.ctx.monitoring, "collect", failed)
        with qtbot.waitSignal(page.ctx.bus.snapshot, timeout=5000):
            page.btn_refresh.click()
    assert page.error.isVisible() and "credentials" in page.error.text()
    assert page.no_data.isVisible() and not page.shell.monitors.timers
    with qtbot.waitSignal(page.ctx.bus.snapshot, timeout=5000):
        page.btn_refresh.click()
    assert page.history_panel.isVisible() and not page.error.isVisible()
