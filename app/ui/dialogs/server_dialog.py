"""Add / edit server profile dialog."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QSpinBox,
                               QTabWidget, QVBoxLayout, QWidget)

from app.core.context import AppContext
from app.core.errors import ValidationError
from app.models.models import AuthMethod, Server
from app.security.validation import (parse_extra_options, validate_host, validate_name, validate_port,
                                     validate_username)
from app.ui.components.widgets import IconLabel, button, hbox, label
from app.ui.themes import theme


class ServerDialog(QDialog):
    def __init__(self, ctx: AppContext, server: Server | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.original = server
        self.password: str | None = None
        self.clear_password = False
        self.setWindowTitle("Edit Server" if server else "Add Server")
        self.setMinimumSize(560, 600)
        self._build()
        if server:
            self._load(server)
        else:
            self.port.setValue(22)
            self.timeout.setValue(int(ctx.settings.get("default_connect_timeout")))
            self.keepalive.setValue(int(ctx.settings.get("server_alive_interval")))
        self._auth_changed()

    # -- layout -------------------------------------------------------------------------------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(14)
        head = QHBoxLayout()
        head.addWidget(IconLabel("server", "accent", 22))
        t = label("Edit server" if self.original else "New server", "h2")
        head.addWidget(t)
        head.addStretch(1)
        root.addLayout(head)

        tabs = QTabWidget()
        root.addWidget(tabs, 1)

        # General
        gen = QWidget()
        f = QFormLayout(gen)
        f.setContentsMargins(14, 16, 14, 14)
        f.setVerticalSpacing(10)
        f.setHorizontalSpacing(14)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.name = QLineEdit(placeholderText="e.g. Production Web 01")
        self.group = QComboBox()
        self.group.setEditable(True)
        groups = self.ctx.servers.groups() or ["Default"]
        self.group.addItems(groups if "Default" in groups else ["Default", *groups])
        self.host = QLineEdit(placeholderText="hostname, IP address or ~/.ssh/config alias")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setFixedWidth(110)
        self.username = QLineEdit(placeholderText="e.g. ubuntu")
        hp = QHBoxLayout()
        hp.setSpacing(8)
        hp.addWidget(self.host, 1)
        hp.addWidget(QLabel("Port"))
        hp.addWidget(self.port)
        self.favorite = QCheckBox("Show in dashboard quick connect")
        self.description = QPlainTextEdit()
        self.description.setPlaceholderText("Optional notes")
        self.description.setFixedHeight(70)
        f.addRow("Name", self.name)
        f.addRow("Group", self.group)
        f.addRow("Host", hp)
        f.addRow("Username", self.username)
        f.addRow("", self.favorite)
        f.addRow("Description", self.description)
        tabs.addTab(gen, "General")

        # Authentication
        auth = QWidget()
        a = QFormLayout(auth)
        a.setContentsMargins(14, 16, 14, 14)
        a.setVerticalSpacing(10)
        a.setHorizontalSpacing(14)
        a.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.auth = QComboBox()
        for m in AuthMethod:
            self.auth.addItem(m.label, m.value)
        self.auth.currentIndexChanged.connect(self._auth_changed)
        a.addRow("Method", self.auth)

        self.key_row = QWidget()
        kr = QHBoxLayout(self.key_row)
        kr.setContentsMargins(0, 0, 0, 0)
        self.key_combo = QComboBox()
        self.key_combo.setMinimumWidth(260)
        self._fill_keys()
        browse = button("Browse…", on_click=self._browse_key)
        kr.addWidget(self.key_combo, 1)
        kr.addWidget(browse)
        a.addRow("Private key", self.key_row)

        self.pw_row = QWidget()
        pr = QVBoxLayout(self.pw_row)
        pr.setContentsMargins(0, 0, 0, 0)
        pr.setSpacing(6)
        self.pw = QLineEdit()
        self.pw.setEchoMode(QLineEdit.Password)
        self.pw_state = label("", "subtle", wrap=True)
        self.pw_clear = QCheckBox("Remove saved password")
        pr.addWidget(self.pw)
        pr.addWidget(self.pw_state)
        pr.addWidget(self.pw_clear)
        a.addRow("Password", self.pw_row)

        self.auth_hint = label("", "muted", wrap=True)
        a.addRow("", self.auth_hint)
        tabs.addTab(auth, "Authentication")

        # Advanced
        adv = QWidget()
        v = QFormLayout(adv)
        v.setContentsMargins(14, 16, 14, 14)
        v.setVerticalSpacing(10)
        v.setHorizontalSpacing(14)
        v.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 300)
        self.timeout.setSuffix(" s")
        self.keepalive = QSpinBox()
        self.keepalive.setRange(0, 600)
        self.keepalive.setSuffix(" s")
        self.keepalive.setSpecialValueText("Disabled")
        self.extra = QPlainTextEdit()
        self.extra.setPlaceholderText("One OpenSSH option per line, e.g.\nCompression=yes\nProxyJump=bastion.example.com")
        self.extra.setStyleSheet("font-family: 'Cascadia Mono', Consolas, monospace;")
        v.addRow("Connect timeout", self.timeout)
        v.addRow("Keep-alive interval", self.keepalive)
        v.addRow("Custom SSH options", self.extra)
        v.addRow("", label("Options that run local commands (ProxyCommand, LocalCommand…) or disable "
                           "host-key verification are blocked for security.", "subtle", wrap=True))
        tabs.addTab(adv, "Advanced")

        self.error = label("", wrap=True)
        self.error.setStyleSheet(f"color: {theme.current().danger}; font-weight: 600;")
        self.error.hide()
        root.addWidget(self.error)
        cancel = button("Cancel", on_click=self.reject)
        save = button("Save server", "save", "primary", on_click=self._accept)
        save.setDefault(True)
        root.addLayout(hbox(None, cancel, save))

    def _fill_keys(self, select_path: str | None = None) -> None:
        self.key_combo.clear()
        self.key_combo.addItem("— select a key —", None)
        for k in self.ctx.keys.list():
            self.key_combo.addItem(f"{k.name}  ·  {k.key_type}  ·  {k.fingerprint[:20]}…", (k.id, k.private_key_path))
        if select_path:
            self._select_key_path(select_path)

    def _select_key_path(self, path: str) -> None:
        for i in range(self.key_combo.count()):
            d = self.key_combo.itemData(i)
            if d and Path(d[1]).resolve() == Path(path).resolve():
                self.key_combo.setCurrentIndex(i)
                return
        self.key_combo.addItem(f"{Path(path).name}  ·  {path}", (None, path))
        self.key_combo.setCurrentIndex(self.key_combo.count() - 1)

    def _browse_key(self) -> None:
        start = str(Path.home() / ".ssh")
        path, _ = QFileDialog.getOpenFileName(self, "Select private key", start, "All files (*)")
        if path:
            self._select_key_path(path)

    def _auth_changed(self) -> None:
        m = AuthMethod(self.auth.currentData())
        self.key_row.setVisible(m is AuthMethod.KEY)
        self.pw_row.setVisible(m is AuthMethod.PASSWORD)
        has = bool(self.original and self.original.id and self.ctx.credentials.has_password(self.original.id))
        self.pw.setPlaceholderText("Leave empty to keep the saved password" if has else "Stored securely in Windows Credential Manager")
        self.pw_state.setText("A password is saved in Windows Credential Manager." if has else
                              "Without a saved password you will be prompted in the terminal; SFTP, monitoring and tests need a saved password.")
        self.pw_clear.setVisible(has)
        hints = {
            AuthMethod.KEY: "Authenticates with the selected private key (IdentitiesOnly). Passphrase-protected keys work best loaded into ssh-agent.",
            AuthMethod.AGENT: "Uses keys loaded in the Windows OpenSSH Authentication Agent (ssh-agent) and your default ~/.ssh identities.",
            AuthMethod.PASSWORD: "Password authentication. The password is never written to disk by Termora.",
        }
        self.auth_hint.setText(hints[m])

    def _load(self, s: Server) -> None:
        self.name.setText(s.name)
        self.group.setCurrentText(s.group_name)
        self.host.setText(s.host)
        self.port.setValue(s.port)
        self.username.setText(s.username)
        self.favorite.setChecked(s.favorite)
        self.description.setPlainText(s.description)
        self.auth.setCurrentIndex(self.auth.findData(s.auth_method.value))
        if s.private_key_path:
            self._select_key_path(s.private_key_path)
        self.timeout.setValue(s.connect_timeout)
        self.keepalive.setValue(s.keepalive_interval)
        self.extra.setPlainText(s.extra_options)

    # -- result --------------------------------------------------------------------------------------
    def _accept(self) -> None:
        try:
            server = self.result_server()
        except ValidationError as e:
            self.error.setText(e.user_message)
            self.error.show()
            return
        existing = self.ctx.servers.get_by_name(server.name)
        if existing and (not self.original or existing.id != self.original.id):
            self.error.setText("A server with this name already exists.")
            self.error.show()
            return
        self.server = server
        self.accept()

    def result_server(self) -> Server:
        name = validate_name(self.name.text(), "Server name")
        host = validate_host(self.host.text())
        user = validate_username(self.username.text())
        port = validate_port(self.port.value())
        group = validate_name(self.group.currentText() or "Default", "Group", 60)
        method = AuthMethod(self.auth.currentData())
        extra = self.extra.toPlainText().strip()
        parse_extra_options(extra)
        key_id, key_path = None, ""
        if method is AuthMethod.KEY:
            data = self.key_combo.currentData()
            if not data:
                raise ValidationError("Select a private key for key authentication.")
            key_id, key_path = data
            if not Path(key_path).is_file():
                raise ValidationError(f"Private key file not found: {key_path}")
        pw = self.pw.text()
        self.password = pw if method is AuthMethod.PASSWORD and pw else None
        self.clear_password = method is not AuthMethod.PASSWORD or self.pw_clear.isChecked()
        base = self.original
        return Server(
            id=base.id if base else None, name=name, host=host, port=port, username=user,
            auth_method=method, key_id=key_id, private_key_path=key_path, group_name=group,
            description=self.description.toPlainText().strip(), extra_options=extra,
            connect_timeout=self.timeout.value(), keepalive_interval=self.keepalive.value(),
            favorite=self.favorite.isChecked(), created_at=base.created_at if base else "",
            last_connected_at=base.last_connected_at if base else None)


