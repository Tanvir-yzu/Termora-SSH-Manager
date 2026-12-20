"""A device card: identity, connection, live facts (only what ADB actually returned) and actions."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from app.android.models import (
    EMULATOR,
    READY,
    SAVED,
    STATE_HELP,
    USB,
    WIFI,
    AndroidDevice,
)
from app.ui.components import icons
from app.ui.components.widgets import (
    IconLabel,
    StatusDot,
    button,
    fmt_bytes,
    fmt_duration,
    label,
    repolish,
    tool_button,
)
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
        out.append(("disk", f"{fmt_bytes(i.storage_free_kb * 1024)} / {fmt_bytes(i.storage_total_kb * 1024)}"))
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
        self.setTextFormat(Qt.PlainText)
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


class PhoneBattery(QAbstractButton):
    level: int | None = None

    def __init__(self, *, compact=False):
        super().__init__()
        self.compact = compact
        self.setFixedSize(68 if compact else 76, 128 if compact else 144)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Open interactive screen")
        self.setAccessibleName("Open interactive screen")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(self.width() / 76, self.height() / 144)
        gradient = QLinearGradient(0, 0, 76, 144)
        if self.compact:
            gradient.setColorAt(0, QColor("#635afa"))
            gradient.setColorAt(0.45, QColor("#2344a0"))
            gradient.setColorAt(0.72, QColor("#103970"))
            gradient.setColorAt(1, QColor("#0c929b"))
        else:
            gradient.setColorAt(0, QColor("#e1544e"))
            gradient.setColorAt(1, QColor("#76272c"))
        p.setBrush(gradient)
        edge = "#506893" if self.compact else "#421b21"
        if self.hasFocus() or self.underMouse():
            edge = theme.current().accent
        p.setPen(QPen(QColor(edge), 3))
        p.drawRoundedRect(2, 2, 72, 140, 11, 11)
        p.drawPoint(38, 9)
        p.setPen(QPen(QColor("#50ffffff"), 3))
        p.drawLine(26, 134, 50, 134)
        p.drawArc(12, 46, 52, 52, 0, 5760)
        if self.level is not None:
            p.setPen(QPen(QColor("#69f1ac"), 3))
            p.drawArc(12, 46, 52, 52, 1440, -round(self.level * 57.6))
        p.setPen(Qt.white)
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        p.drawText(0, 0, 76, 144, Qt.AlignCenter, f"{self.level}%" if self.level is not None else "—")


class DeviceCard(QFrame):
    action = Signal(str, str)        # action key, serial
    selection_changed = Signal(str, bool)

    def __init__(self, dev: AndroidDevice, mirroring: bool = False, parent: QWidget | None = None,
                 selected: bool = False, recovering: bool = False,
                 recording: bool = False):
        super().__init__(parent)
        self.setObjectName("DeviceRow")
        self.installEventFilter(self)
        self.dev = dev
        self._recording = recording
        row = QHBoxLayout(self)
        row.setContentsMargins(18, 16, 18, 16)
        row.setSpacing(18)
        if dev.ready:
            self.check = QCheckBox()
            self.check.setToolTip("Select for batch actions")
            self.check.setChecked(selected)
            self.check.toggled.connect(lambda on: self.selection_changed.emit(dev.serial, on))
            row.addWidget(self.check)
            self.phone = PhoneBattery(compact=True)
            self.phone.level = dev.info.battery_level if dev.info else None
            self.phone.clicked.connect(lambda: self.action.emit("control", dev.serial))
            row.addWidget(self.phone)
        else:
            tile = QFrame()
            tile.setObjectName("DeviceIconTile")
            tile.setFixedSize(52, 52)
            tl = QHBoxLayout(tile)
            tl.addWidget(IconLabel("monitor" if dev.connection == EMULATOR else "smartphone", "muted", 24))
            row.addWidget(tile)
        v = QVBoxLayout()
        v.setSpacing(10)
        row.addLayout(v, 1)
        top = QHBoxLayout()
        top.setSpacing(8)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.name = ElidedLabel(dev.name)
        self.name.setObjectName("DeviceName")
        col.addWidget(self.name)
        self.meta = ElidedLabel(self._meta())
        self.meta.setVisible(self.meta.full_text() != dev.name)
        self.meta.setObjectName("DeviceMeta")
        self.meta.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        col.addWidget(self.meta)
        self.serial = ElidedLabel(dev.serial)
        self.serial.setObjectName("DeviceSerial")
        self.serial.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        col.addWidget(self.serial)
        top.addLayout(col, 1)
        top.addLayout(actions)
        if dev.state != "unauthorized":
            self.star = tool_button("star", "Remove from favorites" if dev.favorite else "Add to favorites",
                                    lambda: self.action.emit("favorite", dev.serial),
                                    role="warning" if dev.favorite else "subtle")
            top.addWidget(self.star)
        self.more = tool_button("more", "More options", self._more_menu)
        top.addWidget(self.more)
        v.addLayout(top)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        self.conn_chip = label(dev.connection_text, "badge-accent")
        self.conn_chip.setToolTip(dev.address or dev.usb_port and f"USB port {dev.usb_port}" or "")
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
            self.uptime = label(f"Connected for {fmt_duration(time.monotonic() - dev.connected_since)}", "muted")
            self.uptime.setToolTip("Time since ADB reported this device connected")
            chips.addWidget(self.uptime)
        elif dev.state == SAVED and dev.last_seen:
            seen = label(f"Last seen {ago(dev.last_seen)}", "muted")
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

        fs = facts(dev)
        if fs:
            metrics = QHBoxLayout()
            metrics.setSpacing(8)
            for icon, text in fs:
                metrics.addWidget(self._metric(icon, text), 1)
            v.addLayout(metrics)
        elif dev.ready:
            from app.ui.components.skeleton import SkeletonLines
            self.loading = SkeletonLines((None, 210))
            self.loading.setToolTip("Reading device information…")
            v.addWidget(self.loading)
        help_text = STATE_HELP.get(dev.state)
        if dev.state == SAVED:
            help_text = {USB: "Plug in the USB cable to reconnect.",
                         EMULATOR: "Start the emulator to reconnect."}.get(dev.connection)
        if help_text:
            v.addWidget(label(help_text, "muted", wrap=True))

        if dev.ready:
            self.btn_screen = button("Stop mirror" if mirroring else "Mirror screen", "stop" if mirroring else "cast",
                                     None if mirroring else "primary",
                                     "Close the screen window" if mirroring else "Mirror and control the live screen",
                                     lambda: self.action.emit("screen", dev.serial))
            actions.addWidget(self.btn_screen)
            actions.addWidget(button("Files", "folder", None, "Browse and transfer files",
                                     lambda: self.action.emit("files", dev.serial)))
            actions.addWidget(button("Info", "info", None, "Device information",
                                     lambda: self.action.emit("info", dev.serial)))
            if dev.connection == WIFI:
                self.btn_disconnect = tool_button("power", "Disconnect this Wi-Fi device",
                                                  lambda: self.action.emit("disconnect", dev.serial))
                actions.addWidget(self.btn_disconnect)
        elif dev.state == SAVED and dev.connection == WIFI:
            actions.addWidget(button("Connect", "plug", "primary", f"Connect to {dev.address}",
                                     lambda: self.action.emit("connect", dev.serial)))
            actions.addWidget(button("Forget", "trash", "ghost", "Remove this saved device",
                                     lambda: self.action.emit("forget", dev.serial)))
        elif dev.state == SAVED:
            actions.addWidget(button("Forget", "trash", "ghost", "Remove this saved device",
                                     lambda: self.action.emit("forget", dev.serial)))
        else:
            actions.addWidget(button("Retry", "refresh", None, "Ask ADB to reconnect this device",
                                     lambda: self.action.emit("reconnect", dev.serial)))
            if dev.connection == WIFI:
                actions.addWidget(button("Disconnect", "power", "ghost", "Disconnect",
                                         lambda: self.action.emit("disconnect", dev.serial)))
        self.setProperty("dim", not dev.ready)
        self.setProperty("active", mirroring)

    def _metric(self, icon: str, text: str) -> QFrame:
        tile = QFrame()
        tile.setObjectName("DeviceMetric")
        box = QVBoxLayout(tile)
        box.setContentsMargins(10, 7, 10, 8)
        box.setSpacing(4)
        line = QHBoxLayout()
        line.setSpacing(6)
        title, role = {"smartphone": ("System", "purple"), "monitor": ("Display", "cyan"),
                       "battery": ("Battery", "success"), "disk": ("Free storage", "accent")}[icon]
        line.addWidget(IconLabel(icon, role, 14))
        line.addWidget(label(title, "muted"), 1)
        box.addLayout(line)
        value = ElidedLabel(text)
        value.setObjectName("DeviceFact")
        box.addWidget(value)
        i = self.dev.info
        if icon in ("battery", "disk"):
            bar = QProgressBar()
            bar.setFixedHeight(4)
            bar.setTextVisible(False)
            if icon == "battery":
                bar.setValue(i.battery_level)
                bar.setProperty("level", "warn" if i.battery_level < 25 else "ok")
            else:
                bar.setValue(round(100 * i.storage_free_kb / i.storage_total_kb))
                bar.setToolTip(f"{bar.value()}% free")
            box.addWidget(bar)
        else:
            box.addSpacing(4)
        return tile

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
