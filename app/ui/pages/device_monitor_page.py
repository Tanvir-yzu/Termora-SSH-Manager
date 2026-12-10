"""Device Monitor: live metrics for every connected Android device (only values ADB returned)."""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from app.android.models import AndroidDevice
from app.ui.components.widgets import (EmptyState, IconLabel, MetricBar, PageHeader, button, fmt_bytes, fmt_duration,
                                       label, repolish)
from app.ui.pages.base import Page


class MetricCard(QFrame):
    def __init__(self, dev: AndroidDevice, on_open):
        super().__init__()
        self.setObjectName("GlassCard")
        self.setMinimumWidth(340)
        self.setMaximumWidth(620)
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(10)
        top = QHBoxLayout()
        top.addWidget(IconLabel("smartphone", "cyan", 20))
        col = QVBoxLayout()
        col.setSpacing(0)
        col.addWidget(label(dev.name, "h2"))
        i = dev.info
        meta = " · ".join(x for x in ((i.manufacturer.title() if i and i.manufacturer else ""),
                                      (i.model if i and i.model else dev.model), dev.connection_text) if x)
        col.addWidget(label(meta, "muted"))
        top.addLayout(col, 1)
        top.addWidget(button("Open", "arrow-right", "ghost", "Open the device workspace", lambda: on_open(dev.serial)))
        v.addLayout(top)
        if i is None:
            v.addWidget(label("Reading device information…", "subtle"))
            return
        bat = MetricBar("Battery", "battery")
        if i.battery_level is not None:
            bat.set(i.battery_level, f"{i.battery_level}%" + (f" · {i.battery_status}" if i.battery_status else ""))
            bat.bar.setProperty("level", "crit" if i.battery_level <= 15 else "warn" if i.battery_level <= 30 else "ok")
            repolish(bat.bar)
        else:
            bat.set(None, "not available")
        v.addWidget(bat)
        sto = MetricBar("Storage (/data)", "disk")
        if i.storage_total_kb and i.storage_free_kb is not None:
            used = i.storage_total_kb - i.storage_free_kb
            sto.set(used * 100 / i.storage_total_kb, f"{fmt_bytes(i.storage_free_kb * 1024)} free of "
                                                    f"{fmt_bytes(i.storage_total_kb * 1024)}")
        else:
            sto.set(None, "not available")
        v.addWidget(sto)
        mem = MetricBar("Memory", "memory")
        if i.mem_total_kb and i.mem_available_kb is not None:
            used = i.mem_total_kb - i.mem_available_kb
            mem.set(used * 100 / i.mem_total_kb, f"{fmt_bytes(i.mem_available_kb * 1024)} available of "
                                                f"{fmt_bytes(i.mem_total_kb * 1024)}")
        else:
            mem.set(None, "not available")
        v.addWidget(mem)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        facts = [("Android", f"{i.android_version} (SDK {i.sdk})" if i.android_version and i.sdk else i.android_version),
                 ("Screen", f"{i.resolution} · {i.density} dpi" if i.resolution and i.density else i.resolution),
                 ("Charging", {"Charging": f"Yes ({i.powered_by})" if i.powered_by else "Yes",
                               "Full": "Full", "Discharging": "No", "Not charging": "No"}.get(i.battery_status, "")),
                 ("Temperature", f"{i.battery_temp_c:.1f} °C" if i.battery_temp_c is not None else ""),
                 ("Wi-Fi IP", i.wifi_ip),
                 ("Connected for", fmt_duration(time.monotonic() - dev.connected_since) if dev.connected_since else "")]
        n = 0
        for k, val in facts:
            if not val:
                continue                     # never show invented values
            grid.addWidget(label(k, "subtle"), n // 2, (n % 2) * 2)
            grid.addWidget(label(val), n // 2, (n % 2) * 2 + 1)
            n += 1
        v.addLayout(grid)


class DeviceMonitorPage(Page):
    key = "devmonitor"
    title = "Device Monitor"

    def __init__(self, shell):
        super().__init__(shell)
        self.updated = label("", "subtle")
        self.root.addWidget(PageHeader("Device Monitor", "Battery, storage, memory and connection of every connected "
                                       "Android device.", [self.updated, button("Refresh now", "refresh", None,
                                                                                on_click=self.refresh)]))
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        host = QWidget()
        host.setObjectName("ScrollContent")
        self.grid = QGridLayout(host)
        self.grid.setContentsMargins(0, 0, 4, 0)
        self.grid.setSpacing(14)
        self.grid.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(host)
        self.root.addWidget(self.scroll, 1)
        self.empty = EmptyState("activity", "No connected devices",
                                "Connect an Android device (Remote Devices) to see its live metrics here.",
                                button("Go to Remote Devices", "smartphone", None,
                                       on_click=lambda: self.shell.navigate("devices")))
        self.root.addWidget(self.empty, 1)
        self.cards: list[QWidget] = []
        self.timer = QTimer(self, timeout=self.refresh)
        self._connected = False

    def _devices(self):
        return self.shell.pages.get("devices")

    def on_show(self) -> None:
        page = self._devices()
        if page is None:
            return
        if not self._connected:
            page.monitor.devices_changed.connect(lambda _d: self.isVisible() and self.render())
            self._connected = True
        if not page.monitor.running:
            page.monitor.start()
        self.timer.start(max(10, int(self.ctx.settings.get("adb_info_refresh_seconds") or 30)) * 1000)
        self.refresh()
        self.render()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.timer.stop()

    def refresh(self) -> None:
        page = self._devices()
        if page is None:
            return
        for d in page.devices:
            if d.ready:
                page.monitor.refresh_info(d.serial)
        self.updated.setText(f"Updated {time.strftime('%H:%M:%S')}")

    def render(self) -> None:
        page = self._devices()
        devs = [d for d in page.devices if d.ready] if page else []
        for c in self.cards:
            c.setParent(None)
            c.deleteLater()
        self.cards = []
        self.empty.setVisible(not devs)
        self.scroll.setVisible(bool(devs))
        cols = max(1, min(3, (self.scroll.viewport().width() or 1000) // 380))
        for n, d in enumerate(devs):
            card = MetricCard(d, lambda s: (self.shell.navigate("devices"), page.open_device(s, "info")))
            self.grid.addWidget(card, n // cols, n % cols)
            self.cards.append(card)

    def shutdown(self) -> None:
        self.timer.stop()
