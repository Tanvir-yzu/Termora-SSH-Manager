"""Dashboard: fleet overview, quick connect, recent connections and activity."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QAbstractItemView, QGridLayout, QHBoxLayout, QHeaderView, QListWidget,
                               QListWidgetItem, QProgressBar, QScrollArea, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from app.models.models import Server
from app.ui.components.widgets import (Card, EmptyState, IconLabel, StatCard, button, label, level_for,
                                       repolish, tool_button)
from app.ui.components import icons
from app.ui.pages.base import Page, dot_icon
from app.ui.themes import theme


def _ago(ts: str | None) -> str:
    if not ts:
        return "never"
    try:
        d = datetime.now() - datetime.fromisoformat(ts)
    except ValueError:
        return ts
    s = int(d.total_seconds())
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    if s < 86400:
        return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def _mini_bar(pct: float | None) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(4, 0, 8, 0)
    lay.setSpacing(6)
    bar = QProgressBar()
    bar.setRange(0, 100)
    bar.setFixedHeight(6)
    bar.setTextVisible(False)
    bar.setValue(int(pct or 0))
    bar.setProperty("level", level_for(pct))
    repolish(bar)
    lay.addWidget(bar, 1)
    t = label("—" if pct is None else f"{pct:.0f}%", "subtle")
    t.setFixedWidth(34)
    lay.addWidget(t)
    return w


class DashboardPage(Page):
    key = "dashboard"
    title = "Dashboard"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("ScrollContent")
        self.v = QVBoxLayout(body)
        self.v.setContentsMargins(28, 24, 28, 24)
        self.v.setSpacing(18)
        scroll.setWidget(body)
        self.root.addWidget(scroll)
        self._build()
        bus = self.ctx.bus
        for sig in (bus.servers_changed, bus.history_changed, bus.monitoring_changed):
            sig.connect(self._schedule)
        bus.server_status.connect(lambda *_: self._schedule())
        bus.snapshot.connect(lambda *_: self._schedule())
        bus.sessions_changed.connect(lambda n: self.c_sessions.set_value(str(n)))
        bus.activity_logged.connect(lambda _e: self._schedule())
        self._timer = QTimer(self, singleShot=True, interval=250, timeout=self.refresh)
        self.refresh()

    def _schedule(self) -> None:
        if self.isVisible():
            self._timer.start()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        self.greeting = label("", )
        self.greeting.setObjectName("PageTitle")
        col.addWidget(self.greeting)
        self.subtitle = label("", "muted")
        col.addWidget(self.subtitle)
        head.addLayout(col, 1)
        head.addWidget(button("Add server", "plus", "primary", on_click=lambda: self.shell.pages["servers"].add_server()))
        self.v.addLayout(head)

        self.banner = Card(margins=14, spacing=6)
        self.banner.setObjectName("BannerWarn")
        self.banner_text = label("", wrap=True)
        bl = QHBoxLayout()
        bl.addWidget(IconLabel("alert", "warning", 20))
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(button("Open settings", "settings", on_click=lambda: self.ctx.bus.navigate.emit("settings")))
        self.banner.lay.addLayout(bl)
        self.banner.hide()
        self.v.addWidget(self.banner)

        stats = QGridLayout()
        stats.setSpacing(14)
        self.c_total = StatCard("server", "SAVED SERVERS", "0", "accent")
        self.c_online = StatCard("check", "ONLINE", "0", "success")
        self.c_offline = StatCard("x", "OFFLINE", "0", "danger")
        self.c_sessions = StatCard("terminal", "ACTIVE SESSIONS", "0", "warning")
        for i, c in enumerate((self.c_total, self.c_online, self.c_offline, self.c_sessions)):
            stats.addWidget(c, 0, i)
        self.v.addLayout(stats)

        row = QHBoxLayout()
        row.setSpacing(14)
        # server status table
        status = Card(margins=16, spacing=10)
        sh = QHBoxLayout()
        sh.addWidget(label("Server status", "h2"))
        sh.addStretch(1)
        sh.addWidget(tool_button("refresh", "Probe all servers now", self.shell.status.probe_all))
        sh.addWidget(button("Monitoring", "activity", on_click=lambda: self.ctx.bus.navigate.emit("monitoring")))
        status.lay.addLayout(sh)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Server", "Address", "Latency", "CPU", "RAM", "Disk"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setStyleSheet("QTableWidget { border: none; }")
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        for c in (2, 3, 4, 5):
            hh.setSectionResizeMode(c, QHeaderView.Fixed)
            hh.resizeSection(c, 70 if c == 2 else 110)
        self.table.setMinimumHeight(260)
        self.table.doubleClicked.connect(self._open_row)
        status.lay.addWidget(self.table, 1)
        self.status_empty = EmptyState("server", "No servers yet", "Add a server to see its status here.")
        status.lay.addWidget(self.status_empty)
        row.addWidget(status, 3)

        # quick connect
        quick = Card(margins=16, spacing=8)
        quick.lay.addWidget(label("Quick connect", "h2"))
        quick.lay.addWidget(label("Favorites and recently used servers", "subtle"))
        self.quick = QVBoxLayout()
        self.quick.setSpacing(6)
        quick.lay.addLayout(self.quick)
        quick.lay.addStretch(1)
        quick.setMinimumWidth(300)
        row.addWidget(quick, 2)
        self.v.addLayout(row)

        row2 = QHBoxLayout()
        row2.setSpacing(14)
        rc = Card(margins=16, spacing=8)
        rh = QHBoxLayout()
        rh.addWidget(label("Recent connections", "h2"))
        rh.addStretch(1)
        rh.addWidget(button("History", "history", on_click=lambda: self.ctx.bus.navigate.emit("history")))
        rc.lay.addLayout(rh)
        self.recent = QListWidget()
        self.recent.setStyleSheet("QListWidget { border: none; }")
        self.recent.setMinimumHeight(220)
        rc.lay.addWidget(self.recent)
        row2.addWidget(rc, 1)
        ac = Card(margins=16, spacing=8)
        ac.lay.addWidget(label("Recent activity", "h2"))
        self.activity = QListWidget()
        self.activity.setStyleSheet("QListWidget { border: none; }")
        self.activity.setMinimumHeight(220)
        ac.lay.addWidget(self.activity)
        row2.addWidget(ac, 1)
        self.v.addLayout(row2)
        self.v.addStretch(1)

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        h = datetime.now().hour
        self.greeting.setText("Good morning" if h < 12 else "Good afternoon" if h < 18 else "Good evening")
        servers = self.ctx.servers.list()
        st = self.shell.status
        online, offline = st.counts()
        monitored = len(self.shell.monitors.timers)
        self.subtitle.setText(f"{len(servers)} servers · {monitored} monitored · OpenSSH {self.ctx.openssh.version or 'not found'}")
        self.c_total.set_value(str(len(servers)))
        self.c_online.set_value(str(online))
        self.c_offline.set_value(str(offline))
        self.c_sessions.set_value(str(self.shell.pages["terminal"].active_count()))
        if not self.ctx.openssh.available:
            self.banner_text.setText("<b>OpenSSH Client not found.</b> Install the Windows optional feature "
                                     "“OpenSSH Client” or configure a custom OpenSSH folder in Settings.")
            self.banner.show()
        else:
            self.banner.hide()
        self._fill_status(servers)
        self._fill_quick(servers)
        self._fill_recent()
        self._fill_activity()

    def _fill_status(self, servers: list[Server]) -> None:
        snaps = self.ctx.monitoring_repo.latest_all()
        st = self.shell.status
        self.table.setRowCount(len(servers))
        for r, s in enumerate(servers):
            state = st.state(s.id)
            name = QTableWidgetItem(s.name)
            name.setIcon(dot_icon(state))
            name.setData(Qt.UserRole, s.id)
            self.table.setItem(r, 0, name)
            self.table.setItem(r, 1, QTableWidgetItem(s.target))
            probe = st.status.get(s.id)
            lat = f"{probe.latency_ms:.0f} ms" if probe and probe.online and probe.latency_ms is not None else "—"
            self.table.setItem(r, 2, QTableWidgetItem(lat))
            snap = snaps.get(s.id)
            for c, v in ((3, snap.cpu_percent if snap else None), (4, snap.mem_percent if snap else None),
                         (5, snap.disk_percent if snap else None)):
                self.table.setCellWidget(r, c, _mini_bar(v))
        self.table.setVisible(bool(servers))
        self.status_empty.setVisible(not servers)

    def _fill_quick(self, servers: list[Server]) -> None:
        while self.quick.count():
            item = self.quick.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        fav = [s for s in servers if s.favorite]
        recent = sorted([s for s in servers if s.last_connected_at and not s.favorite],
                        key=lambda s: s.last_connected_at or "", reverse=True)
        picks = (fav + recent)[:6] or servers[:6]
        if not picks:
            self.quick.addWidget(label("No servers yet.", "muted"))
            return
        for s in picks:
            row = Card(flat=True, margins=8, spacing=0)
            hl = QHBoxLayout()
            hl.setSpacing(8)
            ic = IconLabel("star" if s.favorite else "server", "warning" if s.favorite else "muted", 15)
            hl.addWidget(ic)
            col = QVBoxLayout()
            col.setSpacing(0)
            col.addWidget(label(s.name))
            col.addWidget(label(f"{s.target} · {_ago(s.last_connected_at)}", "subtle"))
            hl.addLayout(col, 1)
            hl.addWidget(tool_button("folder", "Open SFTP", lambda sid=s.id: self.ctx.bus.open_sftp.emit(sid)))
            hl.addWidget(tool_button("terminal", "Open terminal", lambda sid=s.id: self.ctx.bus.open_terminal.emit(sid), "accent"))
            row.lay.addLayout(hl)
            self.quick.addWidget(row)

    def _fill_recent(self) -> None:
        self.recent.clear()
        kinds = {"terminal": "terminal", "sftp": "folder", "test": "zap", "monitor": "activity"}
        status_role = {"success": "success", "closed": "muted", "failed": "danger", "active": "accent"}
        for rec in self.ctx.history.recent(12):
            it = QListWidgetItem(f"{rec.server_name}  ·  {rec.kind}  ·  {rec.status}\n{_ago(rec.started_at)}"
                                 + (f"  ·  {rec.message[:60]}" if rec.message else ""))
            color = getattr(theme.current(), status_role.get(rec.status, "muted"))
            it.setIcon(icons.icon(kinds.get(rec.kind, "plug"), color, 16))
            self.recent.addItem(it)
        if not self.recent.count():
            self.recent.addItem("No connections yet")

    def _fill_activity(self) -> None:
        self.activity.clear()
        role = {"info": "accent", "warning": "warning", "error": "danger"}
        for e in self.ctx.activity_repo.recent(15):
            it = QListWidgetItem(f"{e.message}\n{e.category} · {_ago(e.ts)}")
            it.setIcon(icons.icon("alert" if e.level != "info" else "info",
                                  getattr(theme.current(), role.get(e.level, "muted")), 16))
            self.activity.addItem(it)
        if not self.activity.count():
            self.activity.addItem("No activity yet")

    def _open_row(self, idx) -> None:
        sid = self.table.item(idx.row(), 0).data(Qt.UserRole)
        self.ctx.bus.open_terminal.emit(sid)

    def on_show(self) -> None:
        self.refresh()

    def on_theme_changed(self) -> None:
        for c in (self.c_total, self.c_online, self.c_offline, self.c_sessions):
            c.refresh_theme()
        self.refresh()
