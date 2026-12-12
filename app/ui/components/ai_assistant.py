"""Reusable AI assistant widget (Chat / Debugger / Command / Agent) on top of the unified AIService.

Used full-size by the AI Assistant page and compact inside the Terminal page, where it is bound to
the active terminal pane: the AI knows which shell it is talking about, quick actions read that pane's
output, and suggested commands go to that pane — always through the independent approval policy.

* Conversations live in memory only (not written to disk).
* Terminal output is attached only on request, redacted, and only if allowed in Settings.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFrame, QHBoxLayout, QPlainTextEdit, QPushButton, QScrollArea,
                               QSizePolicy, QSplitter, QStackedWidget, QTextBrowser, QVBoxLayout, QWidget)

from app.ai.errors import AIError
from app.ai.models import ChatMessage
from app.ai.prompts import (AGENT_SYSTEM, CHAT_SYSTEM, COMMAND_SYSTEM, debugger_system, detect_error_kind,
                            extract_commands, shell_context, terminal_context)
from app.core.logging_setup import redact
from app.security.command_approval import CommandApprovalPolicy
from app.terminal.paste_guard import has_controls, strip_controls
from app.ui.components.widgets import EmptyState, Spinner, button, hbox, label, tool_button
from app.ui.themes import theme

log = logging.getLogger(__name__)

MODES = {
    "chat": ("Chat", "Ask anything about servers, shells and code."),
    "debugger": ("Debugger", "Paste an error, traceback or log (Python, Django, Node.js, Rust, systemd, Nginx, "
                             "databases…) — or attach terminal output."),
    "command": ("Command", "Describe what you want to do; get the command for the active terminal's shell."),
    "agent": ("Agent", "Describe a goal. The agent plans, proposes commands you approve, and verifies the results."),
}
PLACEHOLDERS = {"chat": "Ask a question…", "debugger": "Paste the error or log here…",
                "command": "e.g. find the 10 largest files under /var", "agent": "Describe what you want to achieve…"}
MAX_HISTORY = 24
OUTPUT_LINES = 200


class AIAssistant(QWidget):
    def __init__(self, ctx, target: Callable[[], object | None], *, compact: bool = False,
                 open_settings: Callable[[], None] | None = None, on_insert: Callable[[], None] | None = None,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self._target = target
        self.compact = compact
        self._open_settings = open_settings
        self._on_insert = on_insert
        self.policy = CommandApprovalPolicy(ctx.settings)
        self.mode = "chat"
        self.conversations: dict[str, list[dict]] = {m: [] for m in MODES}
        self.handle = None
        self._streaming: dict | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12) if compact else outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        # toolbar: modes + provider
        self.provider = QComboBox()
        self.provider.setMinimumWidth(150 if compact else 240)
        self.mode_group = QButtonGroup(self)
        modes = QWidget()
        ml = QHBoxLayout(modes)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(4)
        for i, (key, (text, tip)) in enumerate(MODES.items()):
            b = QPushButton(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.setChecked(key == "chat")
            if compact:
                b.setStyleSheet("padding: 4px 8px;")
            self.mode_group.addButton(b, i)
            ml.addWidget(b)
        self.mode_group.idClicked.connect(lambda i: self.set_mode(list(MODES)[i]))
        if compact:
            outer.addLayout(hbox(label("✦ AI", "h2"), None, self.provider))
            outer.addWidget(modes)
        else:
            outer.addLayout(hbox(modes, None, label("Provider", "muted"), self.provider))

        self.stack = QStackedWidget()
        self.empty = EmptyState("sparkles", "No AI provider configured",
                                "Add a provider (OpenAI, Claude, Gemini, DeepSeek, OpenRouter, Ollama or a custom "
                                "endpoint) in Settings → AI Providers. Everything else works without AI.",
                                button("Open AI provider settings", "settings", "primary", on_click=self.open_settings))
        if compact:
            for lbl in self.empty.findChildren(QWidget):
                lbl.setMinimumWidth(0)
        self.stack.addWidget(self.empty)

        work = QWidget()
        wl = QVBoxLayout(work)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(8)
        self.context_label = label("", "subtle", wrap=True)
        wl.addWidget(self.context_label)
        self.btn_explain = button("Explain output", "info", on_click=self.explain_output,
                                  tooltip="Send the last lines of the active terminal to the Debugger")
        self.btn_fix = button("Fix last error", "wand", on_click=self.fix_error,
                              tooltip="Let the Agent diagnose the last output and propose fixes you approve")
        quick = QWidget()
        quick.setLayout(hbox(self.btn_explain, self.btn_fix, None, spacing=6))
        wl.addWidget(quick)
        self.mode_hint = label("", "muted", wrap=True)
        wl.addWidget(self.mode_hint)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        split.addWidget(self.view)
        self.cmd_box = QFrame()
        self.cmd_box.setObjectName("CardFlat")
        cb = QVBoxLayout(self.cmd_box)
        cb.setContentsMargins(10, 8, 10, 8)
        cb.setSpacing(6)
        self.target_label = label("", "subtle")
        cb.addLayout(hbox(label("Suggested commands", "h2"), None))
        cb.addWidget(self.target_label)
        self.cmd_area = QVBoxLayout()
        self.cmd_area.setSpacing(4)
        holder = QWidget()
        holder.setLayout(self.cmd_area)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(holder)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        cb.addWidget(sc)
        self.cmd_box.hide()
        split.addWidget(self.cmd_box)
        split.setStretchFactor(0, 4)
        split.setStretchFactor(1, 1)
        wl.addWidget(split, 1)
        self.status = label("", "subtle", wrap=True)
        self.spinner = Spinner(16)
        wl.addLayout(hbox(self.spinner, self.status, None))
        self.input = QPlainTextEdit()
        self.input.setFixedHeight(72 if compact else 96)
        wl.addWidget(self.input)
        self.btn_send = button("Send", "play", "primary", tooltip="Send (Ctrl+Enter)", on_click=self.send)
        self.btn_stop = button("Stop", "stop", on_click=self.stop)
        self.btn_stop.setEnabled(False)
        self.btn_attach = (tool_button("terminal", "Attach terminal output", self.attach_terminal) if compact else
                           button("Attach terminal output", "terminal", on_click=self.attach_terminal))
        self.btn_new = (tool_button("refresh", "New conversation", self.clear_conversation) if compact else
                        button("New conversation", "refresh", on_click=self.clear_conversation))
        wl.addLayout(hbox(self.btn_attach, self.btn_new, None, self.btn_stop, self.btn_send, spacing=6))
        self.stack.addWidget(work)
        outer.addWidget(self.stack, 1)

        QShortcut(QKeySequence("Ctrl+Return"), self.input).activated.connect(self.send)
        self._render_timer = QTimer(self, singleShot=True, interval=60, timeout=self._render)
        ctx.bus.ai_providers_changed.connect(self._fill_providers)
        self._fill_providers()
        self.set_mode("chat")

    # -- providers / context -----------------------------------------------------------------------------
    def _fill_providers(self) -> None:
        cur = self.provider.currentData()
        self.provider.blockSignals(True)
        self.provider.clear()
        default = self.ctx.ai_repo.default()
        self.provider.addItem(f"Default ({default.name})" if default else "Default (none)", None)
        for c in self.ctx.ai_repo.list(enabled_only=True):
            self.provider.addItem(f"{c.name} · {c.model_id}", c.id)
        if cur is not None and self.provider.findData(cur) >= 0:
            self.provider.setCurrentIndex(self.provider.findData(cur))
        self.provider.blockSignals(False)
        configured = self.ctx.ai.is_configured() or self.provider.count() > 1
        self.stack.setCurrentIndex(1 if configured else 0)

    def open_settings(self) -> None:
        if self._open_settings:
            self._open_settings()

    def target(self):
        try:
            return self._target()
        except RuntimeError:   # pane deleted
            return None

    def refresh_context(self) -> None:
        pane = self.target()
        has = pane is not None and pane.running
        self.context_label.setText(f"Working with: <b>{_esc(pane.title)}</b>"
                                   + (f" · {_esc(pane.server.target)}" if pane.is_ssh and pane.server else " · local")
                                   if pane is not None else "No terminal open — answers are generic.")
        for b in (self.btn_explain, self.btn_fix):
            b.setEnabled(has and bool(self.ctx.settings.get("ai_include_terminal_context")))

    # -- modes / rendering ----------------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.mode_group.button(list(MODES).index(mode)).setChecked(True)
        self.mode_hint.setText(MODES[mode][1])
        self.input.setPlaceholderText(PLACEHOLDERS[mode] + "  (Ctrl+Enter to send)")
        self._render()

    def _render(self) -> None:
        p = theme.current()
        parts = []
        for m in self.conversations[self.mode]:
            if m["role"] == "user":
                parts.append(f"**You**\n\n{m.get('display', m['content'])}")
            else:
                parts.append(f"**{m.get('meta') or 'Assistant'}**\n\n{m['content'] or '…'}")
        if not parts:
            parts.append(f"*{MODES[self.mode][1]}*")
        self.view.document().setDefaultStyleSheet(f"pre, code {{ font-family: 'Cascadia Mono', Consolas; "
                                                  f"background: {p.surface2}; }}")
        self.view.setMarkdown("\n\n---\n\n".join(parts))
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())
        self._show_commands()
        self.refresh_context()

    def _show_commands(self) -> None:
        while self.cmd_area.count():
            w = self.cmd_area.takeAt(0).widget()
            if w:
                w.deleteLater()
        last = next((m for m in reversed(self.conversations[self.mode]) if m["role"] == "assistant"), None)
        cmds = extract_commands(last["content"]) if last and last is not self._streaming else []
        self.cmd_box.setVisible(bool(cmds))
        if not cmds:
            return
        pane = self.target()
        self.target_label.setText(f"Runs in: {pane.title}" if pane is not None and pane.running else
                                  "Open a terminal to run commands")
        shown = cmds[:12]
        self.cmd_box.setMinimumHeight(min(260, 70 + 40 * len(shown)))
        limit = 70 if self.compact else 160
        for cmd in shown:
            row = QWidget()
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 0, 0)
            rl.setSpacing(2)
            first = cmd.splitlines()[0] + (" …" if "\n" in cmd else "")
            text = label(first if len(first) < limit else first[:limit - 3] + "…", "mono")
            text.setToolTip(cmd)
            text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
            text.setMinimumWidth(0)
            text.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            rl.addWidget(text, 1)
            rl.addWidget(tool_button("copy", "Copy", lambda c=cmd: self._copy(c)))
            rl.addWidget(tool_button("terminal", "Insert into the terminal (not run)", lambda c=cmd: self.insert(c)))
            rl.addWidget(tool_button("play", "Run in the terminal… (asks for approval)", lambda c=cmd: self.run(c)))
            self.cmd_area.addWidget(row)

    # -- sending -------------------------------------------------------------------------------------------
    def _system_prompt(self, text: str) -> str:
        base = {"chat": CHAT_SYSTEM, "debugger": debugger_system(text), "command": COMMAND_SYSTEM,
                "agent": AGENT_SYSTEM}[self.mode]
        pane = self.target()
        if pane is not None:
            server = pane.server.target if pane.is_ssh and pane.server else ""
            base += "\n\n" + shell_context(pane.profile.kind, pane.title, server)
        return base

    def send(self, display: str | None = None) -> None:
        text = self.input.toPlainText().strip()
        if not text or self.handle is not None:
            return
        conv = self.conversations[self.mode]
        entry = {"role": "user", "content": text}
        if display:
            entry["display"] = display
        conv.append(entry)
        history = [ChatMessage(m["role"], m["content"]) for m in conv[-MAX_HISTORY:] if m["content"]]
        messages = [ChatMessage("system", self._system_prompt(text)), *history]
        self._streaming = {"role": "assistant", "content": "", "meta": "Assistant"}
        conv.append(self._streaming)
        self.input.clear()
        self._busy(True)
        kind = detect_error_kind(text) if self.mode == "debugger" else ""
        self.status.setText(f"Thinking…{f'  (detected: {kind})' if kind else ''}")
        self._render()
        mode = self.mode
        self.handle = self.ctx.ai.submit(messages, task="agent" if mode == "command" else mode,
                                         config_id=self.provider.currentData(), on_chunk=self._chunk,
                                         on_done=lambda r: self._done(r, mode), on_error=self._error,
                                         on_notice=self._notice, context=self)

    def _chunk(self, text: str) -> None:
        if self._streaming is not None:
            self._streaming["content"] += text
            if not self._render_timer.isActive():
                self._render_timer.start()

    def _notice(self, msg: str) -> None:
        self.status.setText(msg)
        self.ctx.bus.toast.emit(msg, "warning")

    def _done(self, resp, mode: str) -> None:
        msg = self._streaming
        self._streaming = None
        self.handle = None
        self._busy(False)
        if msg is not None:
            msg["content"] = resp.text or msg["content"]
            msg["meta"] = f"{resp.config_name} · {resp.model}"
        u = resp.usage
        usage = f"{u.input_tokens} in / {u.output_tokens} out tokens" if u.available else "usage not reported"
        extra = f" · answered by fallback (primary “{resp.fallback_from}” failed)" if resp.fallback_from else ""
        self.status.setText(f"{resp.config_name} · {resp.model} · {resp.latency_ms / 1000:.1f} s · {usage}{extra}")
        self._render()

    def _error(self, err: AIError) -> None:
        conv = self.conversations[self.mode]
        if self._streaming is not None:
            if not self._streaming["content"] and self._streaming in conv:
                conv.remove(self._streaming)
            elif self._streaming["content"]:
                self._streaming["content"] += "\n\n*(the answer was interrupted)*"
        self._streaming = None
        self.handle = None
        self._busy(False)
        self.status.setText(f"✖ {err.label}: {err.user_message}")
        self._render()

    def stop(self) -> None:
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None
            if self._streaming is not None:
                self._streaming["content"] += "\n\n*(stopped)*" if self._streaming["content"] else "*(stopped)*"
            self._streaming = None
            self._busy(False)
            self.status.setText("Stopped.")
            self._render()

    def _busy(self, on: bool) -> None:
        self.btn_send.setEnabled(not on)
        self.btn_stop.setEnabled(on)
        self.provider.setEnabled(not on)
        for b in [*self.mode_group.buttons(), self.btn_explain, self.btn_fix]:
            b.setEnabled(not on)
        (self.spinner.start if on else self.spinner.stop)()
        if not on:
            self.refresh_context()

    def clear_conversation(self) -> None:
        self.stop()
        self.conversations[self.mode] = []
        self.status.setText("")
        self._render()

    # -- terminal integration ----------------------------------------------------------------------------
    def _terminal_output(self) -> str | None:
        if not self.ctx.settings.get("ai_include_terminal_context"):
            self.ctx.bus.toast.emit("Sending terminal output to AI is turned off in Settings → AI Providers → "
                                    "Advanced.", "warning")
            return None
        pane = self.target()
        if pane is None:
            self.ctx.bus.toast.emit("Open a terminal first.", "warning")
            return None
        scr = pane.term.view.screen
        raw = "\n".join(scr.line_text(i) for i in range(max(0, scr.total_lines - OUTPUT_LINES), scr.total_lines))
        out = terminal_context(raw)
        if not out.strip():
            self.ctx.bus.toast.emit("The terminal is empty.", "info")
            return None
        return out

    def attach_terminal(self) -> None:
        out = self._terminal_output()
        if out is not None:
            self.input.appendPlainText(f"Terminal output from {self.target().title} (last lines):\n```\n{out}\n```")
            self.input.setFocus()

    def explain_output(self) -> None:
        out = self._terminal_output()
        if out is not None and self.handle is None:
            self.set_mode("debugger")
            self.input.setPlainText(f"Explain this terminal output and any error in it:\n```\n{out}\n```")
            self.send(display="*Explain the recent terminal output* (attached)")

    def fix_error(self) -> None:
        out = self._terminal_output()
        if out is not None and self.handle is None:
            self.set_mode("agent")
            self.input.setPlainText("Diagnose the last error in this terminal output and propose the next step to "
                                    f"fix it:\n```\n{out}\n```")
            self.send(display="*Fix the last error* (terminal output attached)")

    def ask(self, mode: str, text: str, display: str | None = None, terminal_output: bool = False) -> None:
        """Programmatic entry (terminal context menu, error hint). ``terminal_output`` marks text taken from a
        terminal: it is only sent when Settings → AI Providers allows terminal context (enforced here)."""
        if terminal_output and not self.ctx.settings.get("ai_include_terminal_context"):
            self.ctx.bus.toast.emit("Sending terminal output to the AI is turned off in Settings → AI Providers.",
                                    "warning")
            return
        if mode in MODES:
            self.set_mode(mode)
        if not self.ctx.ai.is_configured():
            self.input.setPlainText(text)
            self.ctx.bus.toast.emit("Configure an AI provider first (Settings → AI Providers).", "warning")
            return
        if self.handle is not None:
            self.ctx.bus.toast.emit("The AI is still answering; stop it or wait.", "info")
            return
        self.input.setPlainText(f"```\n{redact(text)}\n```" if text.strip() else "")
        if text.strip():
            self.send(display=display)

    def _copy(self, cmd: str) -> None:
        QGuiApplication.clipboard().setText(cmd)
        self.ctx.bus.toast.emit("Command copied", "success")

    def insert(self, cmd: str) -> None:
        body = cmd.strip()
        if "\n" in body or "\r" in body or has_controls(body):
            # Several lines would execute in shells without bracketed paste, and control keys such as
            # Ctrl-O (\x0f) run the line in readline → both go through the approval path instead.
            self.run(cmd)
            return
        pane = self.target()
        if pane is None or not pane.running:
            self.ctx.bus.toast.emit("Open a running terminal first.", "warning")
            return
        pane.term.view.paste_text(cmd)
        pane.term.setFocus()
        if self._on_insert:
            self._on_insert()

    def run(self, cmd: str) -> bool:
        """Send an AI-suggested command to the active terminal — only after explicit approval."""
        if not self.policy.execution_allowed:
            self.ctx.bus.toast.emit("Running AI-suggested commands is disabled in Settings → AI Providers → "
                                    "Advanced. Copy the command instead.", "warning")
            return False
        pane = self.target()
        if pane is None or not pane.running:
            self.ctx.bus.toast.emit("Open a running terminal first; the command is typed into the active pane.",
                                    "warning")
            return False
        from app.ui.dialogs.command_approval_dialog import CommandApprovalDialog
        cmd = strip_controls(cmd)        # approve exactly what paste_text will send (no hidden control keys)
        assessment = self.policy.assess(cmd)
        target = pane.title + (f" ({pane.server.target})" if pane.is_ssh and pane.server else " (local)")
        source = f"AI {MODES[self.mode][0]} — {self.provider.currentText()}"
        if CommandApprovalDialog(assessment, target, source, self).exec() != CommandApprovalDialog.Accepted:
            self.status.setText("Command not run (not approved).")
            return False
        view = pane.term.view
        view.paste_text(cmd.rstrip("\n"))
        view.send_input("\r")
        self.ctx.log_activity("ai", f"User approved an AI-suggested command ({assessment.risk}) and sent it to "
                              f"{pane.title}: {redact(cmd)[:200]}", "warning" if assessment.risk != "normal" else "info")
        self.status.setText(f"Sent to {pane.title}. When it finishes, attach the output so the AI can verify it.")
        return True

    def on_theme_changed(self) -> None:
        self._render()

    def shutdown(self) -> None:
        if self.handle is not None:
            self.handle.cancel()
            self.handle = None


def _esc(t: str) -> str:
    return (t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
