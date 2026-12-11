"""A device card: identity, connection, live facts (only what ADB actually returned) and actions."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget

from app.android.models import READY, SAVED, STATE_HELP, USB, WIFI, AndroidDevice
from app.ui.components import icons
from app.ui.components.widgets import IconLabel, StatusDot, button, fmt_bytes, fmt_duration, label, repolish, tool_button
from app.ui.themes import theme


def _state_dot(dev: AndroidDevice) -> str:
    return {READY: "online", SAVED: "unknown", "unauthorized": "connecting", "authorizing": "connecting"}.get(
        dev.state, "offline")


def facts(dev: AndroidDevice) -> list[tuple[str, str]]:
    """(icon, text) facts that could actually be read from the device; nothing is guessed."""
    out: list[tuple[str, str]] = []
    i = dev.info
    if not i:
        return out
    if i.android_version:
        out.append(("smartphone", f"Android {i.android_version}" + (f" · SDK {i.sdk}" if i.sdk else "")))
    if i.battery_level is not None:
        status = f" · {i.battery_status}" if i.battery_status and i.battery_status != "Unknown" else ""
        out.append(("battery", f"{i.battery_level}%{status}"))
    if i.resolution:
        out.append(("monitor", i.resolution + (f" · {i.density} dpi" if i.density else "")))
    if i.storage_total_kb and i.storage_free_kb is not None:
        out.append(("disk", f"{fmt_bytes(i.storage_free_kb * 1024)} free of {fmt_bytes(i.storage_total_kb * 1024)}"))
    return out


def ago(iso: str) -> str:
    """"5 min ago" for an ISO timestamp ("" if unknown)."""
    from datetime import datetime
    try:
        delta = (datetime.now() - datetime.fromisoformat(iso)).total_seconds()
    except (TypeError, ValueError):
        return ""
    if delta < 90:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)} min ago"
    if delta < 86400:
        return f"{int(delta // 3600)} h ago"
    return f"{int(delta // 86400)} d ago"


class ElidedLabel(QLabel):
    """Single-line label that shortens its text with "…" instead of being clipped."""

    def __init__(self, text: str = ""):
        super().__init__()
        self._full = text
        from PySide6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(60)
        self.setToolTip(text)
        super().setText(text)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        super().setText(self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(10, self.width())))

    def full_text(self) -> str:
        return self._full


class DeviceCard(QFrame):
    action = Signal(str, str)        # action key, serial
    selection_changed = Signal(str, bool)

    def __init__(self, dev: AndroidDevice, mirroring: bool = False, parent: QWidget | None = None,
                 selected: bool = False, recovering: bool = False,
                 recording: bool = False):
        super().__init__(parent)
        self.setObjectName("GlassCard")
        self.setMinimumWidth(320)
        self.setMaximumWidth(520)
        self.installEventFilter(self)
        self.dev = dev
        self._recording = recording
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 14)
        v.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(12)
        if dev.ready:
            self.check = QCheckBox()
            self.check.setToolTip("Select for batch actions")
            self.check.setChecked(selected)
            self.check.toggled.connect(lambda on: self.selection_changed.emit(dev.serial, on))
            top.addWidget(self.check, 0, Qt.AlignTop)
        tile = QFrame()
        tile.setObjectName("DeviceIconTile")
        tile.setFixedSize(46, 46)
        tl = QHBoxLayout(tile)
        tl.setContentsMargins(11, 11, 11, 11)
        self.icon = IconLabel("smartphone", "cyan" if dev.ready else "subtle", 24)
        tl.addWidget(self.icon)
        top.addWidget(tile)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.name = ElidedLabel(dev.name)
        self.name.setObjectName("DeviceName")
        col.addWidget(self.name)
        self.meta = QLabel(self._meta())
        self.meta.setObjectName("DeviceMeta")
        self.meta.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        col.addWidget(self.meta)
        self.serial = QLabel(dev.serial)
        self.serial.setObjectName("DeviceSerial")
        self.serial.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        col.addWidget(self.serial)
        top.addLayout(col, 1)
        if dev.state != "unauthorized":
            self.star = tool_button("star", "Remove from favorites" if dev.favorite else "Add to favorites",
                                    lambda: self.action.emit("favorite", dev.serial),
                                    role="warning" if dev.favorite else "subtle")
            top.addWidget(self.star, 0, Qt.AlignTop)
        self.more = tool_button("more", "More options", self._more_menu)
        top.addWidget(self.more, 0, Qt.AlignTop)
        v.addLayout(top)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        conn_icon = "usb" if dev.connection == USB else "wifi" if dev.connection == WIFI else "monitor"
        self.conn_chip = label(f"  {dev.connection_text}", "badge-accent")
        self.conn_chip.setToolTip(dev.address or dev.usb_port and f"USB port {dev.usb_port}" or "")
        self._chip_icon = conn_icon
        chips.addWidget(self.conn_chip)
        self.dot = StatusDot(_state_dot(dev), 8)
        chips.addWidget(self.dot)
        role = "badge-success" if dev.ready else "badge-warning" if dev.state in ("unauthorized", "authorizing") \
            else "badge" if dev.state == SAVED else "badge-danger"
        self.state_chip = label(dev.state_text, role)
        chips.addWidget(self.state_chip)
        if mirroring:
            chips.addWidget(label("Mirroring", "badge-accent"))
        if recording:
            chips.addWidget(label("● Recording", "badge-danger"))
        if recovering and not mirroring:
            chips.addWidget(label("Screen reconnecting…", "badge-warning"))
        chips.addStretch(1)
        if dev.ready and dev.connected_since:
            self.uptime = label(f"up {fmt_duration(time.monotonic() - dev.connected_since)}", "subtle")
            self.uptime.setToolTip("Time since ADB reported this device connected")
            chips.addWidget(self.uptime)
        elif dev.state == SAVED and dev.last_seen:
            seen = label(f"seen {ago(dev.last_seen)}", "subtle")
            seen.setToolTip(f"Last connected {dev.last_seen.replace('T', ' ')}")
            chips.addWidget(seen)
        v.addLayout(chips)
        if dev.tags or dev.group_name:
            tags = QHBoxLayout()
            tags.setSpacing(5)
            if dev.group_name:
                g = label(f"▣ {dev.group_name}", "badge")
                g.setToolTip("Device group")
                tags.addWidget(g)
            for t in dev.tags[:5]:
                tags.addWidget(label(f"#{t}", "badge"))
            if len(dev.tags) > 5:
                tags.addWidget(label(f"+{len(dev.tags) - 5}", "subtle"))
            tags.addStretch(1)
            v.addLayout(tags)

        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)
        fs = facts(dev)
        for n, (ic, text) in enumerate(fs):
            cell = QHBoxLayout()
            cell.setSpacing(6)
            cell.addWidget(IconLabel(ic, "subtle", 14))
            t = QLabel(text)
            t.setObjectName("DeviceFact")
            cell.addWidget(t, 1)
            grid.addLayout(cell, n // 2, n % 2)
        if fs:
            v.addLayout(grid)
        elif dev.ready:
            from app.ui.components.skeleton import SkeletonLines
            self.loading = SkeletonLines((None, 210))
            self.loading.setToolTip("Reading device information…")
            v.addWidget(self.loading)
        help_text = STATE_HELP.get(dev.state)
        if help_text:
            h = label(help_text, "subtle", wrap=True)
            v.addWidget(h)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        if dev.ready:
            self.btn_screen = button("Screen", "cast", "primary", "Open the live screen (scrcpy): mouse, keyboard, "
                                     "clipboard and audio", lambda: self.action.emit("screen", dev.serial))
            actions.addWidget(self.btn_screen)
            actions.addWidget(button("Files", "folder", None, "Browse and transfer files",
                                     lambda: self.action.emit("files", dev.serial)))
            actions.addWidget(button("Info", "info", None, "Device information",
                                     lambda: self.action.emit("info", dev.serial)))
            actions.addStretch(1)
            if dev.connection == WIFI:
                self.btn_disconnect = tool_button("power", "Disconnect this Wi-Fi device",
                                                  lambda: self.action.emit("disconnect", dev.serial))
                actions.addWidget(self.btn_disconnect)
        elif dev.state == SAVED and dev.connection == WIFI:
            actions.addWidget(button("Connect", "plug", "primary", f"Connect to {dev.address}",
                                     lambda: self.action.emit("connect", dev.serial)))
            actions.addStretch(1)
            actions.addWidget(button("Forget", "trash", "ghost", "Remove this saved device",
                                     lambda: self.action.emit("forget", dev.serial)))
        elif dev.state == SAVED:
            actions.addWidget(label("Plug in the USB cable to connect.", "subtle"))
            actions.addStretch(1)
            actions.addWidget(button("Forget", "trash", "ghost", "Remove this saved device",
                                     lambda: self.action.emit("forget", dev.serial)))
        else:
            actions.addWidget(button("Retry", "refresh", None, "Ask ADB to reconnect this device",
                                     lambda: self.action.emit("reconnect", dev.serial)))
            actions.addStretch(1)
            if dev.connection == WIFI:
                actions.addWidget(button("Disconnect", "power", "ghost", "Disconnect",
                                         lambda: self.action.emit("disconnect", dev.serial)))
        v.addLayout(actions)
        self.setProperty("dim", not dev.ready)
        self.setProperty("active", mirroring)
        self.refresh_theme()

    def _meta(self) -> str:
        d, i = self.dev, self.dev.info
        parts = []
        if i and i.manufacturer:
            parts.append(i.manufacturer.title())
        model = (i.model if i and i.model else d.model)
        if model:
            parts.append(model)
        if d.address and d.address != d.serial:
            parts.append(d.address)
        if d.state == SAVED:
            return " · ".join(parts) or "Remembered device"
        return " · ".join(parts) or ("Android device" if d.ready else "Details appear after authorization")

    def refresh_theme(self) -> None:
        p = theme.current()
        self.conn_chip.setText(f"{self.dev.connection_text}")
        self.icon.refresh()
        self.more.setIcon(icons.icon("more", p.muted, 16))

    def _more_menu(self) -> None:
        d = self.dev
        m = QMenu(self)
        muted = theme.current().muted

        def add(icon: str, text: str, key: str, enabled: bool = True) -> None:
            a = m.addAction(icons.icon(icon, muted, 16), text, lambda: self.action.emit(key, d.serial))
            a.setEnabled(enabled)

        if d.ready:
            add("smartphone", "Screen control panel", "control")
            add("terminal", "ADB Shell", "shell")
            add("logs", "Logcat", "logcat")
            add("package", "Apps && APK install", "apps")
            add("camera", "Save screenshot", "screenshot")
            add("stop" if self._recording else "play", "Stop recording" if self._recording else "Record screen",
                "record")
            rot = m.addMenu(icons.icon("refresh", muted, 16), "Rotate screen")
            for key, text in (("rotate_0", "Portrait (0°)"), ("rotate_1", "Landscape (90°)"),
                              ("rotate_2", "Portrait upside down (180°)"), ("rotate_3", "Landscape (270°)"),
                              ("rotate_auto", "Auto-rotate")):
                rot.addAction(text, lambda k=key: self.action.emit(k, d.serial))
            add("maximize", "Screen (fullscreen)", "screen_full")
            add("moon", "Screen with phone display off", "screen_private")
            add("moon", "Fullscreen with phone display off", "screen_private_full")
            m.addSeparator()
            if d.connection == USB:
                add("wifi", "Switch to Wi-Fi (adb tcpip)", "tcpip")
            elif d.connection == WIFI and d.serial.endswith(":5555"):
                add("lock", "Close network ADB port (adb usb)", "usb_mode")
            add("edit", "Rename…", "rename")
            add("settings", "Device settings, tags && group…", "profile")
            add("copy", "Copy serial", "copy_serial")
            m.addSeparator()
            add("refresh", "Reboot…", "reboot")
        else:
            add("copy", "Copy serial", "copy_serial")
            if d.state == SAVED:
                add("edit", "Rename…", "rename")
            add("settings", "Device settings, tags && group…", "profile")
        m.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))

    def eventFilter(self, obj, ev):
        if obj is self and ev.type() in (QEvent.Enter, QEvent.Leave):
            self.setProperty("hover", ev.type() == QEvent.Enter)
            repolish(self)
        return super().eventFilter(obj, ev)

    def mouseDoubleClickEvent(self, ev) -> None:
        if self.dev.ready:
            self.action.emit("info", self.dev.serial)
        super().mouseDoubleClickEvent(ev)
