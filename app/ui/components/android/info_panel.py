"""Device information / monitoring: only values ADB actually returned are shown."""
from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.android.models import AndroidDevice
from app.ui.components.widgets import MetricBar, button, fmt_bytes, fmt_duration, label, repolish


class InfoPanel(QWidget):
    def __init__(self, page, parent: QWidget | None = None):
        super().__init__(parent)
        self.page = page
        self.dev: AndroidDevice | None = None
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 16, 18, 16)
        v.setSpacing(14)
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
        self.grid_host.setObjectName("GlassCard")
        self.grid = QGridLayout(self.grid_host)
        self.grid.setContentsMargins(18, 14, 18, 14)
        self.grid.setHorizontalSpacing(24)
        self.grid.setVerticalSpacing(8)
        v.addWidget(self.grid_host)
        v.addStretch(1)

    def _meter(self, icon: str, title: str):
        card = QFrame()
        card.setObjectName("GlassCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        bar = MetricBar(title, icon)
        lay.addWidget(bar)
        text = label("Not available", "subtle")
        lay.addWidget(text)
        return card, bar, text

    def set_device(self, dev: AndroidDevice | None) -> None:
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
