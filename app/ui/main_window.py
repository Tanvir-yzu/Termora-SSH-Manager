"""Main application window: sidebar navigation, page stack, status bar, toasts."""
from __future__ import annotations

from pathlib import Path

import ctypes
import logging

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QMainWindow, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QToolButton,
                               QVBoxLayout, QWidget)

import config
from app.core.context import AppContext
from app.services.key_service import AGENT_UNAVAILABLE
from app.ui.components.widgets import Spinner, StatusDot, ToastManager, confirm, label, retint, set_icon, tool_button
from app.ui.pages.about_page import AboutPage
from app.ui.pages.ai_page import AIPage
from app.ui.pages.base import Page
from app.ui.pages.dashboard_page import DashboardPage
from app.ui.pages.automation_page import AutomationPage
from app.ui.pages.device_monitor_page import DeviceMonitorPage
from app.ui.pages.devices_page import DevicesPage
from app.ui.pages.media_page import MediaPage
from app.ui.pages.notifications_page import NotificationsPage
from app.ui.pages.plugin_store_page import PluginStorePage
from app.ui.pages.transfers_page import TransfersPage
from app.ui.pages.history_page import HistoryPage
from app.ui.pages.keys_page import KeysPage
from app.ui.pages.monitoring_page import MonitoringPage
from app.ui.pages.servers_page import ServersPage
from app.ui.pages.settings_page import SettingsPage
from app.ui.pages.sftp_page import SftpPage
from app.ui.pages.share_page import SharePage
from app.ui.pages.terminal_page import TerminalPage
from app.ui.pages.tunnels_page import TunnelsPage
from app.ui.themes import theme
from app.ui import wheel_guard
from app.workers.managers import MonitorManager, StatusMonitor
from app.workers.tasks import run_task

log = logging.getLogger(__name__)

NAV = [
    ("WORKSPACE", None, None),
    ("dashboard", "Dashboard", "dashboard"),
    ("servers", "Server Manager", "server"),
    ("terminal", "Terminal", "terminal"),
    ("sftp", "SFTP Files", "folder"),
    ("tunnels", "Port Forwarding", "link"),
    ("share", "LAN Share", "globe"),
    ("keys", "SSH Keys", "key"),
    ("monitoring", "Monitoring", "activity"),
    ("ai", "AI Assistant", "sparkles"),
    ("DEVICES", None, None),
    ("devices", "Remote Devices", "smartphone"),
    ("devices:all", "All Devices", ""),          # sub-items: "" icon = indented filter shortcut
    ("devices:usb", "USB Devices", ""),
    ("devices:wifi", "Wi-Fi Devices", ""),
    ("devmonitor", "Device Monitor", ""),
    ("transfers", "Transfers", ""),
    ("media", "Media Studio", ""),
    ("automation", "Automation", ""),
    ("SYSTEM", None, None),
    ("store", "Plugin Store", "package"),
    ("history", "History", "history"),
    ("settings", "Settings", "settings"),
    ("about", "About", "info"),
]

# Pages nested under "Remote Devices": the parent stays highlighted while one is active.
DEVICE_SUB_KEYS = {"devmonitor", "transfers", "media", "automation"}


