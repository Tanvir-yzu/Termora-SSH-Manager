"""Remote Devices: Android devices over USB and Wireless debugging (ADB), screen control via scrcpy.

Layout: header · stat cards · toolbar (filter, search, sort, grouping, history) · batch bar ·
screen-session strip · content (skeletons → device cards in groups / empty state / error state).
Opening a device switches (with a short fade) to its workspace: Overview, Files (dual pane),
Apps, Logcat. Workspace panels are built on first use to keep start-up fast.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QTimer, QUrl, Qt
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QDialog, QFrame, QGraphicsOpacityEffect,
                               QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QPushButton, QScrollArea,
                               QStackedWidget, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from app.android.models import READY, SAVED, USB, WIFI, AndroidDevice
from app.android.monitor import DeviceMonitor
from app.android.scrcpy import ScrcpyManager, ScrcpyOptions
from app.ui.components.android.device_card import DeviceCard, ago
from app.ui.components.skeleton import SkeletonCard
from app.ui.components.widgets import (EmptyState, IconLabel, PageHeader, SearchEdit, StatCard, StatusDot, button,
                                       confirm, error_text, fmt_duration, label, tool_button)
from app.ui.pages.base import Page
from app.workers.tasks import run_task

FILTERS = (("all", "All devices"), ("connected", "Connected"), ("usb", "USB"), ("wifi", "Wi-Fi"),
           ("favorites", "★ Favorites"))
SORTS = (("status", "Status"), ("name", "Name"), ("recent", "Recently connected"), ("battery", "Battery"))
GROUPS = (("status", "Group by status"), ("connection", "Group by connection"), ("custom", "Group by my groups"),
          ("none", "No grouping"))
TABS = ("info", "screen", "files", "apps", "logcat")


def _status_group(d: AndroidDevice) -> str:
    if d.ready:
        return "Connected"
    if d.state == SAVED:
        return "Recently connected"
    return "Needs attention"


def _connection_group(d: AndroidDevice) -> str:
    if d.state == SAVED:
        return "Recently connected"
    return {USB: "USB", WIFI: "Wi-Fi", "emulator": "Emulators"}.get(d.connection, "Other")


class DevicesPage(Page):
    key = "devices"
    title = "Remote Devices"

    def __init__(self, shell):
        super().__init__(shell)
        s = self.ctx.settings
        self.filter = "all"
        self.query = ""
        self.sort = s.get("adb_dashboard_sort") if s.get("adb_dashboard_sort") in dict(SORTS) else "status"
        grp = s.get("adb_dashboard_group")
        self.group = grp if grp in dict(GROUPS) else ("status" if grp in (True, None) else "none")
        self.devices: list[AndroidDevice] = []
        self.selected: set[str] = set()
        self.current_serial: str | None = None
        self._first_scan_done = False
        self.monitor = DeviceMonitor(self.ctx.android, self.ctx.settings, self)
        self.monitor.devices_changed.connect(self._devices_changed)
        self.monitor.device_added.connect(self._device_added)
        self.monitor.device_removed.connect(self._device_removed)
        self.monitor.error.connect(self._adb_error)
        self.scrcpy = ScrcpyManager(self)
        self.scrcpy.recovery_enabled = bool(s.get("scrcpy_auto_recover"))
        self.scrcpy.started.connect(lambda _s: self._sessions_changed())
        self.scrcpy.started.connect(self._open_toolbar)
        self.toolbars: dict = {}
        self.scrcpy.finished.connect(self._scrcpy_finished)
        self.scrcpy.recovering.connect(lambda _s: self._sessions_changed())
        self.scrcpy.control_blocked.connect(self._control_blocked)
        self.monitor.device_unauthorized.connect(
            lambda d: self.ctx.notifications.notify("usb_authorization", f"{d.serial}: accept “Allow USB debugging?” "
                                                    "on the phone", serial=d.serial))
        # shared by the file manager, the Transfers page and automation
        from app.android.media import ScreenRecorder
        from app.android.transfers import TransferQueue
        self.transfer_queue = TransferQueue(lambda: self.ctx.android.files, self.ctx.android_repo, self.ctx.settings,
                                            self)
        self.transfer_queue.finished.connect(self._transfer_finished)
        self.transfer_queue.drained.connect(self._transfers_drained)
        self._batch_done: list = []
        self.recorder = ScreenRecorder(lambda: self.ctx.android.adb, self)
        from app.android.keep_awake import KeepAwake
        self.keep_awake = KeepAwake(lambda: self.ctx.android.control, self.ctx.settings)
        self.recorder.started.connect(lambda _s: self._recordings_changed())
        self.recorder.finished.connect(self._recording_finished)
        self._last_sig = None
        self._launching = 0
        self._workspace: QWidget | None = None

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_overview())
        self.root.addWidget(self.stack, 1)
        self._uptime_timer = QTimer(self, interval=30000, timeout=self._tick)
        self._fade: QPropertyAnimation | None = None
        self._show_setup(None)
        self._render()

    # ======================================================================================== overview
    def _build_overview(self) -> QWidget:
        w = QWidget()
        w.setObjectName("DeviceOverview")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        self.btn_wifi = button("Connect Wi-Fi", "wifi", "primary", "Pair or connect a device with Wireless debugging",
                               self.open_wifi_dialog)
        self.btn_apk = button("Install APK", "package", None, "Install an APK on one or more devices",
                              self.install_apk)
        self.btn_refresh = button("Refresh", "refresh", None, "Scan for devices now", self.refresh)
        self.header = PageHeader("Remote Devices", actions=[
            button("History", "history", "ghost", "Connection history", self.show_history),
            self.btn_refresh, self.btn_apk, self.btn_wifi])
        self.adb_dot = StatusDot("unknown", 8)
        self.adb_label = label("", "muted")
        status = QHBoxLayout()
        status.setSpacing(6)
        status.addWidget(self.adb_dot)
        status.addWidget(self.adb_label)
        status.addStretch()
        self.header.text_layout.addLayout(status)
        v.addWidget(self.header)

        self.setup = QFrame()
        self.setup.setObjectName("SetupBanner")
        sl = QHBoxLayout(self.setup)
        sl.setContentsMargins(16, 12, 16, 12)
        sl.setSpacing(12)
        sl.addWidget(IconLabel("alert", "warning", 20), 0, Qt.AlignTop)
        self.setup_text = label("", wrap=True)
        sl.addWidget(self.setup_text, 1)
        self.btn_setup = button("Set up ADB", "settings", None, on_click=self.open_settings)
        sl.addWidget(self.btn_setup, 0, Qt.AlignTop)
        v.addWidget(self.setup)

        stats = QHBoxLayout()
        stats.setSpacing(12)

        def counter(icon, title, role, key):
            return StatCard(icon, title, "0", role, lambda: self.set_filter(key), compact=True)

        self.st_total = counter("smartphone", "Known devices", "purple", "all")
        self.st_connected = counter("check", "Connected", "success", "connected")
        self.st_usb = counter("usb", "USB connected", "accent", "usb")
        self.st_wifi = counter("wifi", "Wi-Fi connected", "cyan", "wifi")
        for c in (self.st_total, self.st_connected, self.st_usb, self.st_wifi):
            stats.addWidget(c, 1)
        v.addLayout(stats)

        # -- toolbar ---------------------------------------------------------------------------------------
        self.filters = QGridLayout()
        self.filters.setSpacing(10)
        seg = QFrame()
        seg.setObjectName("Segment")
        sg = QHBoxLayout(seg)
        sg.setContentsMargins(3, 3, 3, 3)
        sg.setSpacing(2)
        self.seg_group = QButtonGroup(self)
        self.seg_buttons: dict[str, QPushButton] = {}
        for key, text in FILTERS:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.set_filter(k))
            self.seg_group.addButton(b)
            self.seg_buttons[key] = b
            sg.addWidget(b)
        self.seg_buttons["all"].setChecked(True)
        self.filters.addWidget(seg, 0, 0)
        self.search = SearchEdit("Search devices…")
        self.search.setToolTip("Search by name, model, serial, IP, Android version or tag")
        self.search.setObjectName("DeviceSearch")
        self.search.textChanged.connect(self._search_changed)
        self.filters.addWidget(self.search, 0, 1)
        self.filters.setColumnStretch(1, 1)
        self.sort_box = QComboBox()
        for key, text in SORTS:
            self.sort_box.addItem(f"Sort: {text}", key)
        self.sort_box.setCurrentIndex(max(0, self.sort_box.findData(self.sort)))
        self.sort_box.currentIndexChanged.connect(self._sort_changed)
        self.group_box = QComboBox()
        for key, text in GROUPS:
            self.group_box.addItem(text, key)
        self.group_box.setCurrentIndex(max(0, self.group_box.findData(self.group)))
        self.group_box.currentIndexChanged.connect(self._group_changed)
        self._narrow = None
        self._layout_filters(True)
        v.addLayout(self.filters)

        # -- batch bar -------------------------------------------------------------------------------------
        self.batch = QFrame()
        self.batch.setObjectName("BatchBar")
        bl = QHBoxLayout(self.batch)
        bl.setContentsMargins(14, 8, 10, 8)
        bl.setSpacing(8)
        self.batch_label = label("", "h2")
        bl.addWidget(self.batch_label)
        bl.addStretch(1)
        bl.addWidget(button("Screen", "cast", "primary", "Open the screens of the selected devices",
                            lambda: self.batch_action("screen")))
        bl.addWidget(button("Screenshot", "camera", None, on_click=lambda: self.batch_action("screenshot")))
        bl.addWidget(button("Install APK", "package", None, on_click=lambda: self.batch_action("apk")))
        bl.addWidget(button("Disconnect Wi-Fi", "power", None, on_click=lambda: self.batch_action("disconnect")))
        bl.addWidget(button("Select all", "check", "ghost", on_click=self.select_all))
        bl.addWidget(tool_button("x", "Clear selection", self.clear_selection))
        v.addWidget(self.batch)
        self.batch.hide()

        # -- screen sessions strip ----------------------------------------------------------------------------
        self.sessions_bar = QFrame()
        self.sessions_bar.setObjectName("SessionsBar")
        self.sessions_layout = QHBoxLayout(self.sessions_bar)
        self.sessions_layout.setContentsMargins(14, 6, 10, 6)
        self.sessions_layout.setSpacing(8)
        v.addWidget(self.sessions_bar)
        self.sessions_bar.hide()

        # -- content ------------------------------------------------------------------------------------------
        self.content = QStackedWidget()
        self.skeletons = QWidget()
        sk = QGridLayout(self.skeletons)
        sk.setContentsMargins(0, 0, 0, 0)
        sk.setSpacing(14)
        skeleton = SkeletonCard()
        skeleton.setFixedHeight(190)
        sk.addWidget(skeleton, 0, 0)
        sk.setRowStretch(1, 1)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.grid_host = QWidget()
        self.grid_host.setObjectName("ScrollContent")
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(0, 0, 4, 0)
        self.grid.setVerticalSpacing(10)
        self.grid.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(self.grid_host)
        self.empty = EmptyState("smartphone", "No Android devices",
                                "Connect a phone with a USB cable and enable USB debugging "
                                "(Settings → About phone → tap Build number 7 times → Developer options → "
                                "USB debugging), or connect over Wi-Fi.",
                                button("Connect over Wi-Fi", "wifi", None, on_click=self.open_wifi_dialog))
        self.no_match = EmptyState("search", "No matching devices", "Change the search text or the filter.",
                                   button("Clear search", "x", None, on_click=lambda: self.search.clear()))
        self.error_state = EmptyState("alert", "ADB is not responding",
                                      "Termora could not get the device list from ADB. Devices are not shown as "
                                      "connected until ADB answers again.",
                                      button("Retry", "refresh", "primary", on_click=self.refresh))
        for wdg in (self.skeletons, self.scroll, self.empty, self.no_match, self.error_state):
            self.content.addWidget(wdg)
        v.addWidget(self.content, 1)
        self.cards: list[DeviceCard] = []
        return w

    # ======================================================================================== workspace (lazy)
    def _ensure_workspace(self) -> QWidget:
        if self._workspace is not None:
            return self._workspace
        from app.ui.components.android.apps_panel import AppsPanel
        from app.ui.components.android.file_manager import FileManager
        from app.ui.components.android.info_panel import InfoPanel
        from app.ui.components.android.logcat_panel import LogcatPanel
        from app.ui.components.android.screen_control import ScreenControlPanel
        w = QWidget()
        w.setObjectName("DeviceWorkspace")
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(button("Devices", "arrow-left", "ghost", "Back to all devices", self.show_overview))
        self.ws_icon = IconLabel("smartphone", "cyan", 22)
        top.addWidget(self.ws_icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.ws_name = label("", "h2")
        self.ws_meta = label("", "muted")
        col.addWidget(self.ws_name)
        col.addWidget(self.ws_meta)
        top.addLayout(col, 1)
        self.ws_state = label("", "badge")
        top.addWidget(self.ws_state, 0, Qt.AlignVCenter)
        self.ws_screen = button("Screen", "cast", "primary", "Live screen with mouse and keyboard (scrcpy)",
                                lambda: self.do_action("screen", self.current_serial or ""))
        self.ws_shell = button("ADB Shell", "terminal", None, "Open an Android shell in the Terminal",
                               lambda: self.do_action("shell", self.current_serial or ""))
        self.ws_shot = button("Screenshot", "camera", None, "Save a screenshot to this PC",
                              lambda: self.do_action("screenshot", self.current_serial or ""))
        self.ws_private = button("Phone display off", "moon", None,
                                 "Mirror with the phone's own display turned off (it comes back on when you close "
                                 "the window)", lambda: self.do_action("screen_private", self.current_serial or ""))
        for b in (self.ws_shot, self.ws_shell, self.ws_private, self.ws_screen):
            b.setAccessibleName(b.text())
            top.addWidget(b)
        self._layout_workspace_actions()
        v.addLayout(top)
        self.ws_tabs = QTabWidget()
        self.ws_tabs.setDocumentMode(True)
        self.ws_tabs.tabBar().setObjectName("DeviceTabs")
        self.ws_tabs.tabBar().setDrawBase(False)
        self.ws_tabs.tabBar().setExpanding(False)
        self._info_panel = InfoPanel(self)
        self._screen_panel = ScreenControlPanel(self)
        self._files_panel = FileManager(self)
        self._apps_panel = AppsPanel(self)
        self._logcat_panel = LogcatPanel(self)
        self.ws_tabs.addTab(self._info_panel, "Overview")
        self.ws_tabs.addTab(self._screen_panel, "Screen")
        self.ws_tabs.addTab(self._files_panel, "Files")
        self.ws_tabs.addTab(self._apps_panel, "Apps")
        self.ws_tabs.addTab(self._logcat_panel, "Logcat")
        self._refresh_tab_icons()
        v.addWidget(self.ws_tabs, 1)
        self._workspace = w
        self.stack.addWidget(w)
        return w

    def _refresh_tab_icons(self) -> None:
        from app.ui.components import icons
        from app.ui.themes import theme
        for index, icon in enumerate(("dashboard", "cast", "folder", "grid", "logs")):
            self.ws_tabs.setTabIcon(index, icons.icon(icon, theme.current().muted, 16))

    def _layout_workspace_actions(self) -> None:
        for action in (self.ws_shot, self.ws_shell, self.ws_private):
            action.setText("" if self.width() < 970 else action.accessibleName())

    @property
    def info_panel(self):
        self._ensure_workspace()
        return self._info_panel

    @property
    def screen_panel(self):
        self._ensure_workspace()
        return self._screen_panel

    @property
    def files_panel(self):
        self._ensure_workspace()
        return self._files_panel

    @property
    def apps_panel(self):
        self._ensure_workspace()
        return self._apps_panel

    @property
    def logcat_panel(self):
        self._ensure_workspace()
        return self._logcat_panel

    def active_transfers(self) -> int:
        return self.transfer_queue.active_count()

    # -- transfer / recording notifications --------------------------------------------------------------
    def _transfer_finished(self, job) -> None:
        self._batch_done.append(job)

    def _transfers_drained(self) -> None:
        jobs, self._batch_done = self._batch_done, []
        done = [j for j in jobs if j.status == "done"]
        failed = [j for j in jobs if j.status == "failed"]
        if failed:
            first = failed[0]
            self.ctx.notifications.notify("transfer_failed", f"{len(failed)} transfer(s) failed — {first.name}: "
                                          f"{first.message}", serial=first.serial)
        if done:
            what = done[0].name if len(done) == 1 else f"{len(done)} items"
            self.ctx.notifications.notify("transfer_done", f"{what} ({done[0].device_name})", serial=done[0].serial)

    def _recordings_changed(self) -> None:
        for toolbar in self.toolbars.values():
            toolbar.refresh_icons()
        self._last_sig = None
        self._render()
        media = self.shell.pages.get("media")
        if media is not None:
            media.recordings_changed()

    def _recording_finished(self, serial: str, path: str, error: str) -> None:
        dev = self.device(serial)
        name = dev.name if dev else serial
        if path:
            try:
                size = Path(path).stat().st_size
                self.ctx.android_repo.log_media(serial, name, "recording", path, size)
            except OSError:
                pass
            self.ctx.notifications.notify("recording", f"{name}: saved {Path(path).name}", "success", serial=serial)
        else:
            self.ctx.notifications.notify("recording", f"{name}: {error}", "error", serial=serial)
        self._recordings_changed()

    # ======================================================================================== lifecycle
    def start(self) -> None:
        """Called once the main window is up: start watching for devices if enabled."""
        if self.ctx.settings.get("adb_auto_detect"):
            self.monitor.start()
        self._uptime_timer.start()

    def on_show(self) -> None:
        self.shell.highlight_device_filter(self.filter)
        self.monitor.active = True
        if not self.monitor.running:
            self.monitor.start()
        else:
            self.monitor.poll()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.monitor.active = False        # no periodic battery/storage refresh while hidden

    def shutdown(self) -> None:
        self.monitor.stop()
        self._uptime_timer.stop()
        self.transfer_queue.shutdown()
        for s in list(self.toolbars):
            self._close_toolbar(s)
        self.recorder.stop_all()
        if self._workspace is not None:
            self._screen_panel.live.stop()
        self.keep_awake.release_all()        # put the phone's own screen timeout back
        self.scrcpy.stop_all()
        if self._workspace is not None:
            self._logcat_panel.shutdown()
            self._files_panel.shutdown()
            self._screen_panel.shutdown()

    def on_theme_changed(self) -> None:
        for toolbar in self.toolbars.values():
            toolbar.refresh_theme()
        if self._workspace is not None:
            self._refresh_tab_icons()
            self._info_panel.refresh_theme()
            self._files_panel.refresh_theme()
        self._last_sig = None
        self._render()
        for c in (self.st_total, self.st_connected, self.st_usb, self.st_wifi):
            c.refresh_theme()

    def reload_tools(self) -> None:
        """ADB path setting changed: rebuild services and rescan."""
        self.ctx.android.reload()
        if self._workspace is not None:
            self._logcat_panel.stream.adb = self.ctx.android.adb
        self.monitor.poll()

    def _tick(self) -> None:
        self._render()
        self._sessions_changed()

    # ======================================================================================== state
    def set_filter(self, key: str) -> None:
        if key not in dict(FILTERS):
            key = "all"
        self.filter = key
        self.seg_buttons[key].setChecked(True)
        self.shell.highlight_device_filter(key)
        if self.stack.currentIndex() != 0:
            self.show_overview()
        self._last_sig = None
        self._render()

    def _search_changed(self, text: str) -> None:
        self.query = text.strip().lower()
        self._last_sig = None
        self._render()

    def _sort_changed(self, _i: int) -> None:
        self.sort = self.sort_box.currentData()
        self.ctx.settings.set("adb_dashboard_sort", self.sort)
        self._devices_changed(self.monitor.all_devices() if self._first_scan_done else self.devices)

    def _group_changed(self, _i: int) -> None:
        self.group = self.group_box.currentData()
        self.ctx.settings.set("adb_dashboard_group", self.group)
        self._last_sig = None
        self._render()

    def refresh(self) -> None:
        self.monitor.reset_backoff()
        self.monitor.poll()
        self.toast("Scanning for devices…")

    def device(self, serial: str | None) -> AndroidDevice | None:
        return next((d for d in self.devices if d.serial == serial), None)

    def _sorted(self, devices: list[AndroidDevice]) -> list[AndroidDevice]:
        pref = self.ctx.settings.get("adb_default_connection") or USB
        order = {READY: 0, "unauthorized": 1, "authorizing": 1, "offline": 2, SAVED: 3}
        if self.sort == "name":
            return sorted(devices, key=lambda d: (order.get(d.state, 2) == 3, d.name.lower()))
        if self.sort == "recent":
            # connected devices, most recently connected first; then remembered ones by last seen
            return sorted(devices, key=lambda d: (not d.ready, -(d.connected_since or 0), _neg_iso(d.last_seen)))
        if self.sort == "battery":
            return sorted(devices, key=lambda d: (not d.ready, d.info.battery_level if d.info and
                                                  d.info.battery_level is not None else 999, d.name.lower()))
        return sorted(devices, key=lambda d: (order.get(d.state, 2), not d.favorite, d.connection != pref,
                                              d.name.lower()))

    def _devices_changed(self, devices: list[AndroidDevice]) -> None:
        self._first_scan_done = True
        self.devices = self._sorted(devices)
        self.selected &= {d.serial for d in self.devices if d.ready}
        self._render()
        if self.current_serial and self._workspace is not None:
            self._update_workspace(self.device(self.current_serial))
        ready = [d for d in self.devices if d.ready]
        self.shell.devices_count_changed(len(ready))
        if hasattr(self.shell, "device_filter_counts"):
            self.shell.device_filter_counts(len(self.devices), sum(1 for d in ready if d.connection != WIFI),
                                            sum(1 for d in ready if d.connection == WIFI))

    def _device_added(self, dev: AndroidDevice) -> None:
        self.ctx.log_activity("android", f"Android device connected: {dev.model or dev.serial} ({dev.connection_text})")
        self.ctx.notifications.notify("device_connected", f"{dev.name} via {dev.connection_text}", serial=dev.serial)
        run_task(self.keep_awake.restore_leftover, dev.serial, context=self)   # timeout left raised by a crash
        if self.scrcpy.device_back(dev.serial):
            self.toast(f"Reopening the screen of {dev.model or dev.serial}…", "info")

    def _device_removed(self, serial: str) -> None:
        self.ctx.log_activity("android", f"Android device disconnected: {serial}")
        old = self.device(serial)
        self.ctx.notifications.notify("device_disconnected", old.name if old else serial, serial=serial)
        self.transfer_queue.device_gone(serial)
        if self.recorder.is_recording(serial):
            self.recorder.stop(serial)

    def _adb_error(self, msg: str) -> None:
        self._show_setup(msg or None)
        self._last_sig = None
        self._render()

    def _show_setup(self, error: str | None) -> None:
        adb = self.ctx.android.adb
        if not adb.available:
            self.setup_text.setText("<b>ADB (Android Platform Tools) is not installed.</b> Install it from "
                                    "Settings → Remote Devices (one click, using winget), or choose adb.exe there.")
            self.setup.show()
            self.adb_dot.set_state("offline")
            self.adb_label.setText("ADB not found")
        elif error:
            self.setup_text.setText(f"<b>ADB problem:</b> {error}")
            self.setup.show()
            self.adb_dot.set_state("offline")
            self.adb_label.setText("ADB error")
        else:
            self.setup.hide()
            self.adb_dot.set_state("online")
            mode = "server socket" if self.ctx.android.devices.server is not None else "adb.exe"
            self.adb_label.setText(f"ADB ready · {mode}")
            self.adb_label.setToolTip(adb.path)
        for b in (self.btn_wifi, self.btn_apk, self.btn_refresh):
            b.setEnabled(adb.available)

    def _filtered(self) -> list[AndroidDevice]:
        if self.filter == "connected":
            out = [d for d in self.devices if d.ready]
        elif self.filter == "usb":
            out = [d for d in self.devices if d.connection in (USB, "emulator")]
        elif self.filter == "wifi":
            out = [d for d in self.devices if d.connection == WIFI]
        elif self.filter == "favorites":
            out = [d for d in self.devices if d.favorite]
        else:
            out = list(self.devices)
        if self.query:
            q = self.query

            def hay(d: AndroidDevice) -> str:
                i = d.info
                return " ".join(x for x in (d.name, d.serial, d.model, d.address, d.nickname, d.group_name,
                                            " ".join(d.tags),
                                            i.manufacturer if i else "", i.model if i else "",
                                            i.android_version and f"android {i.android_version}" if i else "",
                                            i.wifi_ip if i else "") if x).lower()
            out = [d for d in out if q in hay(d)]
        return out

    def _render(self) -> None:
        ready = [d for d in self.devices if d.ready]
        self.st_total.set_value(str(len(self.devices)))
        self.st_connected.set_value(str(len(ready)))
        self.st_usb.set_value(str(sum(1 for d in ready if d.connection in (USB, "emulator"))))
        self.st_wifi.set_value(str(sum(1 for d in ready if d.connection == WIFI)))
        self._update_batch()
        if not self._first_scan_done and self.ctx.android.adb.available and not self.monitor.last_error:
            self.content.setCurrentWidget(self.skeletons)
            return
        shown = self._filtered()
        if self.monitor.last_error and not ready:
            self.content.setCurrentWidget(self.error_state if self.ctx.android.adb.available else self.empty)
            self._clear_cards()
            self._last_sig = None
            return
        mirroring = set(self.scrcpy.running_serials())
        waiting = set(self.scrcpy.waiting())
        recording = {r.serial for r in self.recorder.active()}
        sig = (tuple((d.serial, d.state, d.name, d.last_seen, d.info and (d.info.battery_level, d.info.battery_status,
                                                                       d.info.storage_free_kb,
                                                                       d.info.resolution),
                      d.serial in mirroring, d.serial in waiting, d.serial in self.selected, d.favorite,
                      tuple(d.tags), d.group_name, d.serial in recording) for d in shown),
               self.filter, self.group, self.sort, int(time.monotonic() // 30))
        if sig == self._last_sig:
            return
        self._last_sig = sig
        self._clear_cards()
        if not shown:
            self.content.setCurrentWidget(self.no_match if (self.query or self.filter != "all") and self.devices
                                          else self.empty)
            return
        self.content.setCurrentWidget(self.scroll)
        groups: list[tuple[str, list[AndroidDevice]]] = []
        if self.group == "none":
            groups = [("", shown)]
        elif self.group == "custom":
            buckets_c: dict[str, list[AndroidDevice]] = {}
            for d in shown:
                buckets_c.setdefault(d.group_name or "Ungrouped", []).append(d)
            groups = sorted(buckets_c.items(), key=lambda kv: (kv[0] == "Ungrouped", kv[0].lower()))
        else:
            key = _status_group if self.group == "status" else _connection_group
            order = ["Connected", "Needs attention", "USB", "Wi-Fi", "Emulators", "Other", "Recently connected"]
            buckets: dict[str, list[AndroidDevice]] = {}
            for d in shown:
                buckets.setdefault(key(d), []).append(d)
            groups = [(g, buckets[g]) for g in order if g in buckets]
        row = 0
        for title, devs in groups:
            if title:
                head = label(f"{title}  ·  {len(devs)}", "section")
                head.setObjectName("GroupHeader")
                self.grid.addWidget(head, row, 0)
                self.cards.append(head)  # type: ignore[arg-type]
                row += 1
            for d in devs:
                card = DeviceCard(d, d.serial in mirroring, selected=d.serial in self.selected,
                                  recovering=d.serial in waiting, recording=d.serial in recording)
                card.action.connect(self.do_action)
                card.selection_changed.connect(self._selection_changed)
                self.grid.addWidget(card, row, 0)
                self.cards.append(card)
                row += 1

    def _clear_cards(self) -> None:
        for c in self.cards:
            c.setParent(None)
            c.deleteLater()
        self.cards = []

    def device_cards(self) -> list[DeviceCard]:
        return [c for c in self.cards if isinstance(c, DeviceCard)]

    def _layout_filters(self, narrow: bool) -> None:
        if self._narrow == narrow:
            return
        self._narrow = narrow
        for index, widget in enumerate((self.sort_box, self.group_box)):
            self.filters.removeWidget(widget)
            self.filters.addWidget(widget, 1 if narrow else 0, index if narrow else index + 2)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._layout_filters(self.width() < 960)
        if self._workspace is not None:
            self._layout_workspace_actions()

    # ======================================================================================== selection
    def _selection_changed(self, serial: str, on: bool) -> None:
        (self.selected.add if on else self.selected.discard)(serial)
        self._update_batch()

    def _update_batch(self) -> None:
        n = len(self.selected)
        self.batch.setVisible(n > 0)
        self.batch_label.setText(f"{n} device{'s' if n != 1 else ''} selected")

    def select_all(self) -> None:
        self.selected = {d.serial for d in self._filtered() if d.ready}
        self._last_sig = None
        self._render()

    def clear_selection(self) -> None:
        self.selected.clear()
        self._last_sig = None
        self._render()

    def batch_action(self, action: str) -> None:
        devs = [d for d in self.devices if d.serial in self.selected and d.ready]
        if not devs:
            return
        if action == "screen":
            for d in devs:
                self.open_screen(d)
        elif action == "screenshot":
            for d in devs:
                self.screenshot(d, open_after=False)
        elif action == "apk":
            from app.ui.components.android.apps_panel import InstallDialog
            dlg = InstallDialog(self, [d for d in self.devices if d.ready], None, parent=self)
            for i in range(dlg.targets.count()):
                it = dlg.targets.item(i)
                it.setCheckState(Qt.Checked if it.data(Qt.UserRole) in self.selected else Qt.Unchecked)
            dlg.exec()
        elif action == "disconnect":
            wifi = [d for d in devs if d.connection == WIFI]
            if not wifi:
                self.toast("None of the selected devices is connected over Wi-Fi.", "info")
                return
            if confirm(self, "Disconnect", f"Disconnect {len(wifi)} Wi-Fi device(s)?", "Disconnect"):
                for d in wifi:
                    self.disconnect(d)

    # ======================================================================================== screen sessions
    def _sessions_changed(self) -> None:
        lay = self.sessions_layout
        while lay.count():
            it = lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        sessions = self.scrcpy.sessions()
        waiting = self.scrcpy.waiting()
        if not sessions and not waiting:
            self.sessions_bar.hide()
            self._last_sig = None
            self._render()
            return
        lay.addWidget(IconLabel("cast", "cyan", 16))
        lay.addWidget(label("Screen sessions", "muted"))
        for s in sessions:
            dev = self.device(s.serial)
            chip = QFrame()
            chip.setObjectName("SessionChip")
            cl = QHBoxLayout(chip)
            cl.setContentsMargins(10, 2, 2, 2)
            cl.setSpacing(4)
            cl.addWidget(label(f"{dev.name if dev else s.serial} · {fmt_duration(s.uptime)}"
                               + (f" · restarted {s.restarts}×" if s.restarts else "")))
            cl.addWidget(tool_button("x", "Close this screen", lambda sr=s.serial: self.scrcpy.stop(sr)))
            lay.addWidget(chip)
        for serial in waiting:
            dev = self.device(serial)
            lay.addWidget(label(f"{dev.name if dev else serial}: waiting for the device…", "badge-warning"))
        lay.addStretch(1)
        if sessions:
            hint = IconLabel("info", "muted", 16)
            hint.setToolTip("Alt+O turns the phone display off. Alt+Shift+O turns it on. Alt+F toggles fullscreen.")
            lay.addWidget(hint)
        if len(sessions) > 1:
            lay.addWidget(button("Close all", "x", "ghost", on_click=self._stop_all_screens))
        self.sessions_bar.show()
        self._last_sig = None
        self._render()

    def _stop_all_screens(self) -> None:
        for s in self.scrcpy.running_serials():
            self.scrcpy.stop(s)

    # ======================================================================================== workspace
    def open_device(self, serial: str, tab: str = "info") -> None:
        dev = self.device(serial)
        if dev is None:
            return
        ws = self._ensure_workspace()
        self.current_serial = serial
        self._update_workspace(dev)
        self.ws_tabs.setCurrentIndex(TABS.index(tab) if tab in TABS else 0)
        self._switch(ws)

    def show_overview(self) -> None:
        self._switch(self.stack.widget(0))

    def _switch(self, target: QWidget) -> None:
        if self.stack.currentWidget() is target:
            return
        self.stack.setCurrentWidget(target)
        fx = QGraphicsOpacityEffect(target)
        target.setGraphicsEffect(fx)
        anim = QPropertyAnimation(fx, b"opacity", self)
        anim.setDuration(160)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.finished.connect(lambda: target.setGraphicsEffect(None))
        anim.start(QPropertyAnimation.DeleteWhenStopped)

    def _update_workspace(self, dev: AndroidDevice | None) -> None:
        panels = (self._info_panel, self._screen_panel, self._files_panel, self._apps_panel, self._logcat_panel)
        if dev is None or dev.state == SAVED:
            self.ws_state.setText("Disconnected")
            self.ws_state.setProperty("role", "badge-danger")
            from app.android.models import OFFLINE
            gone = AndroidDevice(self.current_serial or "", OFFLINE, USB)
            for p in panels:
                p.set_device(gone)
        else:
            self.ws_name.setText(dev.name)
            meta = [x for x in (dev.connection_text, dev.serial,
                                dev.info and dev.info.android_version and f"Android {dev.info.android_version}") if x]
            self.ws_meta.setText(" · ".join(meta))
            self.ws_state.setText(dev.state_text)
            self.ws_state.setProperty("role", "badge-success" if dev.ready else "badge-warning")
            for p in panels:
                p.set_device(dev)
        ready = bool(dev and dev.ready)
        for b in (self.ws_screen, self.ws_shell, self.ws_shot, self.ws_private):
            b.setEnabled(ready)
        self.ws_state.style().unpolish(self.ws_state)
        self.ws_state.style().polish(self.ws_state)

    def apps_changed(self) -> None:
        if self._workspace is not None and self.stack.currentWidget() is self._workspace \
                and self.ws_tabs.currentWidget() is self._apps_panel:
            self._apps_panel.load()

    # ======================================================================================== history
    def show_history(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("Device connection history")
        dlg.resize(860, 500)
        v = QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 14)
        v.addWidget(label("Connection history", "h2"))
        v.addWidget(label("When devices connected, disconnected or waited for authorization (kept for the "
                          "transfer-history retention period).", "subtle", wrap=True))
        t = QTreeWidget()
        t.setHeaderLabels(["When", "Device", "Serial", "Connection", "Event"])
        t.setRootIsDecorated(False)
        events = self.ctx.android_repo.events()
        names = {"connected": "Connected", "disconnected": "Disconnected", "unauthorized": "Waiting for authorization"}
        for e in events:
            it = QTreeWidgetItem([f"{e.created_at.replace('T', ' ')}  ({ago(e.created_at)})", e.device_name or e.serial,
                                  e.serial, {"usb": "USB", "wifi": "Wi-Fi"}.get(e.connection, e.connection),
                                  names.get(e.event, e.event) + (f" — {e.detail}" if e.detail else "")])
            t.addTopLevelItem(it)
        t.header().setSectionResizeMode(1, QHeaderView.Stretch)
        v.addWidget(t, 1)
        if not events:
            v.addWidget(label("No connection events yet.", "subtle"))
        row = QHBoxLayout()

        def clear() -> None:
            if confirm(dlg, "Clear history", "Remove all connection history entries?", "Clear", danger=True):
                self.ctx.android_repo.clear_events()
                t.clear()

        row.addWidget(button("Clear history", "trash", "ghost", on_click=clear))
        row.addStretch(1)
        row.addWidget(button("Close", on_click=dlg.accept))
        v.addLayout(row)
        dlg.exec()

    # ======================================================================================== actions
    def do_action(self, key: str, serial: str) -> None:
        dev = self.device(serial)
        if dev is None and key not in ("copy_serial",):
            self.toast("That device is no longer available.", "warning")
            return
        handler = {
            "screen": lambda: self.open_screen(dev), "screen_full": lambda: self.open_screen(dev, fullscreen=True),
            "screen_private": lambda: self.open_screen(dev, phone_off=True),
            "screen_private_full": lambda: self.open_screen(dev, fullscreen=True, phone_off=True),
            "files": lambda: self.open_device(serial, "files"), "info": lambda: self.open_device(serial, "info"),
            "apps": lambda: self.open_device(serial, "apps"), "control": lambda: self.open_device(serial, "screen"), "logcat": lambda: self.open_device(serial, "logcat"),
            "shell": lambda: self.open_shell(dev), "screenshot": lambda: self.screenshot(dev),
            "disconnect": lambda: self.disconnect(dev), "connect": lambda: self.connect_saved(dev),
            "forget": lambda: self.forget(dev), "reconnect": lambda: self.reconnect(dev),
            "tcpip": lambda: self.switch_to_wifi(dev), "usb_mode": lambda: self.close_network_port(dev),
            "rename": lambda: self.rename(dev), "reboot": lambda: self.reboot(dev),
            "favorite": lambda: self.toggle_favorite(dev), "profile": lambda: self.edit_profile(dev),
            "rotate_0": lambda: self.rotate(dev, 0), "rotate_1": lambda: self.rotate(dev, 1),
            "rotate_2": lambda: self.rotate(dev, 2), "rotate_3": lambda: self.rotate(dev, 3),
            "rotate_auto": lambda: self.rotate(dev, None), "record": lambda: self.toggle_recording(dev),
            "copy_serial": lambda: (QApplication.clipboard().setText(serial), self.toast("Serial copied")),
        }.get(key)
        if handler:
            handler()

    def _options(self, fullscreen: bool = False, dev: AndroidDevice | None = None) -> ScrcpyOptions:
        """Global screen settings, overridden by the device's own settings (Device settings…)."""
        prof = dev.profile if dev else {}

        def get(key):
            return prof[key] if key in prof else self.ctx.settings.get(key)
        return ScrcpyOptions(fullscreen=fullscreen, audio=bool(get("scrcpy_audio")),
                             stay_awake=bool(get("scrcpy_stay_awake")),
                             turn_screen_off=bool(get("scrcpy_turn_screen_off")),
                             show_touches=bool(get("scrcpy_show_touches")),
                             always_on_top=bool(get("scrcpy_always_on_top")),
                             max_size=int(get("scrcpy_max_size") or 0),
                             bitrate_mbps=int(get("scrcpy_bitrate_mbps") or 8),
                             max_fps=int(get("scrcpy_max_fps") or 0))

    # -- profile / rotation / recording -----------------------------------------------------------------
    def toggle_favorite(self, dev: AndroidDevice) -> None:
        self.ctx.android_repo.ensure(dev)
        self.ctx.android_repo.set_favorite(dev.serial, not dev.favorite)
        self.monitor.reload_profiles()

    def edit_profile(self, dev: AndroidDevice) -> None:
        from app.ui.components.android.profile_dialog import DeviceProfileDialog
        self.ctx.android_repo.ensure(dev)
        if DeviceProfileDialog(self.ctx, dev, self).exec():
            self.ctx.log_activity("android", f"Updated device settings for {dev.serial}")
            self.monitor.reload_profiles()

    def rotate(self, dev: AndroidDevice, rotation: int | None) -> None:
        text = "auto-rotate" if rotation is None else f"{rotation * 90}°"
        run_task(self.ctx.android.devices.rotate, dev.serial, rotation,
                 on_done=lambda _r: self.toast(f"{dev.name}: screen set to {text}", "success"),
                 on_error=lambda e: self.toast(error_text(e), "error"), context=self)

    def toggle_recording(self, dev: AndroidDevice) -> None:
        if self.recorder.is_recording(dev.serial):
            self.recorder.stop(dev.serial)
            self.toast(f"Stopping the recording of {dev.name}…")
            return
        from app.android.media import default_media_dir
        try:
            self.recorder.start(dev.serial, dev.name, default_media_dir(self.ctx.settings),
                                int(self.ctx.settings.get("adb_record_bitrate_mbps") or 8),
                                int(self.ctx.settings.get("adb_record_seconds") or 180))
        except Exception as e:  # noqa: BLE001
            self.toast(error_text(e), "error")
            return
        self.ctx.log_activity("android", f"Started screen recording on {dev.name}")
        self.toast(f"Recording {dev.name} (max. 3 minutes). Stop it from the card or Media Studio.", "info")

    def _tile_position(self, index: int) -> tuple[int, int, int] | None:
        """Side-by-side window slot ``index`` on the screen showing Termora (physical pixels)."""
        if not self.ctx.settings.get("scrcpy_tile_windows"):
            return None
        screen = (self.window().windowHandle().screen() if self.window().windowHandle() else None) \
            or QGuiApplication.primaryScreen()
        if screen is None:
            return None
        g = screen.availableGeometry()
        ratio = screen.devicePixelRatio()
        height = int((g.height() - 90) * ratio)
        width = int(height * 9 / 19.5)
        per_row = max(1, int(g.width() * ratio) // (width + 24))
        col = index % per_row
        x = int(g.x() * ratio) + 24 + col * (width + 24)
        y = int(g.y() * ratio) + 40
        return x, y, height

    def open_screen(self, dev: AndroidDevice, fullscreen: bool = False, phone_off: bool = False) -> None:
        """``phone_off``: the phone's own display goes dark while the mirror keeps showing it (and the
        phone is kept awake); the display comes back on when the window closes."""
        if self.scrcpy.is_running(dev.serial):
            if fullscreen or not confirm(self, "Screen already open", f"The screen of {dev.name} is already open. "
                                         "Close it?", "Close screen"):
                self.toast(f"{dev.name}: screen window is already open", "info")
                return
            self.scrcpy.stop(dev.serial)
            return
        # Xiaomi / Redmi / POCO refuse clicks from the PC unless "USB debugging (Security settings)" is on:
        # check first, so the user is told instead of getting a mirror that silently ignores the mouse.
        def checked(result) -> None:
            allowed, maker = result
            if allowed:
                self._launch_screen(dev, fullscreen, phone_off=phone_off)
            else:
                self._input_blocked_dialog(dev, maker, fullscreen, phone_off=phone_off)

        run_task(self.ctx.android.devices.input_control_status, dev.serial, on_done=checked,
                 on_error=lambda _e: self._launch_screen(dev, fullscreen, phone_off=phone_off), context=self)

    def _input_blocked_dialog(self, dev: AndroidDevice, maker: str, fullscreen: bool = False,
                              already_open: bool = False, phone_off: bool = False) -> None:
        from PySide6.QtWidgets import QMessageBox
        box = QMessageBox(self)
        box.setWindowTitle("Clicks are blocked on this phone")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"<b>{dev.name}</b> ({maker}) does not accept mouse clicks or key presses from the PC yet.")
        box.setInformativeText(
            "On the phone: Settings → Additional settings → <b>Developer options</b> → turn on "
            "<b>USB debugging (Security settings)</b>. Xiaomi may ask you to sign in to your Mi account and to "
            "have a SIM card inserted.<br><br>Then close and reopen the screen in Termora.")
        btn_open = box.addButton("Open Developer options on the phone", QMessageBox.ActionRole)
        # "phone display off" is a scrcpy control request (not a tap), so it still works when taps are blocked
        view_text = "Mirror with phone display off (no clicks)" if phone_off else "Mirror without control"
        btn_view = None if already_open else box.addButton(view_text, QMessageBox.AcceptRole)
        box.addButton("Close" if already_open else "Cancel", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_open:
            run_task(self.ctx.android.devices.open_developer_options, dev.serial,
                     on_done=lambda _r: self.toast(f"Developer options opened on {dev.name}. Turn on “USB debugging "
                                                   "(Security settings)”, then open the screen again.", "info"),
                     on_error=lambda e: self.toast(error_text(e), "error"), context=self)
        elif btn_view is not None and clicked is btn_view:
            if phone_off:
                self._launch_screen(dev, fullscreen, phone_off=True)
            else:
                self._launch_screen(dev, fullscreen, read_only=True)

    def _control_blocked(self, serial: str) -> None:
        dev = self.device(serial)
        if dev is None:
            return
        self.ctx.notifications.notify("usb_authorization", f"{dev.name}: the phone blocks clicks from the PC — "
                                      "turn on “USB debugging (Security settings)”", "warning", serial=serial)
        maker = dev.info.manufacturer if dev.info else ""
        self._input_blocked_dialog(dev, maker or "Android", already_open=True)

    def _launch_screen(self, dev: AndroidDevice, fullscreen: bool = False, read_only: bool = False,
                       phone_off: bool = False) -> None:
        opts = self._options(fullscreen, dev)
        opts.read_only = read_only
        if phone_off and not read_only:
            opts.turn_screen_off = True
        if opts.stay_awake and not read_only:
            # --stay-awake only works while charging and some phones (Xiaomi) ignore it; a long screen
            # timeout (restored by scrcpy on exit) keeps the phone from locking during mirroring.
            opts.screen_off_timeout = 4 * 3600
        if opts.turn_screen_off and not read_only:
            # scrcpy powers the phone's display off but keeps mirroring; --stay-awake (USB) and a long
            # screen-off timeout (also Wi-Fi) stop the phone from sleeping, which would blank the mirror.
            opts.stay_awake = True
            opts.screen_off_timeout = 4 * 3600
        if not fullscreen:
            # launches still starting (version probe pending) count too, or two windows get one slot
            opts.window = self._tile_position(len(self.scrcpy.running_serials()) + self._launching)
        scrcpy_cmd = self.ctx.android.scrcpy_command
        adb_path = self.ctx.android.adb.path
        self._launching += 1

        def start(version) -> None:
            self._launching = max(0, self._launching - 1)
            try:
                self.scrcpy.launch(scrcpy_cmd, adb_path, dev.serial, f"{dev.name} — Termora", opts, version=version)
            except Exception as e:  # noqa: BLE001
                self.toast(error_text(e), "error")
                if "not found" in error_text(e):
                    self.open_settings()
                return
            self.ctx.log_activity("android", f"Opened screen mirroring for {dev.name}" + (" (view only)" if read_only
                                                                                         else ""))
            if read_only:
                hint = "(view only — clicks are blocked by the phone)"
            elif opts.turn_screen_off:
                hint = ("The phone's display turns off; keep using it in the window. Alt+Shift+O turns the phone "
                        "display on, Alt+O off again. It comes back on when you close the window.")
            else:
                hint = "Click and type in the window to control the phone (Alt+F fullscreen, Alt+O phone display off)."
            self.toast(f"Opening the screen of {dev.name}… {hint}", "info")

        if not scrcpy_cmd:
            start(())
            return
        # The version probe runs scrcpy once (cached); keep it off the GUI thread.
        run_task(self.scrcpy.version_of, scrcpy_cmd, on_done=start, on_error=lambda _e: start(()), context=self)

    def _open_toolbar(self, serial: str) -> None:
        """Dock the side toolbar to the new scrcpy window (Settings: "Show the side toolbar")."""
        if not self.ctx.settings.get("scrcpy_side_toolbar"):
            return
        old = self.toolbars.pop(serial, None)
        if old is not None:
            old.cleanup()
            old.close()
        pid = self.scrcpy.pid_of(serial)
        if not pid:
            return
        from app.ui.components.android.screen_toolbar import ScreenToolbar
        tb = ScreenToolbar(self, serial, pid)
        tb.destroyed.connect(lambda _o=None, s=serial, t=tb: self.toolbars.get(s) is t and self.toolbars.pop(s, None))
        self.toolbars[serial] = tb

    def _close_toolbar(self, serial: str) -> None:
        tb = self.toolbars.pop(serial, None)
        if tb is not None:
            tb.cleanup()          # also when the bar was never shown (window not found)
            tb.close()

    def _scrcpy_finished(self, serial: str, code: int, msg: str) -> None:
        self._close_toolbar(serial)
        self._sessions_changed()
        if msg:
            level = "warning" if "reopens automatically" in msg else "error"
            self.toast(f"Screen mirroring stopped: {msg}", level)

    def open_shell(self, dev: AndroidDevice) -> None:
        self.shell.pages["terminal"].open_android(dev.serial, dev.name)

    def screenshot(self, dev: AndroidDevice, open_after: bool = True) -> None:
        from app.ui.components.android.file_manager import default_download_dir
        name = "".join(c if c.isalnum() or c in "-_" else "_" for c in dev.name)
        dest = default_download_dir(self.ctx.settings) / f"Screenshot_{name}_{time.strftime('%Y%m%d-%H%M%S')}.png"

        def done(path) -> None:
            self.toast(f"Screenshot saved: {path}", "success")
            if open_after:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

        run_task(self.ctx.android.devices.screenshot, dev.serial, dest, on_done=done,
                 on_error=lambda e: self.toast(error_text(e), "error"), context=self)

    def disconnect(self, dev: AndroidDevice) -> None:
        if self.scrcpy.is_running(dev.serial):
            self.scrcpy.stop(dev.serial)
        if self.ctx.android_repo.get(dev.serial):
            self.ctx.android_repo.set_auto_reconnect(dev.serial, False)   # user chose to disconnect

        def done(_r) -> None:
            self.toast(f"Disconnected {dev.name}", "success")
            self.ctx.log_activity("android", f"Disconnected Wi-Fi device {dev.name} ({dev.serial})")
            self.monitor.poll()

        run_task(self.ctx.android.devices.disconnect, dev.serial, on_done=done,
                 on_error=lambda e: self.toast(error_text(e), "error"), context=self)

    def connect_saved(self, dev: AndroidDevice) -> None:
        host, _, port = dev.address.rpartition(":")
        self.ctx.android_repo.set_auto_reconnect(dev.serial, True)
        self.toast(f"Connecting to {dev.address}…")

        def failed(e: BaseException) -> None:
            self.toast(f"{error_text(e)} You can enter the new address under Connect Wi-Fi.", "error")
            self.open_wifi_dialog(start_tab=1, address=f"{host}:")

        run_task(self.ctx.android.devices.connect, host.strip("[]"), port,
                 on_done=lambda _t: self.monitor.poll(), on_error=failed, context=self)

    def forget(self, dev: AndroidDevice) -> None:
        if confirm(self, "Forget device", f"Remove <b>{dev.name}</b> from the saved devices? It stays paired on the "
                   "phone; you can connect it again at any time.", "Forget", danger=True):
            self.ctx.android_repo.forget(dev.serial)
            self.monitor.poll()

    def reconnect(self, dev: AndroidDevice) -> None:
        run_task(self.ctx.android.devices.reconnect, dev.serial, on_done=lambda _r: self.monitor.poll(),
                 on_error=lambda e: self.toast(error_text(e), "error"), context=self)

    def switch_to_wifi(self, dev: AndroidDevice) -> None:
        if not confirm(self, "Switch to Wi-Fi",
                       f"Restart ADB on <b>{dev.name}</b> in network mode (port 5555) and connect over Wi-Fi?"
                       "<br><br><b>Security:</b> in this mode the phone accepts ADB connections on port 5555 from "
                       "your network without the Wireless-debugging pairing step (Android still asks to authorize "
                       "new computers). Use it only on a trusted network and close the port afterwards "
                       "(⋯ → Close network ADB port). It also ends when the phone reboots.", "Switch"):
            return
        devices = self.ctx.android.devices

        def work():
            target = devices.enable_tcpip(dev.serial)
            host, _, port = target.rpartition(":")
            for _ in range(10):
                time.sleep(0.8)
                try:
                    return devices.connect(host, port, timeout=8)
                except Exception:  # noqa: BLE001 - adbd restarts for a moment
                    continue
            return devices.connect(host, port, timeout=10)

        def done(target: str) -> None:
            self.toast(f"{dev.name} is now connected over Wi-Fi ({target}). You can unplug the cable.", "success")
            self.ctx.log_activity("android", f"Switched {dev.name} to network ADB on {target}", "warning")
            self.monitor.poll()

        self.toast(f"Switching {dev.name} to Wi-Fi…")
        run_task(work, on_done=done, on_error=lambda e: self.toast(error_text(e), "error"), context=self)

    def close_network_port(self, dev: AndroidDevice) -> None:
        if not confirm(self, "Close network ADB port", f"Restart ADB on <b>{dev.name}</b> in USB-only mode? "
                       "The Wi-Fi connection ends; reconnect with a cable or Wireless debugging.", "Close port"):
            return

        def done(_r) -> None:
            self.toast(f"{dev.name}: network ADB port closed", "success")
            self.ctx.log_activity("android", f"Closed network ADB port on {dev.name}")
            if self.ctx.android_repo.get(dev.serial):
                self.ctx.android_repo.set_auto_reconnect(dev.serial, False)
            QTimer.singleShot(800, self.monitor.poll)

        run_task(self.ctx.android.devices.disable_tcpip, dev.serial, on_done=done,
                 on_error=lambda e: self.toast(error_text(e), "error"), context=self)

    def rename(self, dev: AndroidDevice) -> None:
        name, ok = QInputDialog.getText(self, "Rename device", "Name shown in Termora:", text=dev.name)
        if not ok:
            return
        if self.ctx.android_repo.get(dev.serial) is None:
            self.ctx.android_repo.remember(dev)
        self.ctx.android_repo.set_nickname(dev.serial, name)
        dev.nickname = name.strip()
        self.monitor.poll()

    def reboot(self, dev: AndroidDevice) -> None:
        if not confirm(self, "Reboot device", f"Reboot <b>{dev.name}</b> now? Unsaved work on the phone may be lost "
                       "and Wi-Fi debugging may need to be reconnected.", "Reboot", danger=True):
            return
        run_task(self.ctx.android.devices.reboot, dev.serial,
                 on_done=lambda _r: self.toast(f"Rebooting {dev.name}…", "info"),
                 on_error=lambda e: self.toast(error_text(e), "error"), context=self)
        self.ctx.log_activity("android", f"Rebooted {dev.name}", "warning")

    def open_wifi_dialog(self, start_tab: int = 0, address: str = "") -> None:
        if not self.ctx.android.adb.available:
            self.open_settings()
            return
        from app.ui.components.android.wifi_dialog import WirelessDialog
        dlg = WirelessDialog(self.ctx, self, start_tab)
        if address:
            dlg.conn_addr.setText(address)
        dlg.connected.connect(lambda _t: QTimer.singleShot(300, self.monitor.poll))
        dlg.exec()

    def install_apk(self) -> None:
        ready = [d for d in self.devices if d.ready]
        if not ready:
            self.toast("Connect a device first.", "warning")
            return
        from app.ui.components.android.apps_panel import InstallDialog
        InstallDialog(self, ready, ready[0].serial if len(ready) == 1 else None, parent=self).exec()

    def open_settings(self) -> None:
        self.shell.navigate("settings")
        settings = self.shell.pages["settings"]
        if hasattr(settings, "show_remote_devices"):
            settings.show_remote_devices()


def _neg_iso(iso: str) -> str:
    """Sort key that orders ISO timestamps newest first."""
    return "".join(chr(0x10FFFF - ord(c)) for c in (iso or ""))


__all__ = ["DevicesPage", "Path"]
