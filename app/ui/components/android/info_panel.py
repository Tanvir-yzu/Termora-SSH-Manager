"""Overview for the selected Android device."""
from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.android.models import AndroidDevice
from app.ui.components.android.device_card import ago
from app.ui.components.widgets import (
    MetricBar,
    button,
    fmt_bytes,
    fmt_duration,
    label,
    repolish,
    set_icon,
)
from app.ui.themes import theme


class PhoneBattery(QAbstractButton):
    level: int | None = None

    def __init__(self):
        super().__init__()
        self.setFixedSize(76, 144)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Open interactive screen")
        self.setAccessibleName("Open interactive screen")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        gradient = QLinearGradient(0, 0, 76, 144)
        gradient.setColorAt(0, QColor("#e1544e"))
        gradient.setColorAt(1, QColor("#76272c"))
        p.setBrush(gradient)
        edge = theme.current().accent if self.hasFocus() or self.underMouse() else "#421b21"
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
        p.drawText(self.rect(), Qt.AlignCenter, f"{self.level}%" if self.level is not None else "—")


def card():
    frame = QFrame()
    frame.setObjectName("DeviceTile")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(15, 12, 15, 12)
    layout.setSpacing(10)
    return frame, layout


class InfoPanel(QScrollArea):
    def __init__(self, page, parent: QWidget | None = None):
        super().__init__(parent)
        self.page = page
        self.dev: AndroidDevice | None = None
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        self.setWidget(body)
        self.columns = QGridLayout(body)
        self.columns.setSpacing(14)
        self.columns.setAlignment(Qt.AlignTop)
        self.left, self.right = QWidget(), QWidget()
        self.columns.addWidget(self.left, 0, 0)
        self.compact = None
        self.actions = []

        v = QVBoxLayout(self.left)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        hero, content = card()
        row = QHBoxLayout()
        row.setSpacing(15)
        content.addLayout(row)
        self.phone = PhoneBattery()
        self.phone.clicked.connect(lambda: self.page.do_action("control", self.dev.serial))
        row.addWidget(self.phone)
        identity = QVBoxLayout()
        identity.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.name = label("", "h2", wrap=True)
        self.name.setTextFormat(Qt.PlainText)
        self.version = label("", "muted")
        self.connection = label("")
        self.power = label("")
        identity.addWidget(self.name)
        identity.addWidget(self.version)
        for item in (self.connection, self.power):
            item.setObjectName("PhoneStatus")
            identity.addWidget(item, alignment=Qt.AlignLeft)
        row.addLayout(identity, 1)
        media, controls = card()
        media.setObjectName("MediaTile")
        controls.addWidget(label("Phone media", "h3"))
        playback = QHBoxLayout()
        for caption, key in (("Previous", "media_previous"), ("Play / pause", "media_play_pause"),
                             ("Next", "media_next")):
            playback.addWidget(self._tile(caption, None, lambda k=key: self._key(k)))
        controls.addLayout(playback)
        volume = QHBoxLayout()
        for caption, icon, key in (("Quieter", "volume-down", "volume_down"), ("Louder", "volume-up", "volume_up")):
            volume.addWidget(self._tile(caption, icon, lambda k=key: self._key(k)))
        controls.addLayout(volume)
        row.addWidget(media)
        v.addWidget(hero)

        shortcuts = QHBoxLayout()
        for caption, icon, action in (("Mirror screen", "cast", "screen"), ("Send files", "folder", "files"),
                                      ("Apps", "grid", "apps"), ("Screenshot", "camera", "screenshot")):
            shortcuts.addWidget(self._tile(caption, icon, lambda a=action: self.page.do_action(a, self.dev.serial),
                                           large=True), 1)
        v.addLayout(shortcuts)

        side = QVBoxLayout(self.right)
        side.setContentsMargins(0, 0, 0, 0)
        side.setSpacing(12)
        panel, controls = card()
        controls.addWidget(label("Phone controls", "h3"))
        nav = QHBoxLayout()
        for caption, icon, key in (("Back", "arrow-left", "back"), ("Home", "home", "home"),
                                   ("Recent", "grid", "recent"), ("Wake", "sun", "wakeup"), ("Sleep", "moon", "sleep")):
            nav.addWidget(self._tile(caption, icon, lambda k=key: self._key(k), large=True))
        controls.addLayout(nav)
        extra = QHBoxLayout()
        for caption, icon, method in (("Notifications", "bell", "notifications"),
                                      ("Quick settings", "settings", "quick_settings")):
            extra.addWidget(self._tile(caption, icon, lambda m=method: self.page.screen_panel.live.call(m)))
        controls.addLayout(extra)
        side.addWidget(panel)

        keyboard, entry = card()
        entry.addWidget(label("Type on phone", "h3"))
        line = QHBoxLayout()
        self.text = QLineEdit()
        self.text.setPlaceholderText("Text for the focused field")
        self.text.returnPressed.connect(self._send_text)
        line.addWidget(self.text, 1)
        line.addWidget(self._tile("Send", "arrow-right", self._send_text))
        entry.addLayout(line)
        side.addWidget(keyboard)
        timeline, history = card()
        heading = QHBoxLayout()
        heading.addWidget(label("Timeline", "h3"), 1)
        heading.addWidget(button("View all", "history", "ghost", on_click=self._history))
        history.addLayout(heading)
        self.events = []
        for _ in range(5):
            item = label("", "muted")
            history.addWidget(item)
            self.events.append(item)
        side.addWidget(timeline)
        side.addStretch()
        self.refresh_theme()
        details = QWidget()
        self.columns.addWidget(details, 2, 0)
        v = QVBoxLayout(details)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(12)
        top = QHBoxLayout()
        top.addWidget(label("Device information", "h2"))
        top.addStretch(1)
        self.updated = label("", "subtle")
        top.addWidget(self.updated)
        top.addWidget(button("Refresh", "refresh", on_click=self.refresh))
        v.addLayout(top)
        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.battery_card, self.battery_bar, self.battery_text = self._meter("battery", "Battery")
        self.storage_card, self.storage_bar, self.storage_text = self._meter("disk", "Storage (/data)")
        cards.addWidget(self.battery_card)
        cards.addWidget(self.storage_card)
        v.addLayout(cards)
        self.grid_host = QFrame()
        self.grid_host.setObjectName("DeviceTile")
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(18, 14, 18, 14)
        self.grid.setHorizontalSpacing(24)
        self.grid.setVerticalSpacing(8)
        v.addWidget(self.grid_host)
        v.addStretch(1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.viewport().width() < 970
        if compact != self.compact:
            self.compact = compact
            self.columns.removeWidget(self.right)
            if compact:
                self.columns.addWidget(self.right, 1, 0)
            else:
                self.columns.addWidget(self.right, 0, 1, 3, 1)
            self.columns.setColumnStretch(0, 2)
            self.columns.setColumnStretch(1, 0 if compact else 1)

    def refresh_theme(self):
        dark = theme.current().name == "dark"
        surface, inset, tile, hover = (("#29222e", "#483038", "#392a34", "#593440") if dark else
                                       ("#fce8e5", "#eacdcc", "#fff5f2", "#ffd7d2"))
        self.setStyleSheet(f"""
            QFrame#DeviceTile {{ background: {surface}; border-radius: 20px; }}
            QFrame#MediaTile {{ background: {inset}; border-radius: 16px; }}
            QLabel#PhoneStatus {{ background: {tile}; border-radius: 12px; padding: 4px 10px; }}
            QToolButton#DeviceAction {{ background: {tile}; border: none; border-radius: 13px;
                                        padding: 8px 5px; font-weight: 600; }}
            QToolButton#DeviceAction:hover {{ background: {hover}; }}
            QToolButton#DeviceAction:pressed {{ background: #ad3838; color: white; }}
            QToolButton#DeviceAction:focus {{ border: 1px solid #db6464; }}
        """)

    def _tile(self, caption, icon, callback, large=False):
        b = QToolButton()
        b.setObjectName("DeviceAction")
        b.setText(caption)
        b.setCursor(Qt.PointingHandCursor)
        b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        b.setMinimumHeight(68 if large else 34)
        if icon:
            set_icon(b, icon, "danger", 20 if large else 16)
            b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon if large else Qt.ToolButtonTextBesideIcon)
        b.clicked.connect(lambda: callback())
        self.actions.append(b)
        return b

    def _key(self, name):
        self.page.screen_panel.live.key(name)

    def _send_text(self):
        value = self.text.text()
        if not value or not self.dev or not self.dev.ready:
            return
        if not value.isascii() or not value.isprintable():
            self.page.toast("Use Mirror screen to type non-ASCII characters.", "warning")
            return
        self.page.screen_panel.live.type_text(value)
        self.text.clear()

    def _history(self):
        self.page.show_history()
        self._timeline()

    def _timeline(self):
        events = self.page.ctx.android_repo.events(limit=len(self.events), serial=self.dev.serial)
        for index, item in enumerate(self.events):
            item.setVisible(index < len(events) or index == 0)
            if index < len(events):
                event = events[index]
                connection = {"usb": "USB", "wifi": "Wi-Fi"}.get(event.connection, event.connection)
                item.setText(f"{event.event.capitalize()} · {connection} · {ago(event.created_at)}")
            elif index == 0:
                item.setText("No connection events yet")

    def _meter(self, icon: str, title: str):
        card = QFrame()
        card.setObjectName("DeviceTile")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        bar = MetricBar(title, icon)
        lay.addWidget(bar)
        text = label("Not available", "subtle")
        lay.addWidget(text)
        return card, bar, text

    def set_device(self, dev: AndroidDevice | None) -> None:
        if not dev or not dev.ready or not self.dev or self.dev.serial != dev.serial:
            self.text.clear()
        for widget in [self.phone, self.text, *self.actions]:
            widget.setEnabled(bool(dev and dev.ready))
        self.dev = dev
        self.render()

    def refresh(self) -> None:
        if self.dev and self.dev.ready:
            self.page.monitor.refresh_info(self.dev.serial)
            self.updated.setText("Refreshing…")

    def render(self) -> None:
        while self.grid.count():
            it = self.grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        d = self.dev
        if d is None:
            return
        i = d.info
        self.phone.level = i.battery_level if i else None
        self.phone.update()
        self.name.setText(d.name)
        self.version.setText(f"Android {i.android_version}" if i and i.android_version else "")
        self.connection.setText(f"{d.connection_text} · {d.state_text}" if d.ready else d.state_text)
        self.power.setText(i.battery_status if i else "")
        self.power.setVisible(bool(self.power.text()))
        self._timeline()
        rows: list[tuple[str, str]] = [("Serial number", d.serial), ("Connection", d.connection_text +
                                       (f" ({d.address})" if d.address else f" (port {d.usb_port})" if d.usb_port else "")),
                                       ("ADB state", d.state_text)]
        if d.connected_since:
            rows.append(("Connected for", fmt_duration(time.monotonic() - d.connected_since)))
        if i:
            for key, val in (("Device name", i.device_name), ("Manufacturer", i.manufacturer.title()),
                             ("Brand", i.brand), ("Model", i.model),
                             ("Android version", i.android_version), ("SDK level", str(i.sdk) if i.sdk else ""),
                             ("Security patch", i.security_patch), ("CPU ABI", i.abi), ("Build", i.build_id),
                             ("Screen resolution", i.resolution), ("Density", f"{i.density} dpi" if i.density else ""),
                             ("Wi-Fi IP address", i.wifi_ip),
                             ("Battery temperature", f"{i.battery_temp_c:.1f} °C" if i.battery_temp_c is not None else ""),
                             ("Power source", i.powered_by)):
                if val:
                    rows.append((key, val))
        for n, (k, val) in enumerate(rows):
            kl = label(k, "muted")
            vl = QLabel(val)
            vl.setTextFormat(Qt.PlainText)
            vl.setWordWrap(True)
            vl.setMinimumWidth(0)
            vl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            vl.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            self.grid.addWidget(kl, n // 2, (n % 2) * 2)
            self.grid.addWidget(vl, n // 2, (n % 2) * 2 + 1)
        self.grid.setColumnStretch(1, 1)
        self.grid.setColumnStretch(3, 1)
        if i and i.battery_level is not None:
            self.battery_bar.set(i.battery_level)
            # a full battery is good news: colour by how *empty* it is
            lvl = "crit" if i.battery_level <= 15 else "warn" if i.battery_level <= 30 else "ok"
            self.battery_bar.bar.setProperty("level", lvl)
            repolish(self.battery_bar.bar)
            self.battery_text.setText(i.battery_status or "")
        else:
            self.battery_bar.set(None)
            self.battery_text.setText("Not available")
        if i and i.storage_total_kb and i.storage_free_kb is not None:
            used = i.storage_total_kb - i.storage_free_kb
            self.storage_bar.set(used * 100 / i.storage_total_kb)
            self.storage_text.setText(f"{fmt_bytes(used * 1024)} used · {fmt_bytes(i.storage_free_kb * 1024)} free "
                                      f"of {fmt_bytes(i.storage_total_kb * 1024)}")
        else:
            self.storage_bar.set(None)
            self.storage_text.setText("Not available")
        self.updated.setText("Live from ADB" if i else ("Reading…" if d.ready else "Device not connected"))
