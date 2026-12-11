"""Server Monitoring: live metrics, history charts, per-server intervals."""
from __future__ import annotations

from datetime import datetime, timedelta

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QGridLayout, QHBoxLayout, QHeaderView, QListWidget,
                               QListWidgetItem, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget, QAbstractItemView, QScrollArea)

from app.models.models import MonitoringSnapshot, Server
from app.ui.components.widgets import (Card, EmptyState, IconLabel, MetricBar, PageHeader, StatusDot, button,
                                       fmt_bytes, fmt_duration, label, set_icon)
from app.ui.pages.base import Page, dot_icon
from app.ui.themes import theme
from app.workers.managers import INTERVALS

RANGES = (("Last 15 minutes", 15), ("Last hour", 60), ("Last 6 hours", 360), ("Last 24 hours", 1440),
          ("Last 7 days", 10080))


class ValueTile(Card):
    def __init__(self, icon_name: str, title: str):
        super().__init__(margins=14, spacing=4)
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(IconLabel(icon_name, "muted", 15))
        row.addWidget(label(title, "muted"))
        row.addStretch(1)
        self.lay.addLayout(row)
        self.value = label("—")
        self.value.setStyleSheet("font-size: 15pt; font-weight: 700;")
        self.lay.addWidget(self.value)
        self.sub = label("", "subtle")
        self.lay.addWidget(self.sub)

    def set(self, value: str, sub: str = "") -> None:
        self.value.setText(value)
        self.sub.setText(sub)