def draw_logo(size: int) -> QPixmap:
    """Application logo: rounded tile with a terminal prompt glyph."""
    ratio = 2
    px = QPixmap(size * ratio, size * ratio)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    s = size * ratio
    grad = QLinearGradient(0, 0, s, s)
    grad.setColorAt(0, QColor("#4f8cff"))
    grad.setColorAt(1, QColor("#22d3ee"))
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, s, s), s * 0.24, s * 0.24)
    p.fillPath(path, grad)
    pen = QPen(QColor("white"), s * 0.085, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.drawPolyline([QPointF(s * 0.26, s * 0.32), QPointF(s * 0.46, s * 0.5), QPointF(s * 0.26, s * 0.68)])
    p.drawLine(QPointF(s * 0.54, s * 0.70), QPointF(s * 0.76, s * 0.70))
    p.end()
    px.setDevicePixelRatio(ratio)
    return px


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext):
        super().__init__()
        wheel_guard.install()   # the wheel scrolls pages instead of changing values under the pointer
        self.ctx = ctx
        self.setWindowTitle(config.APP_WINDOW_TITLE)
        icon = QApplication.windowIcon()
        self.setWindowIcon(self.app_icon() if icon.isNull() else icon)
        self.resize(1440, 900)
        self.setMinimumSize(1100, 680)
        self.status = StatusMonitor(ctx, self)
        self.monitors = MonitorManager(ctx, self)
        self.pages: dict[str, Page] = {}
        from app.plugins.manager import PluginManager
        self.plugins = PluginManager(ctx, parent=self)        # before _build: Settings → Plugins uses it
        from app.services.plugin_store.store_service import PluginStoreService
        self.store = PluginStoreService(ctx, self.plugins)     # sets the plugin start policy before plugins start
        self.plugin_pages: dict[str, Page] = {}
        self._build()
        self.toasts = ToastManager(self.centralWidget())
        ctx.bus.toast.connect(self.toasts.show)
        ctx.bus.navigate.connect(self.navigate)
        ctx.bus.sessions_changed.connect(self._sessions_changed)
        ctx.bus.monitoring_changed.connect(self.update_status_bar)
        ctx.notifications.added.connect(lambda _n: self.update_bell())
        ctx.notifications.changed.connect(self.update_bell)
        self._agent_timer = QTimer(self, interval=60000, timeout=self._check_agent)
        self._connect_plugins()
        self.update_bell()
        self.navigate("dashboard")
        self._apply_titlebar()

    # ------------------------------------------------------------------ assets
    @staticmethod
    def app_logo(size: int = 32) -> QPixmap:
        icons = config.resource_dir() / "icons"
        for name in ("app@2x.png", "app.png"):           # the 512 px version keeps HiDPI screens sharp
            path = icons / name
            if path.is_file():
                px = QPixmap(str(path))
                if not px.isNull():
                    return _scaled(px, size)
        return draw_logo(size)

    @staticmethod
    def brand_artwork(height: int) -> QPixmap | None:
        """The full Termora logo (emblem, wordmark and tagline), or None if it is not bundled."""
        path = config.resource_dir() / "brand" / "termora_logo.png"
        px = QPixmap(str(path)) if path.is_file() else QPixmap()
        if px.isNull():
            return None
        scaled = _scaled(px, height)
        # Rounded corners, matching the app's cards.
        out = QPixmap(scaled.size())
        out.setDevicePixelRatio(scaled.devicePixelRatio())
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        clip = QPainterPath()
        logical = scaled.size() / scaled.devicePixelRatio()
        clip.addRoundedRect(QRectF(0, 0, logical.width(), logical.height()), 14, 14)
        p.setClipPath(clip)
        p.drawPixmap(0, 0, scaled)
        p.end()
        return out

    @staticmethod
    def app_icon() -> QIcon:
        # A file-backed QIcon can be non-null even when Qt cannot decode it.
        for name in ("app.ico", "app.png"):
            path = config.resource_dir() / "icons" / name
            if path.is_file():
                icon = QIcon(str(path))
                if not icon.pixmap(32, 32).isNull():
                    return icon
        icon = QIcon()
        for s in (16, 24, 32, 48, 64, 128, 256):
            icon.addPixmap(draw_logo(s))
        return icon

    # ------------------------------------------------------------------ layout
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_sidebar())
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)
        outer.addWidget(self._build_status_bar())
        self.setCentralWidget(root)

        # Construction order matters: the dashboard reads other pages.
        for cls in (ServersPage, TerminalPage, SftpPage, TunnelsPage, SharePage, KeysPage, MonitoringPage, AIPage, HistoryPage,
                    DevicesPage, DeviceMonitorPage, TransfersPage, MediaPage, AutomationPage, NotificationsPage,
                    PluginStorePage, SettingsPage, AboutPage, DashboardPage):
            page = cls(self)
            self.pages[page.key] = page
        for key, text, _ in NAV:
            if text and ":" not in key:
                self.stack.addWidget(self.pages[key])
        self.stack.addWidget(self.pages["notifications"])     # opened from the sidebar bell

    def _build_sidebar(self) -> QWidget:
        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(240)
        v = QVBoxLayout(side)
        v.setContentsMargins(14, 20, 14, 14)
        v.setSpacing(3)
        brand = QHBoxLayout()
        brand.setSpacing(10)
        logo = QLabel()
        logo.setPixmap(self.app_logo(34))
        brand.addWidget(logo)
        col = QVBoxLayout()
        col.setSpacing(0)
        t = QLabel(config.APP_NAME)
        t.setObjectName("BrandTitle")
        sub = QLabel(config.APP_TAGLINE)
        sub.setToolTip(f"{config.APP_FULL_NAME} v{config.APP_VERSION}")
        sub.setObjectName("BrandSub")
        col.addWidget(t)
        col.addWidget(sub)
        brand.addLayout(col, 1)
        v.addLayout(brand)
        v.addSpacing(14)
        # The navigation scrolls when the window is shorter than the list (small screens, high DPI).
        nav_scroll = QScrollArea()
        nav_scroll.setObjectName("NavScroll")
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        nav_host = QWidget()
        nav = QVBoxLayout(nav_host)
        nav.setContentsMargins(0, 0, 0, 0)
        nav.setSpacing(3)
        nav_scroll.setWidget(nav_host)
        self._nav_layout = nav
        v.addWidget(nav_scroll, 1)
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        self.nav_sub_buttons: dict[str, QPushButton] = {}
        sub_group = QButtonGroup(self)
        sub_group.setExclusive(True)
        self._nav_sub_group = sub_group
        for key, text, icon_name in NAV:
            if text is None and key == "SYSTEM":
                # plugin sidebar panels go in their own section, above SYSTEM
                self.plugin_nav = QWidget()
                self.plugin_nav_layout = QVBoxLayout(self.plugin_nav)
                self.plugin_nav_layout.setContentsMargins(0, 0, 0, 0)
                self.plugin_nav_layout.setSpacing(3)
                self.plugin_nav.hide()
                nav.addWidget(self.plugin_nav)
            if text is None:
                sec = QLabel(key)
                sec.setObjectName("NavSection")
                nav.addWidget(sec)
                continue
            if icon_name == "":
                sb = QPushButton(text)
                sb.setObjectName("NavSubButton")
                sb.setCheckable(True)
                sb.setCursor(Qt.PointingHandCursor)
                sb.clicked.connect(lambda _=False, k=key: self.navigate(k))
                sub_group.addButton(sb)
                self.nav_sub_buttons[key] = sb
                self._device_sub_layout.addWidget(sb)        # inside the collapsible Remote Devices box
                continue
            b = QPushButton(text)
            b.setObjectName("NavButton")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            set_icon(b, icon_name, "muted", 17)
            b.clicked.connect(lambda _=False, k=key: self.navigate(k))
            self.nav_group.addButton(b)
            self.nav_buttons[key] = b
            if key == "devices":
                nav.addWidget(self._device_nav_row(b))
                # The sub-items that follow in NAV go into this box, which folds open / closed.
                self.device_sub_box = QWidget()
                self.device_sub_box.setObjectName("NavSubBox")
                self._device_sub_layout = QVBoxLayout(self.device_sub_box)
                self._device_sub_layout.setContentsMargins(0, 0, 0, 0)
                self._device_sub_layout.setSpacing(3)
                nav.addWidget(self.device_sub_box)
            else:
                nav.addWidget(b)
        nav.addStretch(1)
        foot = QFrame()
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(6, 8, 0, 0)
        self.ssh_dot = StatusDot("unknown", 8)
        self.ssh_label = QLabel("")
        self.ssh_label.setObjectName("SidebarFooter")
        fl.addWidget(self.ssh_dot)
        fl.addWidget(self.ssh_label, 1)
        self.plugin_menu_btn = tool_button("grid", "Plugins", self.show_plugin_menu)
        fl.addWidget(self.plugin_menu_btn)
        self.bell = QPushButton("")
        self.bell.setObjectName("BellButton")
        self.bell.setCursor(Qt.PointingHandCursor)
        self.bell.setToolTip("Notifications")
        set_icon(self.bell, "bell", "muted", 16)
        self.bell.clicked.connect(lambda: self.navigate("notifications"))
        fl.addWidget(self.bell)
        self.theme_btn = tool_button("sun", "Toggle light/dark theme", self.toggle_theme)
        fl.addWidget(self.theme_btn)
        v.addWidget(foot)
        self.set_devices_expanded(self.devices_expanded, animate=False, remember=False)
        return side

    def _build_status_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("StatusBar")
        bar.setFixedHeight(30)
        h = QHBoxLayout(bar)
        h.setContentsMargins(14, 0, 14, 0)
        h.setSpacing(18)
        self.sb_busy = Spinner(12)
        self.sb_busy_text = label("")
        self.sb_ssh = label("")
        self.sb_agent = label("ssh-agent: checking…")
        self.sb_sessions = label("0 sessions")
        self.sb_monitor = label("")
        self.sb_data = label(f"Data: {config.data_dir()}")
        h.addWidget(self.sb_busy)
        h.addWidget(self.sb_busy_text)
        h.addWidget(self.sb_ssh)
        h.addWidget(self.sb_agent)
        h.addWidget(self.sb_sessions)
        h.addWidget(self.sb_monitor)
        h.addStretch(1)
        h.addWidget(self.sb_data)
        return bar

    # ------------------------------------------------------------------ behaviour
    # -- launch requests (Explorer address bar, Win+R, "Open in Termora", second instance) --------
    def open_local_terminal(self, shell: str | None, directory: str) -> None:
        from app.core.launch import SHELLS
        kind = shell if shell in SHELLS else self.ctx.settings.get("launcher_shell")
        if kind not in SHELLS:
            kind = "cmd"
        folder = directory if directory and Path(directory).is_dir() else ""
        self.pages["terminal"].open_local(kind, cwd=folder)
        self.bring_to_front()

    def handle_remote_request(self, payload: dict) -> None:
        """Validated handler for messages from another Termora process of the same user."""
        action = payload.get("action")
        if action == "open_terminal":
            shell = payload.get("shell")
            folder = payload.get("dir")
            if (shell is None or isinstance(shell, str)) and isinstance(folder, str) and len(folder) < 4096:
                self.open_local_terminal(shell, folder)
                return
        self.bring_to_front()

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def start(self) -> None:
        """Start background activity once the window is visible."""
        self.update_status_bar()
        self.status.start()
        self.monitors.restore()
        self._check_agent()
        self._agent_timer.start()
        QTimer.singleShot(2000, self.ctx.apply_retention)
        QTimer.singleShot(800, self.pages["devices"].start)
        QTimer.singleShot(1500, self.plugins.start)
        QTimer.singleShot(12000, self._store_auto_refresh)
        if not self.ctx.openssh.available:
            QTimer.singleShot(600, lambda: self.ctx.bus.toast.emit(
                "OpenSSH Client not found. See Settings for installation guidance.", "error"))

    def navigate(self, key: str) -> None:
        if key.startswith("devices:"):
            self.navigate("devices")
            self.pages["devices"].set_filter(key.split(":", 1)[1])
            return
        page = self.pages.get(key)
        if not page:
            return
        previous = self.stack.currentWidget()
        self.stack.setCurrentWidget(page)
        parent = "devices" if key in DEVICE_SUB_KEYS else key
        btn = self.nav_buttons.get(parent)
        if btn:
            btn.setChecked(True)
        for k, b in self.nav_buttons.items():
            set_icon(b, b.property("osmIconName"), "accent" if k == parent else "muted", 17)
        if previous is not page and previous is not None and key != "terminal":
            self._fade_in(page)
        if key in DEVICE_SUB_KEYS and not self.devices_expanded:
            self.set_devices_expanded(True)        # show the highlighted sub-item
        if key in self.nav_sub_buttons:
            self._set_sub_button_checked(key)
        elif key != "devices":
            self._set_sub_button_checked(None)
        page.on_show()

    def _set_sub_button_checked(self, key: str | None) -> None:
        """Check the one sidebar sub-item ``key`` and uncheck the rest (None = clear)."""
        grp = self._nav_sub_group
        grp.setExclusive(False)
        for k, b in self.nav_sub_buttons.items():
            b.setChecked(k == key)
        grp.setExclusive(True)

    def highlight_device_filter(self, key: str | None) -> None:
        """Check the sidebar sub-item for the Remote Devices filter (None = clear)."""
        self._set_sub_button_checked(f"devices:{key}" if key else None)

    def _device_nav_row(self, nav_button: QPushButton) -> QWidget:
        """Remote Devices nav entry: a "+" menu for adding a device and a chevron that folds the sub-items."""
        row = QWidget()
        row.setObjectName("NavDropRow")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(nav_button, 1)
        add = QToolButton()
        add.setObjectName("NavDrop")
        add.setProperty("variant", "ghost")
        add.setAutoRaise(True)
        add.setCursor(Qt.PointingHandCursor)
        add.setToolTip("Add a remote device")
        add.setPopupMode(QToolButton.InstantPopup)
        add.setMenu(self._device_add_menu(add))
        add.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        add.setFixedWidth(26)
        add.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        set_icon(add, "plus", "muted", 14)
        lay.addWidget(add)
        self.device_toggle = QToolButton()
        self.device_toggle.setObjectName("NavDrop")
        self.device_toggle.setProperty("variant", "ghost")
        self.device_toggle.setAutoRaise(True)
        self.device_toggle.setCursor(Qt.PointingHandCursor)
        self.device_toggle.setFixedWidth(26)
        self.device_toggle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.device_toggle.clicked.connect(lambda: self.set_devices_expanded(not self.devices_expanded))
        lay.addWidget(self.device_toggle)
        self.devices_expanded = bool(self.ctx.settings.get("nav_devices_expanded", True))
        self._update_device_toggle()
        return row

    def _update_device_toggle(self) -> None:
        set_icon(self.device_toggle, "chevron-down" if self.devices_expanded else "chevron-right", "muted", 15)
        self.device_toggle.setToolTip("Hide device pages" if self.devices_expanded else "Show device pages")

    def set_devices_expanded(self, expanded: bool, animate: bool = True, remember: bool = True) -> None:
        """Fold the Remote Devices sub-items open or closed (state remembered between runs)."""
        box = getattr(self, "device_sub_box", None)
        if box is None:
            return
        self.devices_expanded = expanded
        self._update_device_toggle()
        if remember:
            self.ctx.settings.set("nav_devices_expanded", expanded)
        anim = getattr(self, "_device_anim", None)
        if anim is not None:
            anim.stop()
        if not animate or not self.isVisible():
            box.setMaximumHeight(16777215 if expanded else 0)
            box.setVisible(expanded)
            return
        was_visible = box.isVisible()
        start = box.height() if was_visible else 0
        if expanded:
            box.setMaximumHeight(start)
            box.setVisible(True)
        anim = QPropertyAnimation(box, b"maximumHeight", self)
        anim.setDuration(170)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.setStartValue(start)
        anim.setEndValue(box.sizeHint().height() if expanded else 0)

        def finished() -> None:
            if self.devices_expanded:
                box.setMaximumHeight(16777215)        # let the box grow again (e.g. bigger fonts)
            else:
                box.setVisible(False)
        anim.finished.connect(finished)
        self._device_anim = anim
        anim.start()

    def _device_add_menu(self, parent) -> "QMenu":
        from PySide6.QtWidgets import QMenu

        from app.ui.components import icons
        muted = theme.current().muted
        menu = QMenu(parent)

        def wifi(tab: int = 0) -> None:
            page = self.pages.get("devices")
            if page is not None:
                page.open_wifi_dialog(start_tab=tab)

        def setup() -> None:
            page = self.pages.get("devices")
            if page is not None:
                page.open_settings()

        menu.addAction(icons.icon("link", muted, 14), "Pair with pairing code…", lambda: wifi(0))
        menu.addAction(icons.icon("plug", muted, 14), "Connect by IP address & port…", lambda: wifi(1))
        menu.addAction(icons.icon("search", muted, 14), "Find device on network…", lambda: wifi(2))
        menu.addSeparator()
        menu.addAction(icons.icon("settings", muted, 14), "Set up ADB…", setup)
        return menu

    # ------------------------------------------------------------------ plugins
    def _connect_plugins(self) -> None:
        pm = self.plugins
        pm.contributions_changed.connect(self.rebuild_plugin_ui)
        pm.api.panel_render.connect(self._plugin_render)
        pm.api.panel_update.connect(self._plugin_update)

    def rebuild_plugin_ui(self) -> None:
        """Sidebar entries + pages for the sidebar panels of running plugins."""
        wanted = {}
        for pid, panel in self.plugins.active_contributions("sidebar_panels"):
            wanted[f"plugin:{pid}:{panel['id']}"] = (pid, panel)
        current = self.stack.currentWidget()
        for key in [k for k in self.plugin_pages if k not in wanted]:
            page = self.plugin_pages.pop(key)
            self.pages.pop(key, None)
            btn = self.nav_buttons.pop(key, None)
            if btn is not None:
                self.nav_group.removeButton(btn)
                btn.deleteLater()
            self.stack.removeWidget(page)
            page.deleteLater()
            if page is current:
                self.navigate("dashboard")
        from app.ui.pages.plugin_panel_page import PluginPanelPage
        lay = self.plugin_nav_layout
        if wanted and lay.count() == 0:
            sec = QLabel("PLUGINS")
            sec.setObjectName("NavSection")
            lay.addWidget(sec)
        for key, (pid, panel) in wanted.items():
            if key in self.plugin_pages:
                continue
            page = PluginPanelPage(self, pid, panel["id"], panel["title"])
            self.plugin_pages[key] = page
            self.pages[key] = page
            self.stack.addWidget(page)
            b = QPushButton(panel["title"])
            b.setObjectName("NavButton")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            set_icon(b, panel.get("icon") or "grid", "muted", 17)
            b.clicked.connect(lambda _=False, k=key: self.navigate(k))
            self.nav_group.addButton(b)
            self.nav_buttons[key] = b
            lay.addWidget(b)
        if not wanted:
            while lay.count():
                item = lay.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
        self.plugin_nav.setVisible(bool(wanted))

    def _plugin_render(self, plugin_id: str, panel_id: str, spec: dict) -> None:
        page = self.plugin_pages.get(f"plugin:{plugin_id}:{panel_id}")
        if page is not None:
            page.render(spec)

    def _plugin_update(self, plugin_id: str, panel_id: str, element: str, props: dict) -> None:
        page = self.plugin_pages.get(f"plugin:{plugin_id}:{panel_id}")
        if page is not None:
            page.update_element(element, props)

    def _plugin_context(self, plugin_id: str, source: str, info: dict) -> dict:
        """What a command handler receives: the server only when the plugin may read servers."""
        from app.plugins.api import server_view
        ctx_out: dict = {"source": source}
        server = info.get("server")
        if server is not None and "read_servers" in self.plugins.granted(plugin_id):
            ctx_out["server"] = server_view(server)
        return ctx_out

    def plugin_context_actions(self, context: str, info: dict) -> list:
        """Right-click entries contributed by running plugins for ``context`` ("server" / "terminal")."""
        items = [(pid, it) for pid, it in self.plugins.active_contributions("context_menus") if it["context"] == context]
        if not items:
            return []
        out: list = [("-", lambda: None)]
        for pid, it in items:
            out.append((it["title"], lambda p=pid, c=it["command"]: self.plugins.run_command(
                p, c, self._plugin_context(p, context, info))))
        return out

    def show_plugin_menu(self) -> None:
        from PySide6.QtWidgets import QMenu

        from app.ui.components import icons
        from app.ui.themes import theme as _theme
        m = QMenu(self)
        muted = _theme.current().muted
        entries = self.plugins.active_contributions("menu_items")
        for pid, it in entries:
            m.addAction(icons.icon("chevron-right", muted, 14), it["title"],
                        lambda p=pid, c=it["command"]: self.plugins.run_command(p, c, {"source": "menu"}))
        if not entries:
            a = m.addAction("No plugin menu items")
            a.setEnabled(False)
        m.addSeparator()
        m.addAction(icons.icon("package", muted, 14), "Plugin Store…", lambda: self.navigate("store"))
        m.addAction(icons.icon("settings", muted, 14), "Manage plugins…", self._open_plugin_settings)
        m.exec(self.plugin_menu_btn.mapToGlobal(self.plugin_menu_btn.rect().topRight()))

    def _store_auto_refresh(self) -> None:
        """Background catalog refresh (when due): stops plugins the registry blocked, reports updates."""
        store = self.store
        if not store.needs_refresh():
            return

        def done(_result) -> None:
            page = self.pages.get("store")
            if page is not None:
                page._show_result(_result)
            for pid in store.blocked_running():
                if self.plugins.state(pid)[0] in ("running", "starting"):
                    self.plugins.stop_plugin(pid)
                    self.ctx.bus.toast.emit(f"Plugin {pid} was stopped: the registry blocked it.", "error")
            n = len(store.updates())
            if n:
                self.ctx.bus.toast.emit(f"{n} plugin update{'s' if n > 1 else ''} available in the Plugin Store.",
                                        "info")

        def failed(e: BaseException) -> None:
            log.info("Plugin catalog refresh failed: %s", getattr(e, "user_message", e))
        run_task(lambda cancel_event: store.refresh(False, cancel_event), on_done=done, on_error=failed, context=self)

    def _open_plugin_settings(self) -> None:
        self.navigate("settings")
        self.pages["settings"].show_plugins()

    def update_bell(self) -> None:
        n = self.ctx.notifications.unread_count()
        self.bell.setText(f" {n}" if n else "")
        set_icon(self.bell, "bell", "accent" if n else "muted", 16)
        self.bell.setToolTip(f"Notifications ({n} unread)" if n else "Notifications")

    def devices_count_changed(self, n: int) -> None:
        btn = self.nav_buttons.get("devices")
        if btn:
            btn.setText(f"Remote Devices   ({n})" if n else "Remote Devices")

    def device_filter_counts(self, known: int, usb: int, wifi: int) -> None:
        """Counts next to the All / USB / Wi-Fi sidebar shortcuts (connected devices for USB / Wi-Fi)."""
        for key, base, n in (("devices:all", "All Devices", known), ("devices:usb", "USB Devices", usb),
                             ("devices:wifi", "Wi-Fi Devices", wifi)):
            b = self.nav_sub_buttons.get(key)
            if b:
                b.setText(f"{base}   {n}" if n else base)

    def _fade_in(self, page: QWidget) -> None:
        """Short opacity fade when switching pages; the effect is removed afterwards."""
        if getattr(self, "_page_anim", None) is None:
            self._page_anim_target: QWidget | None = None
            a = QPropertyAnimation(self)
            a.setPropertyName(b"opacity")
            a.setDuration(170)
            a.setEasingCurve(QEasingCurve.OutCubic)
            a.finished.connect(self._fade_done)
            self._page_anim = a
        a = self._page_anim
        a.stop()
        if self._page_anim_target is not None:
            self._page_anim_target.setGraphicsEffect(None)
        fx = QGraphicsOpacityEffect(page)
        page.setGraphicsEffect(fx)
        self._page_anim_target = page
        a.setTargetObject(fx)
        a.setStartValue(0.0)
        a.setEndValue(1.0)
        a.start()

    def _fade_done(self) -> None:
        if self._page_anim_target is not None:
            self._page_anim_target.setGraphicsEffect(None)
            self._page_anim_target = None

    def busy(self, on: bool, text: str = "") -> None:
        if on:
            self.sb_busy.start()
            self.sb_busy_text.setText(text)
            QApplication.setOverrideCursor(Qt.BusyCursor)
        else:
            self.sb_busy.stop()
            self.sb_busy_text.setText("")
            QApplication.restoreOverrideCursor()

    def update_status_bar(self) -> None:
        o = self.ctx.openssh
        self.ssh_dot.set_state("online" if o.available else "offline")
        self.ssh_label.setText(o.version.replace("OpenSSH_for_Windows_", "OpenSSH ") if o.available else "OpenSSH missing")
        self.sb_ssh.setText(f"{o.version or 'OpenSSH not found'}")
        n = len(self.monitors.timers)
        self.sb_monitor.setText(f"{n} monitored" if n else "")

    def _sessions_changed(self, n: int) -> None:
        self.sb_sessions.setText(f"{n} active session{'s' if n != 1 else ''}")
        btn = self.nav_buttons["terminal"]
        btn.setText(f"Terminal   ({n})" if n else "Terminal")

    def _check_agent(self) -> None:
        def done(st) -> None:
            self.sb_agent.setText("ssh-agent: " + ("not running" if st.state == AGENT_UNAVAILABLE else
                                                   f"{len(st.fingerprints)} key(s)"))
        run_task(self.ctx.key_service.agent_status, on_done=done, context=self)

    # ------------------------------------------------------------------ theme
    def toggle_theme(self) -> None:
        self.set_theme("light" if self.ctx.settings.get("theme") == "dark" else "dark")

    def set_theme(self, name: str) -> None:
        self.ctx.settings.set("theme", name)
        theme.apply_theme(QApplication.instance(), name)
        retint(self)
        set_icon(self.theme_btn, "sun" if name == "dark" else "moon", "muted")
        for p in self.pages.values():
            p.on_theme_changed()
        settings_page = self.pages.get("settings")
        if settings_page and settings_page.theme.currentData() != name:
            settings_page.theme.blockSignals(True)
            settings_page.theme.setCurrentIndex(settings_page.theme.findData(name))
            settings_page.theme.blockSignals(False)
        self.ctx.bus.theme_changed.emit(name)
        self._apply_titlebar()

    def _apply_titlebar(self) -> None:
        """Ask Windows 10/11 DWM for a dark/light title bar matching the theme."""
        try:
            hwnd = int(self.winId())
            value = ctypes.c_int(1 if theme.current().name == "dark" else 0)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / pre-20H1)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                    break
        except Exception:  # pragma: no cover - non-Windows or old builds
            pass

    # ------------------------------------------------------------------ events
    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if hasattr(self, "toasts"):
            self.toasts.layout()

    def closeEvent(self, e) -> None:
        active = self.pages["terminal"].active_count()
        transfers = sum(1 for j in self.pages["sftp"].jobs if j.status in ("queued", "running"))
        transfers += self.pages["devices"].active_transfers()
        if (active or transfers) and self.ctx.settings.get("confirm_on_close_sessions"):
            parts = []
            if active:
                parts.append(f"{active} running terminal session(s)")
            if transfers:
                parts.append(f"{transfers} running transfer(s)")
            if not confirm(self, "Quit Termora", f"There are {' and '.join(parts)}. Quit anyway?", "Quit",
                           danger=True):
                e.ignore()
                return
        self.shutdown()
        e.accept()

    def shutdown(self) -> None:
        log.info("Shutting down")
        self.status.stop()
        self._agent_timer.stop()
        self.monitors.stop_all()
        for p in self.pages.values():
            try:
                p.shutdown()
            except Exception as ex:  # noqa: BLE001
                log.warning("Page shutdown failed: %s", ex)
        try:
            self.plugins.shutdown()                            # ends every plugin process
        except Exception as ex:  # noqa: BLE001
            log.warning("Plugin shutdown failed: %s", ex)
        from app.workers.tasks import pool
        pool().waitForDone(4000)


def _scaled(px: QPixmap, size: int) -> QPixmap:
    out = px.scaled(QSize(size * 2, size * 2), Qt.KeepAspectRatio, Qt.SmoothTransformation)
    out.setDevicePixelRatio(2)
    return out
