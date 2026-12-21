"""Server monitoring with per-server schedules, manual readings and history."""
from __future__ import annotations

from datetime import datetime, timedelta

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.models.models import MonitoringSnapshot, Server
from app.ui.components.dashboard_widgets import Chip, Hero
from app.ui.components.monitor_widgets import HistoryChart, ResourceCard, SummaryValue
from app.ui.components.widgets import (
    Card,
    EmptyState,
    ShortLabel,
    StatusDot,
    button,
    fmt_bytes,
    fmt_duration,
    fmt_pct,
    hbox,
    label,
    level_for,
    repolish,
    set_icon,
)
from app.ui.pages.base import Page, dot_icon
from app.workers.managers import INTERVALS

RANGES = (("15m", 15), ("1h", 60), ("6h", 360), ("24h", 1440), ("7d", 10080))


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

    def _build(self):
        self.root.setContentsMargins(22, 18, 22, 16)
        self.root.setSpacing(14)
        title = label("Monitoring")
        title.setObjectName("PageTitle")
        head = hbox(Chip("activity", "accent", 44, 23), title, spacing=10)
        self.active_count = label("", "badge")
        head.addWidget(self.active_count, 0, Qt.AlignVCenter)
        head.addStretch(1)
        self.servers = QComboBox()
        self.servers.setAccessibleName("Monitored server")
        self.servers.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.servers.setMinimumWidth(162)
        self.servers.setMaximumWidth(344)
        self.servers.currentIndexChanged.connect(self._select)
        head.addWidget(self.servers, 3)
        self.interval = QComboBox()
        self.interval.setAccessibleName("Collection interval")
        for seconds in INTERVALS:
            self.interval.addItem(f"Every {seconds} s", seconds)
        self.interval.currentIndexChanged.connect(self._interval_changed)
        self.btn_refresh = button("", "refresh", tooltip="Collect now", on_click=self._collect_now)
        self.btn_refresh.setAccessibleName("Collect now")
        self.btn_toggle = button("Start monitoring", "play", "primary", on_click=self._toggle)
        for w in (self.interval, self.btn_refresh, self.btn_toggle):
            head.addWidget(w)
        self.root.addLayout(head)

        self.stack = QStackedWidget()
        self.root.addWidget(self.stack, 1)
        self.empty = EmptyState("server", "Add a server to monitor",
                                "Save an SSH connection to track CPU, memory, disk and network use.",
                                button("Add server", "plus", "primary",
                                       on_click=lambda: self.shell.pages["servers"].add_server()))
        self.stack.addWidget(self.empty)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("ScrollContent")
        self.body = QVBoxLayout(body)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(12)
        self.scroll.setWidget(body)
        self.stack.addWidget(self.scroll)
        self._build_overview()
        self._build_history()

    def _build_overview(self):
        hero = Hero(contour_opacity=0.24)
        row = QHBoxLayout(hero)
        row.setContentsMargins(20, 16, 20, 16)
        row.setSpacing(14)
        identity = QVBoxLayout()
        identity.setSpacing(3)
        self.h_dot = StatusDot("unknown", 9)
        self.h_state = label("")
        self.h_state.setObjectName("MonitorStatus")
        identity.addLayout(hbox(self.h_dot, self.h_state, None, spacing=6))
        self.h_name = ShortLabel()
        self.h_name.setObjectName("MonitorName")
        self.h_host = ShortLabel()
        self.h_host.setObjectName("MonitorCaption")
        identity.addWidget(self.h_name)
        identity.addWidget(self.h_host)
        row.addLayout(identity, 16)
        self.t_uptime = SummaryValue("Uptime")
        self.t_latency = SummaryValue("Latency")
        self.t_load = SummaryValue("Load average")
        self.t_net = SummaryValue("Network")
        for tile, width in ((self.t_uptime, 10), (self.t_latency, 9), (self.t_load, 12), (self.t_net, 11)):
            divider = QFrame()
            divider.setObjectName("MonitorDivider")
            divider.setFixedSize(1, 56)
            row.addWidget(divider)
            row.addWidget(tile, width)
        self.body.addWidget(hero)

        self.error = label("", wrap=True, selectable=True)
        self.error.setObjectName("BannerDanger")
        self.error.setTextFormat(Qt.PlainText)
        self.error.setContentsMargins(12, 8, 12, 8)
        self.error.hide()
        self.body.addWidget(self.error)

        self.m_cpu = ResourceCard("CPU", "cpu", "accent")
        self.m_mem = ResourceCard("Memory", "memory", "cyan")
        self.m_disk = ResourceCard("Disk", "disk", "purple")
        self.m_swap = ResourceCard("Swap", "database", "warning")
        resources = QHBoxLayout()
        resources.setSpacing(12)
        for tile in (self.m_cpu, self.m_mem, self.m_disk, self.m_swap):
            resources.addWidget(tile, 1)
        self.body.addLayout(resources)

    def _build_history(self):
        self.sample_count = label("", "muted")
        self.ranges = QButtonGroup(self)
        period = QFrame()
        period.setObjectName("MonitorRanges")
        options = QHBoxLayout(period)
        options.setContentsMargins(3, 3, 3, 3)
        options.setSpacing(2)
        for text, minutes in RANGES:
            b = button(text)
            b.setCheckable(True)
            b.setChecked(minutes == 60)
            self.ranges.addButton(b, minutes)
            options.addWidget(b)
        self.ranges.idClicked.connect(self._load_history)
        self.body.addLayout(hbox(label("History", "h2"), self.sample_count, None, period, spacing=10))

        self.history_panel = QWidget()
        grid = QGridLayout(self.history_panel)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(12)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self.cpu_chart = HistoryChart("CPU & memory", [
            ("CPU %", "cpu_percent", "accent", 1), ("Memory %", "mem_percent", "cyan", 1)], percent=True)
        self.net_chart = HistoryChart("Network (KB/s)", [
            ("In", "net_rx_rate", "success", 1 / 1024), ("Out", "net_tx_rate", "warning", 1 / 1024)],
            placeholder="Network speed needs two readings.")
        self.disk_chart = HistoryChart("Disk & load", [
            ("Disk %", "disk_percent", "purple", 1), ("Load ×10", "load1", "warning", 10)])
        grid.addWidget(self.cpu_chart, 0, 0)
        grid.addWidget(self.net_chart, 0, 1)
        grid.addWidget(self.disk_chart, 1, 0)
        grid.addWidget(self._mount_card(), 1, 1)
        self.body.addWidget(self.history_panel, 1)
        self.no_data = Card()
        self.hint = label("", "muted", wrap=True)
        self.hint.setAlignment(Qt.AlignCenter)
        self.no_data.lay.addStretch()
        self.no_data.lay.addWidget(Chip("chart", "accent", 46, 24), 0, Qt.AlignCenter)
        self.no_data.lay.addWidget(label("No readings in this period", "h2"), 0, Qt.AlignCenter)
        self.no_data.lay.addWidget(self.hint)
        self.no_data.lay.addWidget(button("Collect now", "refresh", on_click=self._collect_now), 0, Qt.AlignCenter)
        self.no_data.lay.addStretch()
        self.no_data.setMinimumHeight(218)
        self.body.addWidget(self.no_data, 1)

    def _mount_card(self):
        card = Card(margins=14, spacing=8)
        card.lay.addLayout(hbox(label("Filesystems", "h2"), None, label("Latest reading", "muted")))
        self.mounts = QTableWidget(0, 5)
        self.mounts.setObjectName("MonitorMounts")
        self.mounts.setHorizontalHeaderLabels(["Mount", "Filesystem", "Size", "Used", "Usage"])
        self.mounts.verticalHeader().hide()
        self.mounts.verticalHeader().setDefaultSectionSize(34)
        self.mounts.setShowGrid(False)
        self.mounts.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.mounts.setSelectionBehavior(QAbstractItemView.SelectRows)
        header = self.mounts.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.mounts.setMinimumHeight(136)
        self.mounts.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        card.lay.addWidget(self.mounts, 1)
        self.no_mounts = label("Collect a new reading to see mounted filesystems.", "muted", wrap=True)
        self.no_mounts.setAlignment(Qt.AlignCenter)
        card.lay.addWidget(self.no_mounts, 1)
        return card

    def _fill_list(self):
        selected = self.current.id if self.current else None
        mm = self.shell.monitors
        servers = self.ctx.servers.list()
        with QSignalBlocker(self.servers):
            self.servers.clear()
            for i, server in enumerate(servers):
                self.servers.addItem(server.name, server.id)
                self.servers.setItemData(i, server.target, Qt.ToolTipRole)
                self._update_choice(i)
            self.servers.setCurrentIndex(max(0, self.servers.findData(selected)) if servers else -1)
        count = sum(mm.is_monitored(s.id) for s in servers)
        self.active_count.setText(f"{count} active")
        for w in (self.servers, self.active_count, self.interval, self.btn_refresh, self.btn_toggle):
            w.setVisible(bool(servers))
        self._select()

    def _update_choice(self, index):
        mm = self.shell.monitors
        sid = self.servers.itemData(index)
        state = "offline" if sid in mm.errors else "online" if mm.is_monitored(sid) else "unknown"
        self.servers.setItemIcon(index, dot_icon(state))

    def open_server(self, server_id: int):
        self.ctx.bus.navigate.emit(self.key)
        index = self.servers.findData(server_id)
        if index >= 0:
            self.servers.setCurrentIndex(index)

    def _select(self):
        sid = self.servers.currentData()
        changed = not self.current or self.current.id != sid
        self.current = self.ctx.servers.get(sid) if sid is not None else None
        if not self.current:
            self.stack.setCurrentWidget(self.empty)
            return
        self.stack.setCurrentWidget(self.scroll)
        if changed:
            self.scroll.verticalScrollBar().setValue(0)
        mm = self.shell.monitors
        if changed or mm.is_monitored(sid):
            iv = mm.intervals.get(sid, int(self.ctx.settings.get("monitor_interval")))
            with QSignalBlocker(self.interval):
                self.interval.setCurrentIndex(max(0, self.interval.findData(iv)))
        self._update_header()
        if self.isVisible():
            last = mm.last.get(sid) or self.ctx.monitoring_repo.latest(sid)
            self._show_snapshot(last)
            self._load_history()

    def _update_header(self):
        server = self.current
        mm = self.shell.monitors
        on = mm.is_monitored(server.id)
        err = mm.errors.get(server.id)
        self.servers.setToolTip(server.target)
        self.h_name.setText(server.name)
        self.h_host.setText(server.target)
        self.h_dot.set_state("offline" if err else "online" if on else "unknown")
        self.h_state.setText("Collection failed" if err and on else "Monitoring" if on else "Paused")
        self.h_dot.setToolTip(self.h_state.text())
        self.btn_toggle.setText("Stop monitoring" if on else "Start monitoring")
        self.btn_toggle.setProperty("variant", "danger" if on else "primary")
        set_icon(self.btn_toggle, "stop" if on else "play", "danger" if on else "accent_text")
        repolish(self.btn_toggle)
        self.error.setVisible(bool(err))
        self.error.setText(f"Last collection failed. {err}" if err else "")
        self.hint.setText("Waiting for a successful SSH reading." if on else
                          "Collect once or start monitoring to record metrics on a schedule.")

    def _toggle(self):
        s = self.current
        if not s:
            return
        mm = self.shell.monitors
        if mm.is_monitored(s.id):
            mm.stop(s.id)
            self.ctx.log_activity("monitoring", f"Stopped monitoring {s.name}", server=s)
        else:
            seconds = self.interval.currentData()
            mm.start(s.id, seconds)
            self.ctx.log_activity("monitoring", f"Started monitoring {s.name} every {seconds}s", server=s)

    def _interval_changed(self):
        if self.current and self.shell.monitors.is_monitored(self.current.id):
            self.shell.monitors.set_interval(self.current.id, self.interval.currentData())

    def _collect_now(self):
        if self.current:
            self.shell.monitors.collect_now(self.current.id)
            self.toast(f"Collecting metrics from {self.current.name}…")

    def _on_snapshot(self, server_id: int, snap: MonitoringSnapshot):
        i = self.servers.findData(server_id)
        if i >= 0:
            self._update_choice(i)
        if self.current and server_id == self.current.id and self.isVisible():
            self._update_header()
            if snap.ssh_ok:
                self._show_snapshot(snap)
            self._load_history()

    @staticmethod
    def _capacity(used, total):
        if used is None or not total:
            return ""
        return f"{fmt_bytes(used * 1024)} / {fmt_bytes(total * 1024)}"

    def _show_snapshot(self, s: MonitoringSnapshot | None):
        if not s or not s.ssh_ok:
            for tile in (self.m_cpu, self.m_mem, self.m_disk, self.m_swap):
                tile.set(None)
            for tile in (self.t_load, self.t_net, self.t_uptime, self.t_latency):
                tile.set("—")
            self._show_mounts([])
            return
        self.m_cpu.set(s.cpu_percent, f"{s.cpu_count} logical cores" if s.cpu_count else "Processor usage")
        self.m_mem.set(s.mem_percent, self._capacity(s.mem_used_kb, s.mem_total_kb))
        self.m_disk.set(s.disk_percent, self._capacity(s.disk_used_kb, s.disk_total_kb))
        self.m_swap.set(s.swap_percent, "Swap space used" if s.swap_percent is not None else "No swap reported")
        averages = [f"{mins}m {v:.2f}" for mins, v in ((5, s.load5), (15, s.load15)) if v is not None]
        self.t_load.set(f"{s.load1:.2f}" if s.load1 is not None else "—", " · ".join(averages))
        self.t_net.set(f"↓ {fmt_bytes(s.net_rx_rate, '/s')}" if s.net_rx_rate is not None else "—",
                       f"↑ {fmt_bytes(s.net_tx_rate, '/s')}" if s.net_tx_rate is not None else "Need 2 readings")
        try:
            sampled = datetime.fromisoformat(s.ts).strftime("%d %b %H:%M")
        except ValueError:
            sampled = s.ts
        self.t_uptime.set(fmt_duration(s.uptime_seconds), sampled)
        self.t_uptime.sub.setToolTip(f"Last successful sample at {s.ts.replace('T', ' ')}")
        self.t_latency.set(f"{s.latency_ms:.0f} ms" if s.latency_ms is not None else "—", "TCP connect")
        self._show_mounts(s.mounts)

    def _show_mounts(self, mounts):
        self.no_mounts.setVisible(not mounts)
        self.mounts.setVisible(bool(mounts))
        self.mounts.setRowCount(len(mounts))
        for row, mount in enumerate(mounts):
            values = [mount["mount"], mount["fs"], fmt_bytes(mount["total_kb"] * 1024),
                      fmt_bytes(mount["used_kb"] * 1024)]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.mounts.setItem(row, col, item)
            bar = QProgressBar()
            bar.setTextVisible(False)
            bar.setFixedHeight(5)
            bar.setProperty("level", level_for(mount["percent"]))
            bar.setValue(min(100, max(0, round(mount["percent"]))))
            usage = QWidget()
            usage.setAttribute(Qt.WA_TransparentForMouseEvents)
            layout = QVBoxLayout(usage)
            layout.setContentsMargins(5, 1, 6, 4)
            layout.setSpacing(1)
            layout.addWidget(label(fmt_pct(mount["percent"])))
            layout.addWidget(bar)
            self.mounts.setCellWidget(row, 4, usage)

    def _load_history(self):
        if not self.current:
            return
        now = datetime.now()
        start = now - timedelta(minutes=self.ranges.checkedId())
        limit = 5000
        rows = self.ctx.monitoring_repo.history(self.current.id, start, limit=limit)
        times = []
        snapshots = []
        for sample in rows:
            try:
                stamp = datetime.fromisoformat(sample.ts).timestamp()
            except (ValueError, OSError, OverflowError):
                continue
            times.append(stamp)
            snapshots.append(sample)
        readings = [t for t, s in zip(times, snapshots) if s.ssh_ok]
        self.history_panel.setVisible(bool(readings))
        self.no_data.setVisible(not readings)
        if readings:
            last = datetime.fromtimestamp(readings[-1])
            stamp = last.strftime("%H:%M:%S" if last.date() == now.date() else "%d %b %H:%M")
            count = len(readings)
            prefix = "Latest " if len(rows) == limit else ""
            self.sample_count.setText(f"{prefix}{count:,} reading{'s' if count != 1 else ''}  ·  Last at {stamp}")
        else:
            self.sample_count.clear()
        for chart in (self.cpu_chart, self.net_chart, self.disk_chart):
            chart.display(times, snapshots, start.timestamp(), now.timestamp())

    def on_show(self):
        self._select()

    def on_theme_changed(self):
        for chart in (self.cpu_chart, self.net_chart, self.disk_chart):
            chart.style_plot()
        for tile in (self.m_cpu, self.m_mem, self.m_disk, self.m_swap):
            tile.ring.update()
        for i in range(self.servers.count()):
            self._update_choice(i)
