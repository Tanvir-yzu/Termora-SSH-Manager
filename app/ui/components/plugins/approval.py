"""Approval dialog for commands a plugin wants to run on servers.

Shows the plugin, the exact command and every target server. Commands that
``security.command_approval.assess`` flags as dangerous need an extra tick-box before Run is enabled.
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPlainTextEdit,
    QVBoxLayout,
)

from app.ui.components.widgets import IconLabel, button, label


class CommandApprovalDialog(QDialog):
    def __init__(self, plugin_name: str, command: str, servers: list, assessment, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Approve plugin command")
        self.setMinimumWidth(560)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 16)
        v.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(IconLabel("shield", "warning", 22))
        head.addWidget(label(f"The plugin <b>{_html(plugin_name)}</b> wants to run a command", "h2"), 1)
        v.addLayout(head)
        v.addWidget(label(f"on {len(servers)} server(s), through Termora's SSH connection:", "muted"))
        cmd = QPlainTextEdit(command)
        cmd.setReadOnly(True)
        cmd.setObjectName("LogcatView")
        cmd.setFixedHeight(64)
        v.addWidget(cmd)
        lst = QListWidget()
        for s in servers:
            lst.addItem(f"{s.name}  —  {s.username}@{s.host}:{s.port}")
        lst.setMaximumHeight(min(180, 26 * len(servers) + 8))
        v.addWidget(lst)
        risk = getattr(assessment, "risk", "normal")
        self.ack = None
        if risk != "normal":
            why = "; ".join(getattr(assessment, "reasons", [])) or risk
            box = QLabel(("⚠ <b>Dangerous command</b>: " if risk == "dangerous" else "⚠ <b>Elevated command</b>: ")
                         + _html(why))
            box.setWordWrap(True)
            box.setObjectName("SetupBanner")
            box.setContentsMargins(12, 10, 12, 10)
            v.addWidget(box)
            if risk == "dangerous":
                self.ack = QCheckBox("I understand what this command does and want to run it on these servers")
                v.addWidget(self.ack)
        v.addWidget(label("Only approve commands you understand. Termora logs every approved plugin command.",
                          "subtle", wrap=True))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Deny", on_click=self.reject))
        self.btn_run = button(f"Run on {len(servers)} server(s)", "play", "danger" if risk == "dangerous" else
                              "primary", on_click=self.accept)
        row.addWidget(self.btn_run)
        v.addLayout(row)
        if self.ack is not None:
            self.btn_run.setEnabled(False)
            self.ack.toggled.connect(self.btn_run.setEnabled)


def _html(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