class MonitoringPage(Page):
    key = "monitoring"
    title = "Server Monitoring"

    def __init__(self, shell):
        super().__init__(shell)
        self.current: Server | None = None
        self._build()
        self.ctx.bus.servers_changed.connect(self._fill_list)
        self.ctx.bus.monitoring_changed.connect(self._fill_list)
        self.ctx.bus.snapshot.connect(self._on_snapshot)
        self.ctx.bus.open_monitor.connect(self.open_server)
        self._fill_list()

    # ----------------------------------------------------------------- build
    def _build(self) -> None:
        self.root.addWidget(PageHeader("Monitoring", "Read-only metrics collected over SSH (/proc, df) on a schedule."))
        split = QSplitter(Qt.Horizontal)
        split.setChildrenCollapsible(False)
        left = Card(margins=10, spacing=6)
        left.lay.addWidget(label("SERVERS", "subtle"))
        self.list = QListWidget()
        self.list.setStyleSheet("QListWidget { border: none; background: transparent; }")
        self.list.currentItemChanged.connect(lambda cur, _prev: self._select(cur.data(Qt.UserRole) if cur else None))
        left.lay.addWidget(self.list, 1)
        left.setMinimumWidth(210)
        left.setMaximumWidth(280)
        split.addWidget(left)

        self.stack = QStackedWidget()
        self.empty = EmptyState("activity", "Select a server", "Choose a server on the left to view or start monitoring.")
        self.stack.addWidget(self.empty)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("ScrollContent")
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(4, 0, 4, 0)
        self.body.setSpacing(14)
        scroll.setWidget(body)
        self.stack.addWidget(scroll)
        split.addWidget(self.stack)
        split.setStretchFactor(1, 1)
        self.root.addWidget(split, 1)
        self._build_detail()

    def _build_detail(self) -> None:
        head = QHBoxLayout()
        head.setSpacing(10)
        self.h_dot = StatusDot("unknown", 10)
        self.h_name = label("", "h2")
        self.h_host = label("", "muted")
        self.h_state = label("", "badge")
        head.addWidget(self.h_dot)
        head.addWidget(self.h_name)
        head.addWidget(self.h_host)
        head.addWidget(self.h_state)
        head.addStretch(1)
        self.interval = QComboBox()
        for s in INTERVALS:
            self.interval.addItem(f"Every {s} s", s)
        self.interval.currentIndexChanged.connect(self._interval_changed)
        self.range = QComboBox()
        for text, minutes in RANGES:
            self.range.addItem(text, minutes)
        self.range.setCurrentIndex(1)
        self.range.currentIndexChanged.connect(lambda _i: self._load_history())
        self.btn_refresh = button("", "refresh", tooltip="Collect now", on_click=self._collect_now)
        self.btn_toggle = button("Start monitoring", "play", "primary", on_click=self._toggle)
        head.addWidget(self.range)
        head.addWidget(self.interval)
        head.addWidget(self.btn_refresh)
        head.addWidget(self.btn_toggle)
        self.body.addLayout(head)
        self.error = label("", wrap=True, selectable=True)
        self.error.setObjectName("BannerDanger")
        self.error.setContentsMargins(12, 8, 12, 8)
        self.error.hide()
        self.body.addWidget(self.error)

        bars = Card(margins=16, spacing=14)
        g = QGridLayout()
        g.setHorizontalSpacing(28)
        g.setVerticalSpacing(14)
        self.m_cpu = MetricBar("CPU", "cpu")
        self.m_mem = MetricBar("Memory", "memory")
        self.m_disk = MetricBar("Disk (/)", "disk")
        self.m_swap = MetricBar("Swap", "database")
        g.addWidget(self.m_cpu, 0, 0)
        g.addWidget(self.m_mem, 0, 1)
        g.addWidget(self.m_disk, 1, 0)
        g.addWidget(self.m_swap, 1, 1)
        bars.lay.addLayout(g)
        self.body.addWidget(bars)

        tiles = QGridLayout()
        tiles.setSpacing(12)
        self.t_load = ValueTile("activity", "Load average")
        self.t_net = ValueTile("network", "Network")
        self.t_uptime = ValueTile("clock", "Uptime")
        self.t_latency = ValueTile("zap", "Latency")
        for i, t in enumerate((self.t_load, self.t_net, self.t_uptime, self.t_latency)):
            tiles.addWidget(t, 0, i)
        self.body.addLayout(tiles)

        pg.setConfigOptions(antialias=True)
        charts = QGridLayout()
        charts.setSpacing(12)
        self.cpu_plot, self.cpu_curves = self._chart("CPU & memory (%)", [("CPU", "accent"), ("Memory", "success")], percent=True)
        self.net_plot, self.net_curves = self._chart("Network (KB/s)", [("Receive", "accent"), ("Transmit", "warning")])
        self.disk_plot, self.disk_curves = self._chart("Disk & load", [("Disk %", "danger"), ("Load ×10", "muted")])
        charts.addWidget(self.cpu_plot[0], 0, 0)
        charts.addWidget(self.net_plot[0], 0, 1)
        charts.addWidget(self.disk_plot[0], 1, 0, 1, 2)
        self.body.addLayout(charts)

        mounts = Card(margins=14, spacing=8)
        mounts.lay.addWidget(label("Filesystems", "h2"))
        self.mounts = QTableWidget(0, 5)
        self.mounts.setHorizontalHeaderLabels(["Mount", "Filesystem", "Size", "Used", "Use %"])
        self.mounts.verticalHeader().hide()
        self.mounts.setShowGrid(False)
        self.mounts.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.mounts.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.mounts.setMinimumHeight(150)
        mounts.lay.addWidget(self.mounts)
        self.body.addWidget(mounts)
        self.body.addStretch(1)

    def _chart(self, title: str, series: list[tuple[str, str]], percent: bool = False):
        card = Card(margins=12, spacing=6)
        card.lay.addWidget(label(title, "h2"))
        p = theme.current()
        plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        plot.setBackground(None)
        plot.setMinimumHeight(190)
        plot.showGrid(x=True, y=True, alpha=0.12)
        plot.setMenuEnabled(False)
        plot.setMouseEnabled(x=False, y=False)
        plot.hideButtons()
        if percent:
            plot.setYRange(0, 100, padding=0.02)
        legend = plot.addLegend(offset=(8, 4), labelTextColor=p.muted)
        curves = []
        for name, role in series:
            color = getattr(p, role)
            curves.append(plot.plot([], [], name=name, pen=pg.mkPen(color, width=2)))
        self._style_plot(plot)
        card.lay.addWidget(plot)
        return (card, plot, legend), curves

    def _style_plot(self, plot: pg.PlotWidget) -> None:
        p = theme.current()
        for ax in ("left", "bottom"):
            a = plot.getAxis(ax)
            a.setPen(pg.mkPen(p.border))
            a.setTextPen(pg.mkPen(p.muted))

    # ----------------------------------------------------------------- list
    def _fill_list(self) -> None:
        cur = self.current.id if self.current else None
        self.list.blockSignals(True)
        self.list.clear()
        mm = self.shell.monitors
        for s in self.ctx.servers.list():
            it = QListWidgetItem(s.name)
            it.setData(Qt.UserRole, s.id)
            if mm.is_monitored(s.id):
                state = "offline" if s.id in mm.errors else "online"
                it.setText(f"{s.name}   ·  {mm.intervals[s.id]}s")
            else:
                state = "unknown"
            it.setIcon(dot_icon(state))
            it.setToolTip(s.target)
            self.list.addItem(it)
            if s.id == cur:
                self.list.setCurrentItem(it)
        self.list.blockSignals(False)
        if self.current:
            self._update_header()

    def open_server(self, server_id: int) -> None:
        self.ctx.bus.navigate.emit(self.key)
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == server_id:
                self.list.setCurrentRow(i)
                return

    def _select(self, server_id: int | None) -> None:
        self.current = self.ctx.servers.get(server_id) if server_id else None
        if not self.current:
            self.stack.setCurrentWidget(self.empty)
            return
        self.stack.setCurrentIndex(1)
        self._update_header()
        last = self.shell.monitors.last.get(self.current.id) or self.ctx.monitoring_repo.latest(self.current.id)
        self._show_snapshot(last)
        self._load_history()

    def _update_header(self) -> None:
        s = self.current
        mm = self.shell.monitors
        on = mm.is_monitored(s.id)
        self.h_name.setText(s.name)
        self.h_host.setText(s.target)
        err = mm.errors.get(s.id)
        self.h_dot.set_state("offline" if err else "online" if on else "unknown")
        self.h_state.setText("Monitoring" if on else "Paused")
        self.h_state.setProperty("role", "badge-success" if on and not err else "badge-danger" if err else "badge")
        self.h_state.style().polish(self.h_state)
        self.btn_toggle.setText("Stop monitoring" if on else "Start monitoring")
        self.btn_toggle.setProperty("variant", "danger" if on else "primary")
        set_icon(self.btn_toggle, "stop" if on else "play", "danger" if on else "accent_text")
        self.btn_toggle.style().polish(self.btn_toggle)
        self.interval.blockSignals(True)
        iv = mm.intervals.get(s.id, int(self.ctx.settings.get("monitor_interval")))
        self.interval.setCurrentIndex(max(0, self.interval.findData(iv)))
        self.interval.blockSignals(False)
        self.error.setVisible(bool(err))
        self.error.setText(f"Last collection failed: {err}" if err else "")

    # ----------------------------------------------------------------- actions
    def _toggle(self) -> None:
        s = self.current
        if not s:
            return
        mm = self.shell.monitors
        if mm.is_monitored(s.id):
            mm.stop(s.id)
            self.ctx.log_activity("monitoring", f"Stopped monitoring {s.name}", server=s)
        else:
            mm.start(s.id, self.interval.currentData())
            self.ctx.log_activity("monitoring", f"Started monitoring {s.name} every {self.interval.currentData()}s", server=s)
        self._update_header()

    def _interval_changed(self) -> None:
        if self.current and self.shell.monitors.is_monitored(self.current.id):
            self.shell.monitors.set_interval(self.current.id, self.interval.currentData())

    def _collect_now(self) -> None:
        if self.current:
            self.shell.monitors.collect_now(self.current.id)
            self.toast(f"Collecting metrics from {self.current.name}…")

    # ----------------------------------------------------------------- data
    def _on_snapshot(self, server_id: int, snap: MonitoringSnapshot) -> None:
        self._fill_list()
        if self.current and server_id == self.current.id and self.isVisible():
            self._update_header()
            if snap.ssh_ok:
                self._show_snapshot(snap)
                self._load_history()

    def _show_snapshot(self, s: MonitoringSnapshot | None) -> None:
        if not s or not s.ssh_ok:
            for m in (self.m_cpu, self.m_mem, self.m_disk, self.m_swap):
                m.set(None)
            for t in (self.t_load, self.t_net, self.t_uptime, self.t_latency):
                t.set("—")
            self.mounts.setRowCount(0)
            return
        self.m_cpu.set(s.cpu_percent, f"{s.cpu_percent:.0f}%  ·  {s.cpu_count or '?'} cores" if s.cpu_percent is not None else None)
        self.m_mem.set(s.mem_percent, f"{fmt_bytes((s.mem_used_kb or 0) * 1024)} / {fmt_bytes((s.mem_total_kb or 0) * 1024)}"
                       if s.mem_total_kb else None)
        self.m_disk.set(s.disk_percent, f"{fmt_bytes((s.disk_used_kb or 0) * 1024)} / {fmt_bytes((s.disk_total_kb or 0) * 1024)}"
                        if s.disk_total_kb else None)
        self.m_swap.set(s.swap_percent, None if s.swap_percent is not None else "no swap")
        self.t_load.set(f"{s.load1:.2f}" if s.load1 is not None else "—",
                        f"5m {s.load5:.2f} · 15m {s.load15:.2f}" if s.load5 is not None else "")
        self.t_net.set(f"↓ {fmt_bytes(s.net_rx_rate, '/s')}" if s.net_rx_rate is not None else "—",
                       f"↑ {fmt_bytes(s.net_tx_rate, '/s')}" if s.net_tx_rate is not None else "rate after 2nd sample")
        self.t_uptime.set(fmt_duration(s.uptime_seconds), f"sampled {s.ts.replace('T', ' ')}")
        self.t_latency.set(f"{s.latency_ms:.0f} ms" if s.latency_ms is not None else "—", "TCP connect time")
        self.mounts.setRowCount(len(s.mounts))
        for r, m in enumerate(s.mounts):
            for c, v in enumerate([m["mount"], m["fs"], fmt_bytes(m["total_kb"] * 1024), fmt_bytes(m["used_kb"] * 1024),
                                   f"{m['percent']:.0f}%"]):
                self.mounts.setItem(r, c, QTableWidgetItem(v))

    def _load_history(self) -> None:
        if not self.current:
            return
        minutes = self.range.currentData()
        hist = [h for h in self.ctx.monitoring_repo.history(self.current.id, datetime.now() - timedelta(minutes=minutes))
                if h.ssh_ok]
        xs = []
        for h in hist:
            try:
                xs.append(datetime.fromisoformat(h.ts).timestamp())
            except ValueError:
                xs.append(0)

        def series(attr, scale=1.0):
            return [(getattr(h, attr) or 0) * scale for h in hist]

        self.cpu_curves[0].setData(xs, series("cpu_percent"))
        self.cpu_curves[1].setData(xs, series("mem_percent"))
        self.net_curves[0].setData(xs, series("net_rx_rate", 1 / 1024))
        self.net_curves[1].setData(xs, series("net_tx_rate", 1 / 1024))
        self.disk_curves[0].setData(xs, series("disk_percent"))
        self.disk_curves[1].setData(xs, series("load1", 10))
        now = datetime.now().timestamp()
        for _card, plot, _legend in (self.cpu_plot, self.net_plot, self.disk_plot):
            plot.setXRange(now - minutes * 60, now, padding=0.01)

    def on_show(self) -> None:
        if self.current:
            self._select(self.current.id)
        elif self.list.count():
            self.list.setCurrentRow(0)

    def on_theme_changed(self) -> None:
        p = theme.current()
        colors = [[p.accent, p.success], [p.accent, p.warning], [p.danger, p.muted]]
        for (card, plot, legend), curves, cols in ((self.cpu_plot, self.cpu_curves, colors[0]),
                                                   (self.net_plot, self.net_curves, colors[1]),
                                                   (self.disk_plot, self.disk_curves, colors[2])):
            self._style_plot(plot)
            for c, col in zip(curves, cols):
                c.setPen(pg.mkPen(col, width=2))
            legend.setLabelTextColor(p.muted)
        self._fill_list()
