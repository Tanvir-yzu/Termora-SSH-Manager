"""“Set up key login” — one click from password login to SSH key login for a server."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QGridLayout, QLineEdit, QRadioButton,
                               QVBoxLayout, QWidget)

from app.models.models import AuthMethod, Server
from app.services.key_login import STEPS, KeyLoginResult, KeyLoginService
from app.ui.components.widgets import Card, IconLabel, Spinner, button, error_text, hbox, label
from app.workers.tasks import run_task

STEP_TITLES = {
    "key": "Key on this PC",
    "install": "Add the public key to the server",
    "test": "Sign in with the key",
    "switch": "Switch the server to key login",
}
STATE_ICONS = {"pending": ("clock", "muted"), "running": ("refresh", "accent"), "done": ("check", "success"),
               "failed": ("alert", "danger")}


class KeyLoginDialog(QDialog):
    def __init__(self, ctx, server: Server, parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.server = server
        self.result_info: KeyLoginResult | None = None
        self.service = KeyLoginService(ctx.ssh, ctx.key_service, ctx.keys, ctx.servers, ctx.credentials)
        self._temp_password = False
        self.setWindowTitle("Set up key login")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)

        head = hbox(spacing=12)
        head.addWidget(IconLabel("key", "accent", 26), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(4)
        col.addWidget(label("Set up key login", "h2"))
        self.subtitle = label(f"<b>{server.name}</b> · {server.target} · now signs in with "
                              f"{AuthMethod(server.auth_method).label.lower()}", "muted", wrap=True)
        col.addWidget(self.subtitle)
        head.addLayout(col, 1)
        lay.addLayout(head)
        lay.addWidget(label(
            "Termora signs in once with the current login, adds your <b>public</b> key to "
            "<code>~/.ssh/authorized_keys</code> on the server, and checks that the key works before it changes "
            "this server. The private key never leaves this PC.", wrap=True))

        # -- options
        self.options = Card(flat=True, margins=12, spacing=8)
        self.rb_new = QRadioButton("Create a new Ed25519 key (recommended)")
        self.rb_existing = QRadioButton("Use an existing key:")
        group = QButtonGroup(self)
        group.addButton(self.rb_new)
        group.addButton(self.rb_existing)
        self.key_combo = QComboBox()
        for k in self.service.usable_keys():
            self.key_combo.addItem(f"{k.name}  ·  {k.key_type}  ·  {k.fingerprint[:24]}…", k.id)
            if server.key_id == k.id:
                self.key_combo.setCurrentIndex(self.key_combo.count() - 1)
        has_keys = self.key_combo.count() > 0
        self.rb_existing.setVisible(has_keys)
        self.key_combo.setVisible(has_keys)
        self.key_combo.setEnabled(False)
        self.rb_existing.toggled.connect(self.key_combo.setEnabled)
        self.rb_new.setChecked(True)
        self.options.lay.addWidget(self.rb_new)
        self.options.lay.addLayout(hbox(self.rb_existing, self.key_combo, spacing=8))
        if not has_keys:
            self.options.lay.addWidget(label("No saved key without a passphrase is available; keys with a "
                                             "passphrase work through the SSH agent instead.", "subtle", wrap=True))

        method = AuthMethod(server.auth_method)
        saved_pw = server.id is not None and ctx.credentials.has_password(server.id)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("Server password, used once for this setup and then forgotten")
        self.password.setVisible(method is AuthMethod.PASSWORD and not saved_pw)
        self.options.lay.addWidget(self.password)
        self.remove_pw = QCheckBox("Delete the saved password after key login works")
        self.remove_pw.setChecked(True)
        self.remove_pw.setVisible(saved_pw)
        self.options.lay.addWidget(self.remove_pw)
        lay.addWidget(self.options)

        # -- progress
        self.steps_card = Card(flat=True, margins=12, spacing=6)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        self._step_widgets: dict[str, tuple[IconLabel, QWidget]] = {}
        for i, step in enumerate(STEPS):
            icon = IconLabel("clock", "muted", 16)
            title = label(STEP_TITLES[step])
            msg = label("", "subtle", wrap=True, selectable=True)
            grid.addWidget(icon, i * 2, 0, Qt.AlignTop)
            grid.addWidget(title, i * 2, 1)
            grid.addWidget(msg, i * 2 + 1, 1)
            self._step_widgets[step] = (icon, msg)
        self.steps_card.lay.addLayout(grid)
        lay.addWidget(self.steps_card)
        self.error = label("", "danger", wrap=True, selectable=True)
        self.error.hide()
        lay.addWidget(self.error)

        self.spinner = Spinner()
        self.btn_cancel = button("Cancel", on_click=self.reject)
        self.btn_go = button("Set up key login", "key", "primary", on_click=self.start)
        self.btn_go.setDefault(True)
        lay.addLayout(hbox(self.spinner, None, self.btn_cancel, self.btn_go))

    # -- run ---------------------------------------------------------------------------------------------
    def _set_step(self, step: str, state: str, message: str) -> None:
        icon, msg = self._step_widgets[step]
        name, role = STATE_ICONS.get(state, STATE_ICONS["pending"])
        icon.set_icon(name, role)
        icon.setProperty("state", state)
        msg.setText(message)

    def start(self) -> None:
        if self.password.isVisible() and not self.password.text():
            self.error.setText("Enter the server password so Termora can add the key.")
            self.error.show()
            return
        self.error.hide()
        for step in STEPS:
            self._set_step(step, "pending", "")
        key_id = self.key_combo.currentData() if self.rb_existing.isChecked() else None
        remove = self.remove_pw.isVisible() and self.remove_pw.isChecked()
        if self.password.isVisible():
            # Background SSH reads passwords from Windows Credential Manager only; keep it there for the
            # setup and delete it again afterwards.
            self.ctx.credentials.set_password(self.server.id, self.password.text())
            self.password.clear()
            self._temp_password = True
            remove = True
        self.options.setEnabled(False)
        self.btn_go.setEnabled(False)
        self.spinner.start()

        def work(progress=None):
            return self.service.run(self.server, key_id, remove,
                                    progress=lambda *a: progress(a) if progress else None)

        run_task(work, on_progress=lambda a: self._set_step(*a), on_done=self._done, on_error=self._failed,
                 context=self)

    def _forget_temp_password(self) -> None:
        if self._temp_password:
            self._temp_password = False
            try:
                self.ctx.credentials.delete_password(self.server.id)
            except Exception:  # noqa: BLE001 - already gone
                pass

    def _done(self, res: KeyLoginResult) -> None:
        self._forget_temp_password()
        self.spinner.stop()
        self.result_info = res
        self.subtitle.setText(f"<b>{self.server.name}</b> · {self.server.target} · now signs in with the key "
                              f"<b>{res.key.name}</b>")
        self.btn_cancel.hide()
        self.btn_go.setText("Done")
        self.btn_go.setEnabled(True)
        self.btn_go.clicked.disconnect()
        self.btn_go.clicked.connect(self.accept)

    def _failed(self, e: BaseException) -> None:
        self._forget_temp_password()
        self.spinner.stop()
        self.error.setText(error_text(e) + (f"\n{e.detail}" if getattr(e, "detail", "") else ""))
        self.error.show()
        self.options.setEnabled(True)
        self.btn_go.setText("Try again")
        self.btn_go.setEnabled(True)

    def reject(self) -> None:
        self._forget_temp_password()
        super().reject()
