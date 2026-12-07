"""Home dashboard: welcome hero, fleet stats, quick actions, server cards, recent connections and activity."""
from __future__ import annotations

import getpass
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QScrollArea,
                               QVBoxLayout, QWidget)

from app.models.models import Server
from app.ui.components.dashboard_widgets import (ActionTile, Chip, Hero, ResponsiveGrid, Ring, ServerCard, StatTile,
                                                 hero_button)
from app.ui.components.widgets import Card, EmptyState, IconLabel, button, label, tool_button
from app.ui.pages.base import Page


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


def _list_row(icon_name: str, role: str, title: str, meta: str, right: str) -> QWidget:
    """Two-line list row: tinted icon chip · title/meta · time on the right."""
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(4, 6, 8, 6)
    h.setSpacing(12)
    h.addWidget(Chip(icon_name, role, 34, 16), 0, Qt.AlignVCenter)
    col = QVBoxLayout()
    col.setSpacing(1)
    t = label(title)
    t.setObjectName("RowTitle")
    col.addWidget(t)
    col.addWidget(label(meta, "subtle"))
    h.addLayout(col, 1)
    h.addWidget(label(right, "subtle"), 0, Qt.AlignVCenter)
    return w


def _display_name() -> str:
    try:
        name = getpass.getuser()
    except Exception:  # noqa: BLE001
        return ""
    return name[:1].upper() + name[1:] if name else ""


