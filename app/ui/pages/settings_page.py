"""Settings: appearance, OpenSSH, security, connections, monitoring, terminal, data."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
                               QLineEdit, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

import config
from app.core.openssh import INSTALL_GUIDANCE, TOOLS
from app.ui.components.widgets import PageHeader, button, confirm, label, show_error
from app.ui.pages.base import Page
from app.workers.managers import INTERVALS


def _form(box: QGroupBox) -> QFormLayout:
    f = QFormLayout(box)
    f.setVerticalSpacing(10)
    f.setHorizontalSpacing(18)
    return f


class SettingsPage(Page):
    key = "settings"
    title = "Settings"

    def __init__(self, shell):
        super().__init__(shell)
        self.root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("ScrollContent")
        v = QVBoxLayout(body)
        v.setContentsMargins(28, 24, 28, 24)
        v.setSpacing(16)
        scroll.setWidget(body)
        from PySide6.QtWidgets import QTabWidget

        from app.ui.components.ai_providers import AIProvidersPanel
        head = QWidget()
        hl = QVBoxLayout(head)
        hl.setContentsMargins(28, 24, 28, 0)
        hl.addWidget(PageHeader("Settings", "Preferences are stored in the local application database."))
        self.root.addWidget(head)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(scroll, "General")
        from app.ui.components.terminal_engine_settings import TerminalEngineSettings
        self.terminal_engine = TerminalEngineSettings(self.ctx, self.shell)
        self.tabs.addTab(self.terminal_engine, "Terminal")
        self.ai_panel = AIProvidersPanel(self.ctx)
        self.tabs.addTab(self.ai_panel, "AI Providers")
        from app.ui.components.tunnel_setup import TunnelSetupPanel
        self.tunnel_setup = TunnelSetupPanel(self.ctx, self.shell)
        self.tabs.addTab(self.tunnel_setup, "Internet Sharing")
        from app.ui.components.android.settings_panel import RemoteDevicesSettingsPanel
        self.remote_devices = RemoteDevicesSettingsPanel(self.ctx, self.shell)
        self.tabs.addTab(self.remote_devices, "Remote Devices")
        from app.ui.components.plugins.settings_panel import PluginsSettingsPanel
        self.plugins_panel = PluginsSettingsPanel(self.ctx, self.shell)
        self.tabs.addTab(self.plugins_panel, "Plugins")
        self.root.addWidget(self.tabs, 1)
        s = self.ctx.settings

        # appearance
        box = QGroupBox("Appearance")
        f = _form(box)
        self.theme = QComboBox()
        self.theme.addItem("Dark", "dark")
        self.theme.addItem("Light", "light")
        self.theme.setCurrentIndex(self.theme.findData(s.get("theme")))
        self.theme.currentIndexChanged.connect(lambda _i: self.shell.set_theme(self.theme.currentData()))
        f.addRow("Theme", self.theme)
        self.startup_intro = QCheckBox("Show intro animation when Termora starts")
        self.startup_intro.setChecked(bool(s.get("startup_intro")))
        self.startup_intro.toggled.connect(lambda enabled: self._set("startup_intro", enabled))
        f.addRow("", self.startup_intro)
        v.addWidget(box)

        # openssh
        box = QGroupBox("OpenSSH")
        f = _form(box)
        self.ssh_status = label("", wrap=True, selectable=True)
        f.addRow("Detected", self.ssh_status)
        row = QHBoxLayout()
        self.ssh_dir = QLineEdit(s.get("openssh_dir") or "")
        self.ssh_dir.setPlaceholderText("Automatic (C:\\Windows\\System32\\OpenSSH)")
        row.addWidget(self.ssh_dir, 1)
        row.addWidget(button("Browse…", on_click=self._browse_ssh))
        row.addWidget(button("Apply && re-detect", "refresh", on_click=self._redetect))
        f.addRow("Custom folder", row)
        self.tools = label("", "subtle", wrap=True)
        f.addRow("Tools", self.tools)
        v.addWidget(box)

        # security
        box = QGroupBox("Security")
        f = _form(box)
        self.strict = QComboBox()
        self.strict.addItem("Strict — verify every new host key manually (recommended)", "yes")
        self.strict.addItem("Accept new keys automatically, refuse changed keys", "accept-new")
        self.strict.setCurrentIndex(max(0, self.strict.findData(s.get("strict_host_key_checking"))))
        self.strict.currentIndexChanged.connect(self._strict_changed)
        f.addRow("Host key checking", self.strict)
        row = QHBoxLayout()
        self.kh = QLineEdit(s.get("known_hosts_file") or "")
        self.kh.setPlaceholderText(str(config.default_ssh_dir() / "known_hosts"))
        self.kh.editingFinished.connect(lambda: self._set("known_hosts_file", self.kh.text().strip()))
        row.addWidget(self.kh, 1)
        row.addWidget(button("Open", on_click=self._open_known_hosts))
        f.addRow("known_hosts file", row)
        f.addRow("", label("Passwords are stored only in Windows Credential Manager. Host keys are never accepted "
                           "silently in strict mode; changed host keys are always refused.", "subtle", wrap=True))
        v.addWidget(box)

        # connections & monitoring
        box = QGroupBox("Connections && monitoring")
        f = _form(box)
        self.timeout = self._spin("default_connect_timeout", 1, 300, " s")
        self.alive = self._spin("server_alive_interval", 0, 600, " s")
        self.mon_interval = QComboBox()
        for sec in INTERVALS:
            self.mon_interval.addItem(f"{sec} seconds", sec)
        self.mon_interval.setCurrentIndex(max(0, self.mon_interval.findData(s.get("monitor_interval"))))
        self.mon_interval.currentIndexChanged.connect(lambda _i: self._set("monitor_interval", self.mon_interval.currentData()))
        self.probe = self._spin("status_probe_interval", 15, 3600, " s")
        self.mon_ret = self._spin("monitoring_retention_days", 1, 365, " days")
        self.hist_ret = self._spin("history_retention_days", 1, 3650, " days")
        f.addRow("Default connect timeout", self.timeout)
        f.addRow("Default keep-alive interval", self.alive)
        f.addRow("Default monitoring interval", self.mon_interval)
        f.addRow("Status probe interval", self.probe)
        f.addRow("Keep monitoring data for", self.mon_ret)
        f.addRow("Keep history for", self.hist_ret)
        v.addWidget(box)

        # terminal
        box = QGroupBox("Terminal")
        f = _form(box)
        self.font = QComboBox()
        fixed = [fam for fam in QFontDatabase.families() if QFontDatabase.isFixedPitch(fam)]
        for fam in sorted(set(fixed + ["Cascadia Mono", "Consolas"])):
            if fam in QFontDatabase.families():
                self.font.addItem(fam)
        self.font.setCurrentText(s.get("terminal_font_family"))
        self.font.currentTextChanged.connect(lambda t: self._set("terminal_font_family", t, terminal=True))
        self.font_size = self._spin("terminal_font_size", 9, 32, " pt", terminal=True)
        self.scrollback = self._spin("terminal_scrollback", 100, 100000, " lines")
        self.copy_sel = QCheckBox("Copy text to clipboard when selected")
        self.copy_sel.setChecked(bool(s.get("terminal_copy_on_select")))
        self.copy_sel.toggled.connect(lambda b: self._set("terminal_copy_on_select", b, terminal=True))
        self.suggest = QCheckBox("Suggest commands while typing (remembers commands you run, per server)")
        self.suggest.setChecked(bool(s.get("terminal_suggestions")))
        self.suggest.toggled.connect(lambda b: self._set("terminal_suggestions", b, terminal=True))
        self.confirm_close = QCheckBox("Confirm before closing active sessions")
        self.confirm_close.setChecked(bool(s.get("confirm_on_close_sessions")))
        self.confirm_close.toggled.connect(lambda b: self._set("confirm_on_close_sessions", b))
        from app.terminal.profiles import available_local_profiles
        # The default shell lives with the engine choice in the Terminal tab (one control per setting).
        self.default_shell = self.terminal_engine.default_shell
        engine_link = label('Terminal engine and default shell: <a href="#terminal">Terminal tab</a>', "muted")
        engine_link.linkActivated.connect(lambda _h: self.show_terminal_engine())
        f.addRow("Engine", engine_link)
        from app.terminal.color_schemes import SCHEMES as _TERM_SCHEMES
        self.term_scheme = QComboBox()
        self.term_scheme.addItem("Auto (follows the app theme)", "auto")
        for sch in _TERM_SCHEMES.values():
            self.term_scheme.addItem(f"{sch.name}  ({'dark' if sch.dark else 'light'})", sch.id)
        self.term_scheme.setCurrentIndex(max(0, self.term_scheme.findData(s.get("terminal_color_scheme"))))
        self.term_scheme.currentIndexChanged.connect(
            lambda _i: self.shell.pages["terminal"].set_color_scheme(self.term_scheme.currentData()))
        self.ctx.bus.settings_changed.connect(self._sync_term_scheme)
        f.addRow("Colour theme", self.term_scheme)

        # Explorer integration: "termora" in the address bar / Win+R, and "Open in Termora"
        self.launcher_shell = QComboBox()
        for prof in available_local_profiles():
            self.launcher_shell.addItem(prof.title, prof.kind)
        self.launcher_shell.setCurrentIndex(max(0, self.launcher_shell.findData(s.get("launcher_shell"))))
        self.launcher_shell.currentIndexChanged.connect(
            lambda _i: self._set("launcher_shell", self.launcher_shell.currentData()))
        f.addRow("Shell opened from Explorer", self.launcher_shell)
        self.explorer_cmd = QCheckBox("Type “termora” in File Explorer's address bar or in Run (Win+R) to open a "
                                      "terminal in that folder")
        self.explorer_menu = QCheckBox("Add “Open in Termora” to the folder right-click menu")
        f.addRow("", self.explorer_cmd)
        f.addRow("", self.explorer_menu)
        self.explorer_note = label("", "subtle", wrap=True)
        f.addRow("", self.explorer_note)
        self._load_explorer_integration()
        self.explorer_cmd.toggled.connect(self._toggle_app_path)
        self.explorer_menu.toggled.connect(self._toggle_context_menu)
        import sys
        if sys.platform != "win32":            # File Explorer integration is Windows-only
            for w in (self.launcher_shell, self.explorer_cmd, self.explorer_menu, self.explorer_note):
                f.setRowVisible(w, False)
        f.addRow("Font", self.font)
        f.addRow("Font size", self.font_size)
        f.addRow("Scrollback", self.scrollback)
        f.addRow("", self.copy_sel)
        f.addRow("", self.suggest)
        row = QHBoxLayout()
        row.addWidget(button("Clear command history…", "trash", on_click=self._clear_command_history))
        row.addStretch(1)
        f.addRow("", row)
        f.addRow("", label("Commands are kept in the local database. Password prompts are never recorded, and "
                           "commands typed with a leading space are skipped.", "subtle", wrap=True))
        f.addRow("", self.confirm_close)
        v.addWidget(box)

        # data
        box = QGroupBox("Data && backup")
        f = _form(box)
        mode = "Portable mode (portable.flag found)" if config.is_portable() else "Per-user installation"
        f.addRow("Storage", label(f"{mode}\n{config.data_dir()}", wrap=True, selectable=True))
        row = QHBoxLayout()
        row.addWidget(button("Back up database…", "save", on_click=self.backup))
        row.addWidget(button("Restore…", "download", on_click=self.restore))
        row.addWidget(button("Open data folder", "folder", on_click=lambda: self._open(config.data_dir())))
        row.addWidget(button("Open logs", "file", on_click=lambda: self._open(config.log_dir())))
        row.addStretch(1)
        f.addRow("Database", row)
        f.addRow("", label("Backups contain server profiles, key registrations (paths and fingerprints only), history "
                           "and settings. Passwords and private keys are never included.", "subtle", wrap=True))
        v.addWidget(box)
        v.addStretch(1)
        self._refresh_ssh()

    # ------------------------------------------------------------------ helpers
    def show_internet_sharing(self) -> None:
        self.ctx.bus.navigate.emit(self.key)
        self.tabs.setCurrentWidget(self.tunnel_setup)
        self.tunnel_setup.check()

    def _spin(self, key: str, lo: int, hi: int, suffix: str, terminal: bool = False) -> QSpinBox:
        sp = QSpinBox()
        sp.setRange(lo, hi)
        sp.setSuffix(suffix)
        sp.setValue(int(self.ctx.settings.get(key)))
        sp.setFixedWidth(150)
        sp.valueChanged.connect(lambda val: self._set(key, val, terminal=terminal))
        return sp

    # -- Explorer integration ----------------------------------------------------------------------
    @staticmethod
    def _termora_exe() -> str | None:
        import sys
        return str(Path(sys.executable).resolve()) if config.IS_FROZEN else None

    def _load_explorer_integration(self) -> None:
        from app.core import shell_integration as si
        exe = self._termora_exe()
        try:
            app_path, menu = si.app_path_target(), si.context_menu_target()
        except OSError:
            app_path = menu = None
        same = (lambda target: bool(exe and target and Path(target).resolve() == Path(exe)))
        for box, target in ((self.explorer_cmd, app_path), (self.explorer_menu, menu)):
            box.blockSignals(True)
            box.setChecked(same(target) if exe else bool(target))
            box.setEnabled(exe is not None)
            box.blockSignals(False)
        if exe is None:
            self.explorer_note.setText("Available in the installed (or portable) Termora.exe. The installer turns "
                                       "both on; on Windows 11 the menu item is under “Show more options”.")
        else:
            self.explorer_note.setText("On Windows 11 the folder menu item is under “Show more options”. If Termora "
                                       "is already open, the terminal opens as a new tab there.")

    def _toggle_app_path(self, on: bool) -> None:
        from app.core import shell_integration as si
        exe = self._termora_exe()
        try:
            si.register_app_path(exe) if on and exe else si.unregister_app_path()
        except OSError as e:
            show_error(self, "Explorer integration", str(e))
        self._load_explorer_integration()

    def _toggle_context_menu(self, on: bool) -> None:
        from app.core import shell_integration as si
        exe = self._termora_exe()
        try:
            si.register_context_menu(exe) if on and exe else si.unregister_context_menu()
        except OSError as e:
            show_error(self, "Explorer integration", str(e))
        self._load_explorer_integration()

    def _sync_term_scheme(self, key: str) -> None:
        if key == "terminal_color_scheme":
            i = self.term_scheme.findData(self.ctx.settings.get("terminal_color_scheme"))
            if i >= 0 and i != self.term_scheme.currentIndex():
                self.term_scheme.blockSignals(True)
                self.term_scheme.setCurrentIndex(i)
                self.term_scheme.blockSignals(False)

    def show_terminal_engine(self) -> None:
        self.tabs.setCurrentWidget(self.terminal_engine)

    def show_plugins(self, plugin_id: str | None = None) -> None:
        self.tabs.setCurrentWidget(self.plugins_panel)
        self.plugins_panel.reload(plugin_id)

    def show_remote_devices(self) -> None:
        self.tabs.setCurrentWidget(self.remote_devices)
        self.remote_devices.check()

    def _set(self, key: str, value, terminal: bool = False) -> None:
        self.ctx.settings.set(key, value)
        self.ctx.bus.settings_changed.emit(key)
        if terminal:
            self.shell.pages["terminal"].apply_terminal_settings()

    def _clear_command_history(self) -> None:
        n = self.ctx.command_history.count()
        if not n:
            self.toast("Command history is already empty.", "info")
            return
        if confirm(self, "Clear command history", f"Delete all <b>{n}</b> remembered terminal commands?",
                   "Clear", danger=True):
            self.ctx.command_history.clear()
            self.toast("Command history cleared.", "success")

    def _strict_changed(self) -> None:
        val = self.strict.currentData()
        if val == "accept-new" and not confirm(
                self, "Reduce host key verification?",
                "New servers will be trusted automatically on first connection (trust-on-first-use). "
                "Changed keys are still refused.", "Accept new keys", danger=True):
            self.strict.blockSignals(True)
            self.strict.setCurrentIndex(self.strict.findData("yes"))
            self.strict.blockSignals(False)
            return
        self._set("strict_host_key_checking", val)
        self.ctx.log_activity("security", f"Host key checking set to '{val}'", "warning" if val != "yes" else "info")

    def _refresh_ssh(self) -> None:
        o = self.ctx.openssh
        if o.available:
            self.ssh_status.setText(f"✔ {o.version} in {o.directory}")
        else:
            self.ssh_status.setText("✖ OpenSSH Client not found.\n\n" + INSTALL_GUIDANCE)
        self.tools.setText("   ".join(f"{'✔' if t in o.tools else '✖'} {t}.exe" for t in TOOLS))

    def _browse_ssh(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Select OpenSSH folder", self.ssh_dir.text() or "C:\\")
        if d:
            self.ssh_dir.setText(d)

    def _redetect(self) -> None:
        path = self.ssh_dir.text().strip()
        if path and not (Path(path) / "ssh.exe").is_file():
            show_error(self, "OpenSSH not found", f"ssh.exe was not found in {path}")
            return
        self.ctx.settings.set("openssh_dir", path)
        o = self.ctx.redetect_openssh()
        self._refresh_ssh()
        self.ctx.log_activity("settings", f"OpenSSH detection: {o.version or 'not found'} in {o.directory}")
        self.shell.update_status_bar()
        self.toast("OpenSSH re-detected" if o.available else "OpenSSH not found", "success" if o.available else "error")

    def _open_known_hosts(self) -> None:
        p = self.ctx.host_keys.known_hosts_path()
        if p.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p.parent)))
        else:
            self.toast(f"{p} does not exist yet", "info")

    def _open(self, path: Path) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def backup(self) -> None:
        default = config.backup_dir() / f"termora_{datetime.now():%Y%m%d_%H%M%S}.db"
        path, _ = QFileDialog.getSaveFileName(self, "Back up database", str(default), "SQLite database (*.db)")
        if not path:
            return
        try:
            self.ctx.db.backup(path)
        except Exception as e:  # noqa: BLE001
            show_error(self, "Backup failed", e)
            return
        self.ctx.log_activity("settings", f"Database backed up to {path}")
        self.toast("Backup created", "success")

    def restore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Restore database", str(config.backup_dir()), "SQLite database (*.db)")
        if not path:
            return
        if not confirm(self, "Restore backup", "Replace all current servers, keys, history and settings with the backup?",
                       "Restore", danger=True,
                       detail="A safety copy of the current database is created first. Open sessions are not affected."):
            return
        try:
            self.ctx.db.restore(path)
            self.ctx.settings.reload()
        except Exception as e:  # noqa: BLE001
            show_error(self, "Restore failed", e)
            return
        self.ctx.log_activity("settings", f"Database restored from {path}", "warning")
        for sig in (self.ctx.bus.servers_changed, self.ctx.bus.keys_changed, self.ctx.bus.history_changed):
            sig.emit()
        self.toast("Backup restored", "success")


