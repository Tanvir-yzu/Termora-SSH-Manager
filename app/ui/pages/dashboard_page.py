"""Home dashboard: welcome hero, fleet stats, quick actions, server cards, recent connections and activity."""
from __future__ import annotations

import getpass
import sys
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QScrollArea,
                               QVBoxLayout, QWidget)

from app.models.models import Server
from app.ui.components.dashboard_widgets import (ActionTile, Chip, Hero, PcTile, ResponsiveGrid, Ring, ServerCard,
                                                 StatTile, hero_button)
from app.ui.components.widgets import Card, IconLabel, button, label, tool_button
from app.ui.pages.base import Page
from app.workers.tasks import run_task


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
        self.v.setContentsMargins(24, 20, 24, 24)
        self.v.setSpacing(14)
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
        if self.isVisible() and not getattr(self, "_shut_down", False):
            self._timer.start()

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        nav = self.ctx.bus.navigate.emit

        # hero
        self.hero = Hero()
        hl = QHBoxLayout(self.hero)
        hl.setContentsMargins(26, 20, 38, 20)
        hl.setSpacing(12)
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
        col.addSpacing(8)
        acts = QHBoxLayout()
        acts.setSpacing(10)
        local = hero_button("New terminal", "terminal", True, lambda: self._open_local("cmd"))
        local.setToolTip("Open Command Prompt" if sys.platform == "win32" else "Open local shell")
        acts.addWidget(local)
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
        self.banner_text = label("", wrap=True, selectable=True)
        bl = QHBoxLayout()
        bl.addWidget(IconLabel("alert", "warning", 20))
        bl.addWidget(self.banner_text, 1)
        bl.addWidget(button("Open settings", "settings", on_click=lambda: nav("settings")))
        self.banner.lay.addLayout(bl)
        self.banner.hide()
        self.v.addWidget(self.banner)

        # stats (wrap onto more rows instead of clipping when the window is narrow)
        self.s_servers = StatTile("server", "Servers", "accent", lambda: nav("servers"))
        self.s_online = StatTile("activity", "Online now", "success", lambda: nav("monitoring"))
        self.s_sessions = StatTile("terminal", "Open sessions", "violet", lambda: nav("terminal"))
        self.s_services = StatTile("link", "Services", "orange", lambda: nav("tunnels"))
        stats = ResponsiveGrid(min_width=178, spacing=12, balanced=True)
        stats.set_widgets([self.s_servers, self.s_online, self.s_sessions, self.s_services])
        self.v.addWidget(stats)

        # quick actions
        self.v.addLayout(self._section("Quick actions"))
        actions = ResponsiveGrid(min_width=174, spacing=10, balanced=True)
        actions.set_widgets([
            ActionTile("smartphone", "Remote Devices", "Manage Android phones and tablets", "teal",
                       lambda: nav("devices")),
            ActionTile("braces", "PowerShell", "Local PowerShell terminal", "sky",
                       lambda: self._open_local("powershell")),
            ActionTile("folder", "SFTP files", "Browse and transfer server files", "warning", lambda: nav("sftp")),
            ActionTile("link", "Port forwarding", "Reach databases and admin panels", "orange", lambda: nav("tunnels")),
            ActionTile("globe", "LAN Share", "Send files to your phone by QR", "accent", lambda: nav("share")),
            ActionTile("sparkles", "AI Assistant", "Explain errors, plan fixes", "violet", lambda: nav("ai")),
        ])
        self.v.addWidget(actions)

        # this PC (live, like Task Manager)
        self.pc_sub = label("Live performance of this computer", "muted", wrap=True)
        pc_head = self._section("This PC", self.pc_sub)
        self.pc_uptime = label("", "muted")
        pc_head.addWidget(self.pc_uptime)
        pc_head.addWidget(button("Task Manager", "activity", on_click=self._open_task_manager))
        self.v.addLayout(pc_head)
        self.pc_cpu = PcTile("cpu", "CPU", "#4f8cff")
        self.pc_mem = PcTile("memory", "Memory", "#a855f7")
        self.pc_disk = PcTile("disk", "Disk", "#22c55e")
        self.pc_net = PcTile("network", "Wi-Fi", "#f97316", second="#fbbf24", auto=True)
        self.pc_gpu = PcTile("chart", "GPU", "#14b8a6")
        self.pc_grid = ResponsiveGrid(min_width=150, spacing=12, balanced=True)
        self.pc_grid.set_widgets([self.pc_cpu, self.pc_mem, self.pc_disk, self.pc_net, self.pc_gpu])
        self.pc_grid.set_item_visible(self.pc_gpu, False)
        self.v.addWidget(self.pc_grid)
        self._sampler = None
        self._sampling = False
        self._pc_timer = QTimer(self, interval=2000, timeout=self._sample_pc)

        # servers
        self.server_hint = label("Double-click a card to open a terminal", "muted")
        head = self._section("Your servers", self.server_hint)
        head.addWidget(tool_button("refresh", "Check all servers now", self.shell.status.probe_all))
        head.addWidget(button("Manage", "server", on_click=lambda: nav("servers")))
        self.v.addLayout(head)
        self.servers = ResponsiveGrid(min_width=300, spacing=14)
        self.v.addWidget(self.servers)
        self.servers_empty = Card(margins=18, spacing=8)
        empty = QHBoxLayout()
        empty.setSpacing(14)
        empty.addWidget(Chip("server", "accent"))
        empty.addWidget(label("Add your first server to monitor its status and open SSH sessions here.",
                              "muted", wrap=True), 1)
        empty.addWidget(button("Add server", "plus", "primary",
                               on_click=lambda: self.shell.pages["servers"].add_server()))
        self.servers_empty.lay.addLayout(empty)
        self.v.addWidget(self.servers_empty)

        # recent + activity (stack vertically when the window is narrow)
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
        ac = Card(margins=18, spacing=8)
        ac.lay.addWidget(label("Recent activity", "h2"))
        self.activity = QListWidget()
        self.activity.setObjectName("DashList")
        self.activity.setMinimumHeight(250)
        ac.lay.addWidget(self.activity)
        recent_activity = ResponsiveGrid(min_width=380, spacing=14)
        recent_activity.set_widgets([rc, ac])
        self.v.addWidget(recent_activity)
        self.v.addStretch(1)

    @staticmethod
    def _section(title: str, sub: QLabel | None = None) -> QHBoxLayout:
        h = QHBoxLayout()
        h.setSpacing(10)
        col = QVBoxLayout()
        col.setSpacing(0)
        t = QLabel(title)
        t.setObjectName("SectionTitle")
        col.addWidget(t)
        if sub is not None:
            col.addWidget(sub)
        h.addLayout(col, 1)
        return h

    # ------------------------------------------------------------------ this PC
    def showEvent(self, e) -> None:
        super().showEvent(e)
        if not self._pc_timer.isActive():
            self._pc_timer.start()
            self._sample_pc()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self._pc_timer.stop()            # no sampling while another page is shown

    def _sample_pc(self) -> None:
        if self._sampling:
            return
        self._sampling = True

        def work():
            if self._sampler is None:
                from app.core.sysinfo import SystemSampler
                self._sampler = SystemSampler()
            return self._sampler.sample()

        def failed(e: BaseException) -> None:
            self._sampling = False
            self._pc_timer.stop()
            self.pc_sub.setText(f"Live data unavailable: {e}")

        run_task(work, on_done=self._show_pc, on_error=failed, context=self)

    def _show_pc(self, s) -> None:
        from app.core.sysinfo import fmt_bytes_rate, fmt_rate, fmt_uptime
        self._sampling = False
        smp = self._sampler
        gib = 1024 ** 3
        self.pc_sub.setText(f"{smp.host}  ·  {smp.cpu_name}")
        self.pc_uptime.setText(f"Up {fmt_uptime(s.uptime)}" + (f"  ·  {s.processes} processes" if s.processes else ""))
        self.pc_cpu.set("—" if s.cpu is None else f"{s.cpu:.0f}%",
                        f"{s.cpu_ghz:.2f} GHz" if s.cpu_ghz else "", "")
        self.pc_cpu.chart.push(s.cpu)
        mp = s.mem_percent
        self.pc_mem.set("—" if mp is None else f"{mp:.0f}%",
                        f"{s.mem_used / gib:.1f} / {s.mem_total / gib:.1f} GB in use" if s.mem_total else "")
        self.pc_mem.chart.push(mp)
        drive = "C:" if sys.platform == "win32" else "/"
        free = f"{drive} {s.disk_free / gib:.0f} GB free of {s.disk_total / gib:.0f} GB" if s.disk_total else ""
        self.pc_disk.set("—" if s.disk_active is None else f"{s.disk_active:.0f}%",
                         f"Read {fmt_bytes_rate(s.disk_read)} · Write {fmt_bytes_rate(s.disk_write)}\n{free}",
                         "active")
        self.pc_disk.chart.push(s.disk_active)
        self.pc_net.findChild(QLabel, "ActionTitle").setText(s.net_kind)
        self.pc_net.set(f"↓ {fmt_rate(s.net_rx)}", f"↑ {fmt_rate(s.net_tx)}  ·  {s.net_name}", "")
        self.pc_net.chart.push(s.net_rx, s.net_tx)
        if s.gpus:
            g = s.gpus[0]
            self.pc_gpu.findChild(QLabel, "ActionTitle").setText("GPU")
            bits = [g.name]
            if g.mem_total_mb:
                bits.append(f"{(g.mem_used_mb or 0) / 1024:.1f} / {g.mem_total_mb / 1024:.1f} GB memory")
            self.pc_gpu.set("—" if g.util is None else f"{g.util:.0f}%", "\n".join(bits),
                            f"{g.temp:.0f} °C" if g.temp is not None else "")
            self.pc_gpu.chart.push(g.util)
        self.pc_grid.set_item_visible(self.pc_gpu, bool(s.gpus))

    @staticmethod
    def _open_task_manager() -> None:
        import subprocess
        try:
            subprocess.Popen(["taskmgr.exe"])
        except OSError:
            pass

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
        bits.append(ver or ("OpenSSH ready" if self.ctx.openssh.available else "OpenSSH not found"))
        self.subtitle.setText("  ·  ".join(bits))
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
            import sys
            how = ("Install the Windows optional feature “OpenSSH Client”" if sys.platform == "win32"
                   else "Install the <code>openssh-client</code> package")
            self.banner_text.setText(f"<b>OpenSSH Client not found.</b> {how} or configure a custom OpenSSH folder "
                                     "in Settings.")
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
        self.server_hint.setVisible(bool(cards))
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

    def shutdown(self) -> None:
        self._shut_down = True              # late activity events must not refresh from a closed database
        self._timer.stop()
        self._pc_timer.stop()
        if self._sampler is not None:
            self._sampler.close()
