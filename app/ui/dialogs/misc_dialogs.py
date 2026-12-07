"""Host-key confirmation, key generation, passphrase, permissions and text input dialogs."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFormLayout, QGridLayout, QHBoxLayout,
                               QLineEdit, QVBoxLayout, QWidget)

from app.core.errors import ValidationError
from app.services.host_keys import HostKeyInfo
from app.ui.components.widgets import Card, IconLabel, button, hbox, label
from app.ui.themes import theme


class HostKeyDialog(QDialog):
    """Shown before a host key is added to known_hosts. Mirrors OpenSSH's own prompt."""

    def __init__(self, host: str, port: int, keys: list[HostKeyInfo], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Verify host key")
        self.setMinimumWidth(620)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconLabel("shield", "warning", 28), 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.addWidget(label("Unknown host key", "h2"))
        target = host if port == 22 else f"{host}:{port}"
        col.addWidget(label(
            f"The authenticity of <b>{target}</b> can't be established yet. Compare the fingerprint below with "
            "the one published by the server administrator (e.g. <code>ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub</code> "
            "on the server). Only trust it if they match.", wrap=True))
        head.addLayout(col, 1)
        lay.addLayout(head)
        card = Card(flat=True, margins=12, spacing=8)
        grid = QGridLayout()
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(8)
        grid.addWidget(label("Type", "subtle"), 0, 0)
        grid.addWidget(label("Fingerprint (SHA-256)", "subtle"), 0, 1)
        for i, k in enumerate(keys, 1):
            grid.addWidget(label(f"{k.key_type}" + (f" {k.bits}" if k.key_type == "RSA" and k.bits else "")), i, 0)
            grid.addWidget(label(k.fingerprint, "mono", selectable=True), i, 1)
        card.lay.addLayout(grid)
        lay.addWidget(card)
        lay.addWidget(label("Accepting adds these keys to your known_hosts file. Future connections are "
                            "refused if the server key changes.", "muted", wrap=True))
        cancel = button("Cancel", on_click=self.reject)
        ok = button("Trust and continue", "shield", "primary", on_click=self.accept)
        cancel.setDefault(True)
        lay.addLayout(hbox(None, cancel, ok))


class KeyGenerateDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, default_comment: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Generate SSH key")
        self.setMinimumWidth(480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        lay.addLayout(hbox(IconLabel("key", "accent", 22), label("Generate a new key pair", "h2"), None))
        f = QFormLayout()
        f.setVerticalSpacing(10)
        f.setHorizontalSpacing(14)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.type = QComboBox()
        self.type.addItem("Ed25519 (recommended)", "ed25519")
        self.type.addItem("RSA 4096", "rsa")
        self.type.currentIndexChanged.connect(self._type_changed)
        self.filename = QLineEdit("id_ed25519")
        self.comment = QLineEdit(default_comment)
        self.pass1 = QLineEdit()
        self.pass1.setEchoMode(QLineEdit.Password)
        self.pass1.setPlaceholderText("Optional but recommended")
        self.pass2 = QLineEdit()
        self.pass2.setEchoMode(QLineEdit.Password)
        self.add_agent = QCheckBox("Add to ssh-agent after generation")
        f.addRow("Type", self.type)
        f.addRow("File name", self.filename)
        f.addRow("Comment", self.comment)
        f.addRow("Passphrase", self.pass1)
        f.addRow("Confirm", self.pass2)
        f.addRow("", self.add_agent)
        lay.addLayout(f)
        self.error = label("", wrap=True)
        self.error.setStyleSheet(f"color: {theme.current().danger}; font-weight: 600;")
        self.error.hide()
        lay.addWidget(self.error)
        lay.addLayout(hbox(None, button("Cancel", on_click=self.reject),
                           button("Generate", "key", "primary", on_click=self._accept)))

    def _type_changed(self) -> None:
        t = self.type.currentData()
        if self.filename.text() in ("id_ed25519", "id_rsa"):
            self.filename.setText(f"id_{t}")

    def _accept(self) -> None:
        if self.pass1.text() != self.pass2.text():
            self.error.setText("Passphrases do not match.")
            self.error.show()
            return
        if not self.filename.text().strip():
            self.error.setText("File name is required.")
            self.error.show()
            return
        self.accept()

    @property
    def values(self) -> tuple[str, str, str, str, bool]:
        return (self.type.currentData(), self.filename.text().strip(), self.comment.text().strip(),
                self.pass1.text(), self.add_agent.isChecked())


class TextInputDialog(QDialog):
    def __init__(self, title: str, prompt: str, value: str = "", parent: QWidget | None = None,
                 password: bool = False, validator=None, ok_text: str = "OK"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        self._validator = validator
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(label(title, "h2"))
        lay.addWidget(label(prompt, "muted", wrap=True))
        self.edit = QLineEdit(value)
        if password:
            self.edit.setEchoMode(QLineEdit.Password)
        self.edit.selectAll()
        lay.addWidget(self.edit)
        self.error = label("", wrap=True)
        self.error.setStyleSheet(f"color: {theme.current().danger};")
        self.error.hide()
        lay.addWidget(self.error)
        ok = button(ok_text, variant="primary", on_click=self._accept)
        ok.setDefault(True)
        lay.addLayout(hbox(None, button("Cancel", on_click=self.reject), ok))

    def _accept(self) -> None:
        if self._validator:
            try:
                self._validator(self.edit.text())
            except ValidationError as e:
                self.error.setText(e.user_message)
                self.error.show()
                return
        self.accept()

    @property
    def value(self) -> str:
        return self.edit.text()


def ask_text(parent: QWidget | None, title: str, prompt: str, value: str = "", password: bool = False,
             validator=None, ok_text: str = "OK") -> str | None:
    d = TextInputDialog(title, prompt, value, parent, password, validator, ok_text)
    return d.value if d.exec() == QDialog.Accepted else None


class ChmodDialog(QDialog):
    def __init__(self, name: str, mode: int, parent: QWidget | None = None, exact: bool = True):
        super().__init__(parent)
        self.setWindowTitle("Change permissions")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(label(f"Permissions for {name}", "h2"))
        if not exact:
            warn = label("The current group/other permissions could not be read (the server has no 'stat'). "
                         "Review every box before applying.", wrap=True)
            warn.setStyleSheet(f"color: {theme.current().warning}; font-weight: 600;")
            lay.addWidget(warn)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        self.boxes: list[QCheckBox] = []
        for c, h in enumerate(("Read", "Write", "Execute"), 1):
            grid.addWidget(label(h, "subtle"), 0, c)
        for r, who in enumerate(("Owner", "Group", "Others"), 1):
            grid.addWidget(label(who), r, 0)
            for c in range(3):
                bit = 1 << (8 - ((r - 1) * 3 + c))
                cb = QCheckBox()
                cb.setChecked(bool(mode & bit))
                cb.toggled.connect(self._sync_text)
                self.boxes.append(cb)
                grid.addWidget(cb, r, c + 1)
        lay.addLayout(grid)
        self.octal = QLineEdit(f"{mode & 0o777:03o}")
        self.octal.setMaxLength(4)
        self.octal.textEdited.connect(self._sync_boxes)
        lay.addLayout(hbox(label("Octal"), self.octal, None))
        lay.addLayout(hbox(None, button("Cancel", on_click=self.reject),
                           button("Apply", "check", "primary", on_click=self.accept)))

    def _sync_text(self) -> None:
        mode = sum(1 << (8 - i) for i, cb in enumerate(self.boxes) if cb.isChecked())
        self.octal.setText(f"{mode:03o}")

    def _sync_boxes(self, text: str) -> None:
        try:
            mode = int(text, 8)
        except ValueError:
            return
        for i, cb in enumerate(self.boxes):
            cb.blockSignals(True)
            cb.setChecked(bool(mode & (1 << (8 - i))))
            cb.blockSignals(False)

    @property
    def mode(self) -> str:
        return self.octal.text().strip()
