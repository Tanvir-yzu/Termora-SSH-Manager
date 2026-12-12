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


class TerminalInputApprovalDialog(QDialog):
    """A plugin asks to type into one terminal (for example to let a remote viewer type)."""

    def __init__(self, plugin_name: str, terminal_title: str, reason: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Allow plugin to type")
        self.setMinimumWidth(520)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 16)
        v.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(IconLabel("shield", "warning", 22))
        head.addWidget(label(f"The plugin <b>{_html(plugin_name)}</b> wants to type into the terminal "
                             f"<b>{_html(terminal_title)}</b>", "h2", wrap=True), 1)
        v.addLayout(head)
        if reason:
            v.addWidget(label(_html(reason), "muted", wrap=True))
        box = QLabel("⚠ Anything typed there runs as <b>you</b>, with your access on that machine or server. "
                     "Only allow this for someone you trust.")
        box.setWordWrap(True)
        box.setObjectName("SetupBanner")
        box.setContentsMargins(12, 10, 12, 10)
        v.addWidget(box)
        v.addWidget(label("You can take typing back in the plugin at any time; stopping the plugin or closing "
                          "the terminal ends it too.", "subtle", wrap=True))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Deny", on_click=self.reject))
        row.addWidget(button("Allow typing", "terminal", "danger", on_click=self.accept))
        v.addLayout(row)


UNCHECKED_TUNNEL_TEXT = ("This plugin also has network access, so Termora cannot fully check what it puts "
                         "online. Only allow this for plugins you trust.")


class TunnelApprovalDialog(QDialog):
    """A plugin asks to put one of its local ports on the internet through the user's tunnel program."""

    def __init__(self, plugin_name: str, provider_name: str, provider_note: str, port: int, limit: str,
                 reason: str = "", parent=None, unchecked: bool = True):
        super().__init__(parent)
        self.setWindowTitle("Share over the internet")
        self.setMinimumWidth(540)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 20, 22, 16)
        v.setSpacing(10)
        head = QHBoxLayout()
        head.addWidget(IconLabel("globe", "warning", 22))
        head.addWidget(label(f"The plugin <b>{_html(plugin_name)}</b> wants to share over the internet with "
                             f"<b>{_html(provider_name)}</b>", "h2", wrap=True), 1)
        v.addLayout(head)
        # Termora's own words first; the plugin's text comes after, clearly attributed to the plugin.
        # unchecked: the plugin can reach the network (access_network, or no sandbox on this system), so it
        # could forward other local services through its own port. Otherwise it serves on a socket in its
        # sandbox and has no network at all.
        where = f"(port {int(port)})" if port else "(from its sandbox)"
        if unchecked:
            check = ("Termora checked that this port belongs to the plugin. " + UNCHECKED_TUNNEL_TEXT)
        else:
            check = ("Termora forwards only to the plugin's own socket in its sandbox, and the plugin has no "
                     "network access, so it can only share what it serves itself.")
        box = QLabel(f"⚠ Anyone in the world who gets the link can reach what the plugin serves on this PC "
                     f"{where} until it stops. The traffic passes through {_html(provider_name)}'s "
                     f"servers (encrypted with https on the way). {check}")
        box.setWordWrap(True)
        box.setObjectName("SetupBanner")
        box.setContentsMargins(12, 10, 12, 10)
        self.termora_text = box
        v.addWidget(box)
        when = "It has no time limit. It stops" if limit == "no time limit" else f"It stops after {_html(limit)}, or"
        v.addWidget(label(f"{_html(provider_note)} {when} when the plugin stops it, the plugin is turned off or "
                          "Termora closes.", "subtle", wrap=True))
        self.reason_label = None
        if reason:
            self.reason_label = label(f"<b>The plugin says:</b> “{_html(reason)}”", "muted", wrap=True)
            v.addWidget(self.reason_label)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Cancel", on_click=self.reject))
        row.addWidget(button("Share over the internet", "globe", "danger", on_click=self.accept))
        v.addLayout(row)


def _html(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
