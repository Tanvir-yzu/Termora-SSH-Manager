"""Wireless debugging: pair with a pairing code, connect by IP:port, or pick a device found via mDNS.

This follows Android's own flow (Settings → Developer options → Wireless debugging):
1. "Pair device with pairing code" shows an IP:port and a 6-digit code → Termora runs ``adb pair``.
2. The main Wireless debugging screen shows "IP address & Port" → Termora runs ``adb connect``.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QFormLayout, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
                               QTabWidget, QVBoxLayout, QWidget)

from app.android.adb import AdbError, split_address, validate_pair_code
from app.core.errors import AppError
from app.ui.components.widgets import Spinner, button, error_text, label
from app.workers.tasks import run_task

STEPS = ("On the phone: Settings → Developer options → <b>Wireless debugging</b> (turn it on). "
         "The phone and this PC must be on the same Wi-Fi network.")


class WirelessDialog(QDialog):
    connected = Signal(str)          # host:port that is now connected

    def __init__(self, ctx, parent: QWidget | None = None, start_tab: int = 0):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle("Connect a device over Wi-Fi")
        self.setMinimumWidth(520)
        self._busy = False
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(12)
        v.addWidget(label("Wireless debugging (Android 11 or newer)", "h2"))
        v.addWidget(label(STEPS, "muted", wrap=True))
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._pair_tab(), "Pair with code")
        self.tabs.addTab(self._connect_tab(), "Connect")
        self.tabs.addTab(self._discover_tab(), "Find on network")
        self.tabs.setCurrentIndex(start_tab)
        v.addWidget(self.tabs, 1)
        st = QHBoxLayout()
        self.spinner = Spinner(14)
        self.status = label("", "muted", wrap=True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        st.addWidget(self.spinner)
        st.addWidget(self.status, 1)
        v.addLayout(st)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Close", on_click=self.reject))
        v.addLayout(row)

    # -- tabs ------------------------------------------------------------------------------------------------
    def _pair_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(4, 14, 4, 4)
        f.setVerticalSpacing(10)
        f.addRow(label("Tap <b>Pair device with pairing code</b> on the phone and enter what it shows. "
                       "Pairing is needed once per computer.", "subtle", wrap=True))
        self.pair_addr = QLineEdit()
        self.pair_addr.setPlaceholderText("192.168.1.20:37099")
        self.pair_code = QLineEdit()
        self.pair_code.setPlaceholderText("6-digit code")
        self.pair_code.setMaxLength(7)
        self.pair_code.setEchoMode(QLineEdit.Password)
        self.connect_after = QLineEdit()
        self.connect_after.setPlaceholderText("Optional: IP address & Port from the main screen, e.g. 192.168.1.20:41235")
        f.addRow("Pairing IP address && port", self.pair_addr)
        f.addRow("Wi-Fi pairing code", self.pair_code)
        f.addRow("Then connect to", self.connect_after)
        self.btn_pair = button("Pair", "link", "primary", on_click=self.pair)
        f.addRow("", self.btn_pair)
        self.pair_code.returnPressed.connect(self.pair)
        return w

    def _connect_tab(self) -> QWidget:
        w = QWidget()
        f = QFormLayout(w)
        f.setContentsMargins(4, 14, 4, 4)
        f.setVerticalSpacing(10)
        f.addRow(label("Enter the <b>IP address & Port</b> shown on the Wireless debugging screen. "
                       "Devices switched with “adb tcpip” use port 5555.", "subtle", wrap=True))
        self.conn_addr = QLineEdit()
        self.conn_addr.setPlaceholderText("192.168.1.20:41235")
        f.addRow("IP address && port", self.conn_addr)
        self.btn_connect = button("Connect", "plug", "primary", on_click=self.connect_device)
        f.addRow("", self.btn_connect)
        self.conn_addr.returnPressed.connect(self.connect_device)
        return w

    def _discover_tab(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 14, 4, 4)
        v.addWidget(label("Devices advertising Wireless debugging on this network (mDNS). "
                          "Pairing entries appear while the phone's pairing dialog is open.", "subtle", wrap=True))
        self.found = QListWidget()
        self.found.itemDoubleClicked.connect(self._use_found)
        v.addWidget(self.found, 1)
        row = QHBoxLayout()
        row.addWidget(button("Scan", "search", on_click=self.scan))
        row.addStretch(1)
        row.addWidget(button("Use selected", "check", "primary", on_click=lambda: self._use_found(self.found.currentItem())))
        v.addLayout(row)
        return w

    # -- actions ---------------------------------------------------------------------------------------------
    def _set_busy(self, on: bool, text: str = "") -> None:
        self._busy = on
        self.spinner.start() if on else self.spinner.stop()
        for b in (self.btn_pair, self.btn_connect):
            b.setEnabled(not on)
        if text:
            self._say(text, "muted")

    def _say(self, text: str, role: str = "muted") -> None:
        self.status.setProperty("role", role)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)

    def pair(self) -> None:
        if self._busy:
            return
        try:
            host, port = split_address(self.pair_addr.text())
            code = validate_pair_code(self.pair_code.text())
            then = self.connect_after.text().strip()
            then_addr = split_address(then) if then else None
        except AppError as e:
            self._say(e.user_message, "danger")
            return
        if not self._network_ok(host) or (then_addr and not self._network_ok(then_addr[0])):
            return
        self._set_busy(True, f"Pairing with {host}:{port}…")
        devices = self.ctx.android.devices

        def work():
            msg = devices.pair(host, port, code)
            if then_addr:
                return msg, devices.connect(*then_addr)
            return msg, ""

        def done(result) -> None:
            msg, connected = result
            self._set_busy(False)
            self.pair_code.clear()
            self.ctx.log_activity("android", f"Paired with Android device at {host}:{port}")
            if connected:
                self._success(connected)
            else:
                self._say(f"✓ {msg}. Now enter the IP address & Port from the Wireless debugging screen.", "success")
                self.conn_addr.setText(f"{host}:")
                self.tabs.setCurrentIndex(1)
                self.conn_addr.setFocus()
                self.conn_addr.end(False)

        run_task(work, on_done=done, on_error=self._pair_failed, context=self)

    def connect_device(self, addr: str | None = None) -> None:
        if self._busy:
            return
        try:
            host, port = split_address(addr or self.conn_addr.text())
        except AppError as e:
            self._say(e.user_message, "danger")
            return
        if not self._network_ok(host):
            return
        self._set_busy(True, f"Connecting to {host}:{port}…")
        run_task(self.ctx.android.devices.connect, host, port, on_done=self._success, on_error=self._failed,
                 context=self)

    def _network_ok(self, host: str) -> bool:
        """Wireless debugging is meant for the local network. A public IP means ADB traffic would cross
        the internet; ask before doing that."""
        from app.android.adb import is_local_network
        from app.ui.components.widgets import confirm
        if is_local_network(host) is False:
            return confirm(self, "Public address",
                           f"<b>{host}</b> is not a local-network address. ADB over the internet exposes the "
                           "device to anyone who can reach that port. Connect only if you control the network "
                           "path (for example through a VPN).", "Connect anyway", danger=True)
        return True

    def _success(self, target: str) -> None:
        self._set_busy(False)
        self._say(f"✓ Connected to {target}", "success")
        self.ctx.log_activity("android", f"Connected Android device over Wi-Fi ({target})")
        self.connected.emit(target)

    def _failed(self, e: BaseException) -> None:
        self._set_busy(False)
        self._say(error_text(e), "danger")

    def _pair_failed(self, e: BaseException) -> None:
        self._failed(e)
        # the message never contains the pairing code; only the outcome
        self.ctx.notifications.notify("pairing_failed", error_text(e))

    def scan(self) -> None:
        self.found.clear()
        self._set_busy(True, "Scanning the network…")

        def done(services) -> None:
            self._set_busy(False)
            for s in services:
                text = f"{'Pairing' if s.kind == 'pairing' else 'Connect'}  ·  {s.address}  ·  {s.name}"
                it = QListWidgetItem(text)
                it.setData(Qt.UserRole, (s.kind, s.address))
                self.found.addItem(it)
            self._say(f"Found {len(services)} service(s)." if services else
                      "Nothing found. Make sure Wireless debugging is on; some networks block mDNS — "
                      "then type the address instead.", "muted")

        run_task(self.ctx.android.devices.mdns_services, on_done=done, on_error=self._failed, context=self)

    def _use_found(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        kind, addr = item.data(Qt.UserRole)
        if kind == "pairing":
            self.pair_addr.setText(addr)
            self.tabs.setCurrentIndex(0)
            self.pair_code.setFocus()
        else:
            self.conn_addr.setText(addr)
            self.tabs.setCurrentIndex(1)
            self.connect_device(addr)


__all__ = ["WirelessDialog", "AdbError"]
