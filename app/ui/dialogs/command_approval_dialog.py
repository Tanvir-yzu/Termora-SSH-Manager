"""Per-command approval for commands that did not come from the user's keyboard (e.g. AI suggestions)."""
from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QCheckBox, QDialog, QPlainTextEdit, QVBoxLayout, QWidget

from app.security.command_approval import CommandAssessment
from app.ui.components.widgets import IconLabel, button, hbox, label
from app.ui.themes import theme


class CommandApprovalDialog(QDialog):
    def __init__(self, assessment: CommandAssessment, target: str, source: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Approve command")
        self.setMinimumWidth(600)
        p = theme.current()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(10)
        risk = assessment.risk
        icon = IconLabel("alert" if risk != "normal" else "shield", "danger" if risk == "dangerous" else
                         "warning" if risk == "elevated" else "accent", 24)
        title = {"dangerous": "This command can cause serious damage", "elevated": "This command changes the system",
                 "normal": "Run this command?"}[risk]
        lay.addLayout(hbox(icon, label(title, "h2"), None))
        lay.addWidget(label(f"<b>Suggested by:</b> {_esc(source)}<br><b>Will be typed into:</b> {_esc(target)}<br>"
                            "It runs exactly as shown, as if you had typed it and pressed Enter.", wrap=True))
        box = QPlainTextEdit(assessment.command)
        box.setReadOnly(True)
        f = QFont("Cascadia Mono")
        f.setFamilies(["Cascadia Mono", "Consolas", "Courier New"])
        box.setFont(f)
        box.setFixedHeight(min(220, 40 + 18 * (assessment.command.count("\n") + 1)))
        lay.addWidget(box)
        if assessment.reasons:
            color = p.danger if risk == "dangerous" else p.warning
            lay.addWidget(label("<br>".join(f"<span style='color:{color}'>⚠ This command {_esc(r)}.</span>"
                                            for r in assessment.reasons), wrap=True))
        lay.addWidget(label("AI can be wrong. Read the command and make sure you understand it before running it.",
                            "subtle", wrap=True))
        self.ack = QCheckBox("I have reviewed this command and accept the risk")
        self.ack.setVisible(risk == "dangerous")
        lay.addWidget(self.ack)
        cancel = button("Cancel", on_click=self.reject)
        self.run_btn = button("Run in terminal", "play", "danger" if risk == "dangerous" else "primary",
                              on_click=self.accept)
        cancel.setDefault(True)          # Enter never approves by accident
        self.run_btn.setAutoDefault(False)
        self.run_btn.setEnabled(risk != "dangerous")
        self.ack.toggled.connect(self.run_btn.setEnabled)
        lay.addLayout(hbox(None, cancel, self.run_btn))


def _esc(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
