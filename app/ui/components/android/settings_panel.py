"""Settings → Remote Devices: ADB / scrcpy paths (validated), installation, behaviour, files, logcat, screen."""
from __future__ import annotations

import subprocess
import sys

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLineEdit,
                               QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from app.android.tools import check_tools, validate_executable
from app.core.errors import AppError
from app.ui.components.widgets import button, confirm, label
from app.workers.tasks import run_task

WINGET_IDS = {"adb": "Google.PlatformTools", "scrcpy": "Genymobile.scrcpy"}
USB_DRIVER_URL = "https://developer.android.com/studio/run/oem-usb"
WIRELESS_HELP_URL = "https://developer.android.com/tools/adb#connect-to-a-device-over-wi-fi"


def compatibility_warning(name: str, version: str) -> str:
    """Features that need a newer tool version ("" when the version is fine or unknown)."""
    from app.android.scrcpy import parse_version
    v = parse_version(version)
    if not v:
        return ""
    if name == "adb":
        if v < (30, 0):
            return "Platform Tools 30 or newer is needed for Wireless debugging pairing. Update with winget."
        if v < (31, 0):
            return "Platform Tools 31 or newer is needed for “Find on network” (mDNS)."
    if name == "scrcpy" and v < (2, 0):
        return "scrcpy 2.0 or newer is needed for audio forwarding; some options are unavailable. Update with winget."
    return ""


def _form(box: QGroupBox) -> QFormLayout:
    f = QFormLayout(box)
    f.setVerticalSpacing(10)
    f.setHorizontalSpacing(18)
    return f