class DashboardPage(Page):
    key = "dashboard"
    title = "Dashboard"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("ScrollContent")
        self.v = QVBoxLayout(body)
        self.v.setContentsMargins(30, 26, 30, 28)
        self.v.setSpacing(20)
        scroll.setWidget(body)
        self.root.addWidget(scroll)
        self._build()
        bus = self.ctx.bus
        for sig in (bus.servers_changed, bus.history_changed, bus.monitoring_changed):
            sig.connect(self._schedule)
        bus.server_status.connect(lambda *_: self._schedule())
        bus.snapshot.connect(lambda *_: self._schedule())
        bus.sessions_changed.connect(lambda _n: self._schedule())
        bus.activity_logged.connect(lambda _e: self._schedule())
        tunnels = self.shell.pages.get("tunnels")
        if tunnels:
            tunnels.manager.state_changed.connect(lambda *_: self._schedule())
        self._timer = QTimer(self, singleShot=True, interval=250, timeout=self.refresh)
        self.refresh()

    def _schedule(self) -> None:
        if self.isVisible():
            self._timer.start()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        nav = self.ctx.bus.navigate.emit

        # hero
        self.hero = Hero()
        hl = QHBoxLayout(self.hero)
        hl.setContentsMargins(30, 26, 30, 26)
        hl.setSpacing(24)
        col = QVBoxLayout()
        col.setSpacing(4)
        self.date = QLabel("")
        self.date.setObjectName("HeroDate")
        self.greeting = QLabel("")
        self.greeting.setObjectName("HeroTitle")
        self.subtitle = QLabel("")
        self.subtitle.setObjectName("HeroText")
        self.subtitle.setWordWrap(True)
        col.addWidget(self.date)
        col.addWidget(self.greeting)
        col.addWidget(self.subtitle)
        col.addSpacing(12)
        acts = QHBoxLayout()
        acts.setSpacing(10)
        acts.addWidget(hero_button("New terminal", "terminal", True, lambda: self._open_local("cmd")))
        self.btn_connect = hero_button("Connect to server", "plug", False, self._connect_menu)
        acts.addWidget(self.btn_connect)
        acts.addWidget(hero_button("Add server", "plus", False, lambda: self.shell.pages["servers"].add_server()))
        acts.addStretch(1)
        col.addLayout(acts)
        hl.addLayout(col, 1)
        self.ring = Ring()
        hl.addWidget(self.ring, 0, Qt.AlignVCenter)
        self.v.addWidget(self.hero)

        self.banner = Card(margins=14, spacing=6)
        self.banner.setObjectName("BannerWarn")
        self.banner_text = label("", wrap=True)
        bl = QHBoxLayout()
        bl.addWidget(IconLabel("alert", "warning", 20))
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(button("Open settings", "settings", on_click=lambda: nav("settings")))
        self.banner.lay.addLayout(bl)
        self.banner.hide()
        self.v.addWidget(self.banner)

        # stats
        stats = QGridLayout()
        stats.setSpacing(14)
        self.s_servers = StatTile("server", "Servers", "accent", lambda: nav("servers"))
        self.s_online = StatTile("activity", "Online now", "success", lambda: nav("monitoring"))
        self.s_sessions = StatTile("terminal", "Open sessions", "violet", lambda: nav("terminal"))
        self.s_services = StatTile("link", "Tunnels & sharing", "orange", lambda: nav("tunnels"))
        for i, t in enumerate((self.s_servers, self.s_online, self.s_sessions, self.s_services)):
            stats.addWidget(t, 0, i)
            stats.setColumnStretch(i, 1)
        self.v.addLayout(stats)

        # quick actions
        self.v.addLayout(self._section("Quick actions", "Start something in one click"))
        actions = ResponsiveGrid(min_width=170, spacing=14)
        actions.set_widgets([
            ActionTile("terminal", "Command Prompt", "Local CMD terminal", "accent", lambda: self._open_local("cmd")),
            ActionTile("braces", "PowerShell", "Local PowerShell terminal", "sky",
                       lambda: self._open_local("powershell")),
            ActionTile("folder", "SFTP files", "Browse and transfer server files", "warning", lambda: nav("sftp")),
            ActionTile("link", "Port forwarding", "Reach databases and admin panels", "orange", lambda: nav("tunnels")),
            ActionTile("globe", "LAN Share", "Send files to your phone by QR", "teal", lambda: nav("share")),
            ActionTile("sparkles", "AI Assistant", "Explain errors, plan fixes", "violet", lambda: nav("ai")),
        ])
        self.v.addWidget(actions)

        # servers
        head = self._section("Your servers", "Double-click a card to open a terminal")
        head.addWidget(tool_button("refresh", "Check all servers now", self.shell.status.probe_all))
        head.addWidget(button("Manage", "server", on_click=lambda: nav("servers")))
        self.v.addLayout(head)
        self.servers = ResponsiveGrid(min_width=300, spacing=14)
        self.v.addWidget(self.servers)
        self.servers_empty = Card(margins=18, spacing=8)
        self.servers_empty.lay.addWidget(EmptyState(
            "server", "No servers yet", "Add your first server to see its status, load and quick actions here.",
            button("Add server", "plus", "primary", on_click=lambda: self.shell.pages["servers"].add_server())))
        self.v.addWidget(self.servers_empty)

        # recent + activity
        row = QHBoxLayout()
        row.setSpacing(14)
        rc = Card(margins=18, spacing=8)
        rh = QHBoxLayout()
        rh.addWidget(label("Recent connections", "h2"))
        rh.addStretch(1)
        rh.addWidget(button("History", "history", on_click=lambda: nav("history")))
        rc.lay.addLayout(rh)
        self.recent = QListWidget()
        self.recent.setObjectName("DashList")
        self.recent.setMinimumHeight(250)
        rc.lay.addWidget(self.recent)
        row.addWidget(rc, 1)
        ac = Card(margins=18, spacing=8)
        ac.lay.addWidget(label("Recent activity", "h2"))
        self.activity = QListWidget()
        self.activity.setObjectName("DashList")
        self.activity.setMinimumHeight(250)
        ac.lay.addWidget(self.activity)
        row.addWidget(ac, 1)
        self.v.addLayout(row)
        self.v.addStretch(1)

    @staticmethod
    def _section(title: str, sub: str) -> QHBoxLayout:
        h = QHBoxLayout()
        h.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(0)
        t = QLabel(title)
        t.setObjectName("SectionTitle")
        col.addWidget(t)
        col.addWidget(label(sub, "subtle"))
        h.addLayout(col, 1)
        return h

    # ------------------------------------------------------------------ actions
    def _open_local(self, kind: str) -> None:
        self.ctx.bus.navigate.emit("terminal")
        self.shell.pages["terminal"].open_local(kind)

    def _connect_menu(self) -> None:
        servers = self.ctx.servers.list()
        m = QMenu(self)
        if not servers:
            m.addAction("Add a server first…", lambda: self.shell.pages["servers"].add_server())
        for s in sorted(servers, key=lambda s: (not s.favorite, s.name.lower())):
            text = ("★  " if s.favorite else "") + f"{s.name}   ·   {s.target}"
            m.addAction(text, lambda sid=s.id: self.ctx.bus.open_terminal.emit(sid))
        m.exec(self.btn_connect.mapToGlobal(self.btn_connect.rect().bottomLeft()))

    # ------------------------------------------------------------------ data
    def refresh(self) -> None:
        now = datetime.now()
        h = now.hour
        hello = "Good morning" if h < 12 else "Good afternoon" if h < 18 else "Good evening"
        who = _display_name()
        self.greeting.setText(f"{hello}, {who}" if who else hello)
        self.date.setText(now.strftime("%A, %d %B").upper())
        servers = self.ctx.servers.list()
        st = self.shell.status
        online, offline = st.counts()
        sessions = self.shell.pages["terminal"].active_count()
        version = self.ctx.openssh.version or ""
        ver = version.replace("OpenSSH_for_Windows_", "OpenSSH ").replace("OpenSSH OpenSSH", "OpenSSH")
        bits = [f"{len(servers)} server{'s' if len(servers) != 1 else ''}"]
        if sessions:
            bits.append(f"{sessions} open session{'s' if sessions != 1 else ''}")
        bits.append(ver or "OpenSSH not found")
        self.subtitle.setText("Your Servers. One Terminal.   ·   " + "  ·  ".join(bits))
        self.ring.set_values(online, len(servers), "online")

        fav = sum(1 for s in servers if s.favorite)
        self.s_servers.set(str(len(servers)), f"{fav} favorite{'s' if fav != 1 else ''}" if fav else "Saved profiles")
        unknown = max(0, len(servers) - online - offline)
        self.s_online.set(str(online), f"{offline} offline" + (f" · {unknown} unchecked" if unknown else ""))
        self.s_sessions.set(str(sessions), "Terminals and SSH")
        tunnels = self.shell.pages.get("tunnels")
        share = self.shell.pages.get("share")
        running = tunnels.manager.active_count() if tunnels else 0
        sharing = bool(share and share.server.running)
        public = bool(share and share.tunnel.url)
        self.s_services.set(str(running + int(sharing)),
                            f"{running} tunnel{'s' if running != 1 else ''} · LAN Share "
                            + ("on internet" if public else "on" if sharing else "off"))

        if not self.ctx.openssh.available:
            self.banner_text.setText("<b>OpenSSH Client not found.</b> Install the Windows optional feature "
                                     "“OpenSSH Client” or configure a custom OpenSSH folder in Settings.")
            self.banner.show()
        else:
            self.banner.hide()
        self._fill_servers(servers)
        self._fill_recent()
        self._fill_activity()

    def _fill_servers(self, servers: list[Server]) -> None:
        snaps = self.ctx.monitoring_repo.latest_all()
        st = self.shell.status
        order = sorted(servers, key=lambda s: (not s.favorite, s.last_connected_at is None,
                                               -(datetime.fromisoformat(s.last_connected_at).timestamp()
                                                 if s.last_connected_at else 0), s.name.lower()))
        cards = []
        for s in order[:12]:
            probe = st.status.get(s.id)
            lat = f"{probe.latency_ms:.0f} ms" if probe and probe.online and probe.latency_ms is not None else ""
            snap = snaps.get(s.id)
            hint = f"Last connected {_ago(s.last_connected_at)}" if s.last_connected_at else ""
            cards.append(ServerCard(
                s.name, s.target, st.state(s.id), s.favorite, lat, hint,
                snap.cpu_percent if snap else None, snap.mem_percent if snap else None,
                snap.disk_percent if snap else None,
                on_terminal=lambda sid=s.id: self.ctx.bus.open_terminal.emit(sid),
                on_sftp=lambda sid=s.id: self.ctx.bus.open_sftp.emit(sid)))
        self.servers.set_widgets(cards)
        self.servers.setVisible(bool(cards))
        self.servers_empty.setVisible(not cards)

    def _fill_recent(self) -> None:
        self.recent.clear()
        kinds = {"terminal": ("terminal", "accent"), "sftp": ("folder", "warning"), "test": ("zap", "violet"),
                 "monitor": ("activity", "success")}
        status_role = {"failed": "danger"}
        for rec in self.ctx.history.recent(12):
            icon, role = kinds.get(rec.kind, ("plug", "accent"))
            meta = f"{rec.kind} · {rec.status}" + (f" · {rec.message[:48]}" if rec.message else "")
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 54))
            self.recent.addItem(it)
            self.recent.setItemWidget(it, _list_row(icon, status_role.get(rec.status, role), rec.server_name, meta,
                                                    _ago(rec.started_at)))
        if not self.recent.count():
            self.recent.addItem("No connections yet")

    def _fill_activity(self) -> None:
        self.activity.clear()
        icons = {"share": ("globe", "teal"), "tunnel": ("link", "orange"), "security": ("shield", "violet"),
                 "sftp": ("folder", "warning"), "connection": ("plug", "accent"), "keys": ("key", "sky"),
                 "terminal": ("terminal", "accent")}
        for e in self.ctx.activity_repo.recent(15):
            icon, role = icons.get(e.category, ("info", "accent"))
            if e.level == "error":
                icon, role = "alert", "danger"
            elif e.level == "warning":
                role = "warning"
            it = QListWidgetItem()
            it.setSizeHint(QSize(0, 54))
            self.activity.addItem(it)
            self.activity.setItemWidget(it, _list_row(icon, role, e.message, e.category, _ago(e.ts)))
        if not self.activity.count():
            self.activity.addItem("No activity yet")

    def on_show(self) -> None:
        self.refresh()

    def on_theme_changed(self) -> None:
        self.refresh()
        self.update()