class RemoteDevicesSettingsPanel(QWidget):
    def __init__(self, ctx, shell, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.shell = shell
        s = ctx.settings
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("ScrollContent")
        v = QVBoxLayout(body)
        v.setContentsMargins(28, 20, 28, 24)
        v.setSpacing(16)
        scroll.setWidget(body)
        outer.addWidget(scroll)

        # -- tools ----------------------------------------------------------------------------------------------
        box = QGroupBox("Android tools")
        f = _form(box)
        self.adb_status = label("Checking…", wrap=True, selectable=True)
        self.scrcpy_status = label("Checking…", wrap=True, selectable=True)
        self.adb_path = QLineEdit(s.get("adb_path") or "")
        self.adb_path.setPlaceholderText("Automatic (PATH, Android SDK, winget, Termora tools folder)")
        self.scrcpy_path = QLineEdit(s.get("scrcpy_path") or "")
        self.scrcpy_path.setPlaceholderText("Automatic")
        for name, edit, status in (("adb", self.adb_path, self.adb_status), ("scrcpy", self.scrcpy_path,
                                                                               self.scrcpy_status)):
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(button("Browse…", on_click=lambda n=name, e=edit: self._browse(n, e)))
            row.addWidget(button("Auto", "refresh", "ghost", "Clear the custom path and auto-detect",
                                 lambda n=name, e=edit: self._auto(n, e)))
            edit.editingFinished.connect(lambda n=name, e=edit: self._apply_path(n, e))
            f.addRow(f"{'ADB' if name == 'adb' else 'scrcpy'} executable", row)
            f.addRow("", status)
        row = QHBoxLayout()
        self.btn_install = button("Install / update with winget", "download", "primary",
                                  "Install Android Platform Tools and scrcpy with Windows Package Manager",
                                  self._install)
        row.addWidget(self.btn_install)
        row.addWidget(button("Re-check", "refresh", on_click=self.check))
        row.addStretch(1)
        f.addRow("", row)
        f.addRow("", label("ADB (Google Platform Tools) talks to the phone; scrcpy shows and controls its screen. "
                           "Both are free, official open-source tools. Installation opens a console window "
                           "running winget; nothing is installed without it.", "subtle", wrap=True))
        v.addWidget(box)

        # -- connecting -----------------------------------------------------------------------------------------
        box = QGroupBox("Connecting devices")
        f = _form(box)
        self.auto_detect = self._check("adb_auto_detect", "Watch for USB and Wi-Fi devices while Termora runs")
        self.auto_reconnect = self._check("adb_auto_reconnect", "Reconnect remembered Wi-Fi devices automatically")
        self.default_conn = QComboBox()
        self.default_conn.addItem("USB first", "usb")
        self.default_conn.addItem("Wi-Fi first", "wifi")
        self.default_conn.setCurrentIndex(max(0, self.default_conn.findData(s.get("adb_default_connection"))))
        self.default_conn.currentIndexChanged.connect(
            lambda _i: self._set("adb_default_connection", self.default_conn.currentData()))
        f.addRow("", self.auto_detect)
        f.addRow("", self.auto_reconnect)
        f.addRow("Preferred connection", self.default_conn)
        f.addRow("Scan interval", self._spin("adb_poll_seconds", 1, 30, " s"))
        sock = self._check("adb_use_server_socket", "Talk to the ADB server directly (faster, no adb.exe per scan)")
        sock.toggled.connect(lambda _on: self.shell.pages["devices"].reload_tools()
                             if "devices" in self.shell.pages else None)
        f.addRow("", sock)
        f.addRow("Refresh battery && storage every", self._spin("adb_info_refresh_seconds", 10, 3600, " s"))
        guide = QHBoxLayout()
        guide.addWidget(button("USB driver guide", "link", "ghost",
                               on_click=lambda: QDesktopServices.openUrl(QUrl(USB_DRIVER_URL))))
        guide.addWidget(button("Wireless debugging guide", "link", "ghost",
                               on_click=lambda: QDesktopServices.openUrl(QUrl(WIRELESS_HELP_URL))))
        guide.addStretch(1)
        f.addRow("", label("USB: enable Developer options (tap Build number 7 times), turn on USB debugging, "
                           "plug in the cable and accept “Allow USB debugging?”. Google Pixel and most phones "
                           "work with the built-in Windows driver; Samsung, Xiaomi and others may need "
                           "their OEM USB driver.", "subtle", wrap=True))
        f.addRow("", guide)
        v.addWidget(box)

        # -- files ----------------------------------------------------------------------------------------------
        box = QGroupBox("File transfer")
        f = _form(box)
        self.start_dir = QLineEdit(s.get("adb_remote_start_dir") or "/sdcard")
        self.start_dir.editingFinished.connect(self._apply_start_dir)
        f.addRow("Open device folder", self.start_dir)
        row = QHBoxLayout()
        self.dl_dir = QLineEdit(s.get("adb_download_dir") or "")
        self.dl_dir.setPlaceholderText("Downloads\\Termora Devices")
        self.dl_dir.editingFinished.connect(self._apply_dl_dir)
        row.addWidget(self.dl_dir, 1)
        row.addWidget(button("Browse…", on_click=self._browse_dl))
        f.addRow("Download to", row)
        f.addRow("", self._check("adb_confirm_overwrite", "Ask what to do when a file already exists "
                                                          "(replace, keep both, skip)"))
        f.addRow("Simultaneous transfers per device", self._spin("adb_transfer_concurrency", 1, 4, ""))
        f.addRow("Keep transfer history for", self._spin("adb_transfer_retention_days", 1, 3650, " days"))
        v.addWidget(box)

        # -- logcat ---------------------------------------------------------------------------------------------
        box = QGroupBox("Logcat")
        f = _form(box)
        f.addRow("Lines kept in the viewer", self._spin("adb_logcat_max_lines", 1000, 200000, "", step=1000))
        f.addRow("Recent lines loaded at start", self._spin("adb_logcat_tail", 0, 10000, "", step=100))
        v.addWidget(box)

        # -- screen ---------------------------------------------------------------------------------------------
        box = QGroupBox("Remote screen (scrcpy)")
        f = _form(box)
        f.addRow("", self._check("scrcpy_audio", "Forward audio (Android 11+)"))
        f.addRow("", self._check("scrcpy_stay_awake", "Keep the device awake while mirroring"))
        f.addRow("", self._check("scrcpy_turn_screen_off", "Turn the phone's screen off while mirroring"))
        f.addRow("", self._check("scrcpy_show_touches", "Show touches on the device"))
        f.addRow("", self._check("scrcpy_always_on_top", "Keep the screen window on top"))
        f.addRow("", self._check("scrcpy_tile_windows", "Place several screen windows side by side"))
        f.addRow("", self._check("scrcpy_side_toolbar", "Show the control toolbar next to the screen window "
                                                        "(Home, Back, Recent, volume, screenshot…)"))
        rec = self._check("scrcpy_auto_recover", "Reopen the screen when a disconnected device comes back (2 min)")
        rec.toggled.connect(lambda on: setattr(self.shell.pages["devices"].scrcpy, "recovery_enabled", bool(on))
                            if "devices" in self.shell.pages else None)
        f.addRow("", rec)
        size = QComboBox()
        for text, val in (("Native resolution", 0), ("1920 px", 1920), ("1600 px", 1600), ("1280 px", 1280),
                          ("1024 px", 1024), ("800 px", 800)):
            size.addItem(text, val)
        size.setCurrentIndex(max(0, size.findData(int(s.get("scrcpy_max_size") or 0))))
        size.currentIndexChanged.connect(lambda _i: self._set("scrcpy_max_size", size.currentData()))
        f.addRow("Maximum size", size)
        f.addRow("Video bit rate", self._spin("scrcpy_bitrate_mbps", 1, 64, " Mbit/s"))
        fps = self._spin("scrcpy_max_fps", 0, 240, " fps")
        fps.setSpecialValueText("Unlimited")
        f.addRow("Frame rate limit", fps)
        f.addRow("", label("In the screen window: Alt+F fullscreen, Alt+←/→ rotate, Alt+H home, Alt+B back, "
                           "Ctrl+C/Ctrl+V share the clipboard.", "subtle", wrap=True))
        v.addWidget(box)
        v.addStretch(1)
        self.check()

    # -- helpers --------------------------------------------------------------------------------------------
    def _set(self, key: str, value) -> None:
        self.ctx.settings.set(key, value)
        self.ctx.bus.settings_changed.emit(key)
        if key in ("adb_auto_detect", "adb_poll_seconds"):
            page = self.shell.pages.get("devices")
            if page is not None:
                if self.ctx.settings.get("adb_auto_detect"):
                    page.monitor.stop()
                    page.monitor.start()
                elif not page.isVisible():
                    page.monitor.stop()

    def _check(self, key: str, text: str) -> QCheckBox:
        c = QCheckBox(text)
        c.setChecked(bool(self.ctx.settings.get(key)))
        c.toggled.connect(lambda on, k=key: self._set(k, bool(on)))
        return c

    def _spin(self, key: str, lo: int, hi: int, suffix: str, step: int = 1) -> QSpinBox:
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setSingleStep(step)
        sp.setSuffix(suffix)
        sp.setValue(int(self.ctx.settings.get(key) or lo))
        sp.valueChanged.connect(lambda val, k=key: self._set(k, int(val)))
        return sp

    def _browse(self, name: str, edit: QLineEdit) -> None:
        pattern = f"{name}.exe (adb.exe)" if name == "adb" else "scrcpy.exe (scrcpy.exe)"
        path, _ = QFileDialog.getOpenFileName(self, f"Choose {name}", "", pattern if sys.platform == "win32" else "")
        if path:
            edit.setText(path)
            self._apply_path(name, edit)

    def _auto(self, name: str, edit: QLineEdit) -> None:
        edit.clear()
        self._apply_path(name, edit)

    def _apply_path(self, name: str, edit: QLineEdit) -> None:
        key = f"{name}_path"
        text = edit.text().strip().strip('"')
        status = self.adb_status if name == "adb" else self.scrcpy_status
        if text:
            try:
                text = validate_executable(text, name)
            except AppError as e:
                status.setProperty("role", "danger")
                status.setText(e.user_message)
                status.style().unpolish(status)
                status.style().polish(status)
                return
        if text == (self.ctx.settings.get(key) or ""):
            return
        self._set(key, text)
        if name == "adb":
            page = self.shell.pages.get("devices")
            if page is not None:
                page.reload_tools()
        self.check()

    def _apply_start_dir(self) -> None:
        from app.android.adb import validate_remote_path
        try:
            self._set("adb_remote_start_dir", validate_remote_path(self.start_dir.text() or "/sdcard"))
        except AppError as e:
            self.start_dir.setText(self.ctx.settings.get("adb_remote_start_dir") or "/sdcard")
            self.ctx.bus.toast.emit(e.user_message, "error")

    def _apply_dl_dir(self) -> None:
        from pathlib import Path
        text = self.dl_dir.text().strip()
        if text and not Path(text).is_dir():
            self.ctx.bus.toast.emit(f"{text} is not a folder.", "error")
            self.dl_dir.setText(self.ctx.settings.get("adb_download_dir") or "")
            return
        self._set("adb_download_dir", text)

    def _browse_dl(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Download folder", self.dl_dir.text())
        if path:
            self.dl_dir.setText(path)
            self._apply_dl_dir()

    def check(self) -> None:
        s = self.ctx.settings

        def done(result) -> None:
            adb, scr = result
            for st, lab, what in ((adb, self.adb_status, "Device management, files, apps, shell and logcat"),
                                  (scr, self.scrcpy_status, "Live screen and control")):
                if st.available:
                    warn = compatibility_warning(st.name, st.version)
                    lab.setProperty("role", "warning" if warn else "success")
                    lab.setText(f"{'⚠' if warn else '✓'} {st.name} {st.version} — {st.path}" + (f"<br>{warn}" if warn
                                                                                                 else ""))
                elif st.error:
                    lab.setProperty("role", "danger")
                    lab.setText(st.error)
                else:
                    lab.setProperty("role", "warning")
                    lab.setText(f"Not installed. Needed for: {what}.")
                lab.style().unpolish(lab)
                lab.style().polish(lab)
            self.btn_install.setText("Install / update with winget" if adb.available and scr.available
                                     else "Install missing tools with winget")

        run_task(check_tools, s.get("adb_path") or "", s.get("scrcpy_path") or "", on_done=done,
                 on_error=lambda e: self.adb_status.setText(str(e)), context=self)

    def _install(self) -> None:
        if sys.platform != "win32":
            self.ctx.bus.toast.emit("Install adb and scrcpy with your package manager (e.g. apt install adb scrcpy).",
                                    "info")
            return
        if not confirm(self, "Install Android tools",
                       "Open a console window that runs Windows Package Manager (winget) to install or update:"
                       "<br>• Google Android SDK Platform Tools (adb)<br>• scrcpy (Genymobile)<br><br>"
                       "winget shows the package sources and asks for confirmation where needed. "
                       "Click “Re-check” here when it has finished.", "Open installer"):
            return
        cmds = "; ".join(
            f"Write-Host 'Installing {pid}…' -ForegroundColor Cyan; "
            f"winget install --id {pid} -e --accept-source-agreements; "
            f"if ($LASTEXITCODE -ne 0) {{ winget upgrade --id {pid} -e --accept-source-agreements }}"
            for pid in WINGET_IDS.values())
        script = (f"{cmds}; Write-Host ''; Write-Host 'Done. Return to Termora and click Re-check.' "
                  f"-ForegroundColor Green")
        try:
            subprocess.Popen(["powershell.exe", "-NoProfile", "-NoExit", "-Command", script],
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except OSError as e:
            self.ctx.bus.toast.emit(f"Could not start PowerShell: {e}", "error")
            return
        self.ctx.log_activity("android", "Started winget installation of Android Platform Tools and scrcpy")
