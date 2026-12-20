"""Terminal panes: one interactive session per pane (local CMD/PowerShell or SSH), and the
split-pane container that holds them inside a tab.

Local and remote sessions share the same rendering layer (:class:`TerminalWidget`) and backend
(:class:`PtySession` via the page's :class:`TerminalSessionManager`); only how the process is
started differs.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.core import process
from app.models.models import Server
from app.terminal.autocomplete import MAX_ITEMS, Suggestion
from app.terminal.profiles import (
    ADB_KIND,
    LOCAL_TITLES,
    TerminalProfile,
    format_exit_code,
    local_command,
    local_environment,
    local_start_dir,
)
from app.terminal.terminal_widget import TerminalWidget
from app.ui.components.widgets import (
    IconLabel,
    button,
    error_text,
    repolish,
    tool_button,
)
from app.ui.flows import ensure_host_trusted

if TYPE_CHECKING:
    from app.ui.pages.terminal_page import TerminalPage

log = logging.getLogger(__name__)


class ElidedLabel(QLabel):
    """A label that shrinks with "…" instead of forcing its parent wider."""

    def __init__(self, text: str = "", role: str | None = None):
        super().__init__()
        self._full = text
        if role:
            self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        super().setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = text
        self.setToolTip(text if text else "")
        super().setText(text)
        self._elide()

    def text_width(self) -> int:
        return self.fontMetrics().horizontalAdvance(self._full)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._elide()

    def _elide(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, Qt.ElideRight, max(0, self.width()))
        if shown != super().text():
            super().setText(shown)


class TerminalSession(QWidget):
    """A single terminal pane: header + terminal view + its own PTY process."""

    state_changed = Signal(object)    # self
    title_changed = Signal(object)
    focused = Signal(object)
    split_requested = Signal(object, object)   # self, Qt.Orientation
    close_requested = Signal(object)

    def __init__(self, page: TerminalPage, target: Server | TerminalProfile):
        super().__init__()
        self.page = page
        self.ctx = page.ctx
        if isinstance(target, Server):
            self.server: Server | None = target
            self.profile = TerminalProfile("ssh", target.id, target.name)
        else:
            self.profile = target
            self.server = self.ctx.servers.get(target.server_id) if target.kind == "ssh" and target.server_id else None
            if target.kind == "ssh" and self.server is None:
                raise ValueError("SSH profile without an existing server")
        self.state = "idle"
        self.connected_since: float | None = None
        self.history_id: int | None = None
        self._tail = ""
        self._user_closed = False
        self._output_since_enter = ""      # output of the current command (for the AI error hint)
        self._last_command = ""
        self._last_line = ""                 # prompt + command line as shown when Enter was pressed
        self.session = page.manager.create(self)
        self.session.data_received.connect(self._on_data)
        self.session.exited.connect(self._on_exit)
        if hasattr(self.session, "engine_changed"):
            self.session.engine_changed.connect(self._on_engine_changed)
        self._engine_notice_shown = False
        self.share_id = self.ctx.terminals.register(self)    # plugins find the pane by this id (watch / type)
        s = self.ctx.settings

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.header = QFrame()
        self.header.setObjectName("TerminalHeader")
        hl = QHBoxLayout(self.header)
        hl.setContentsMargins(14, 7, 9, 7)
        hl.setSpacing(8)
        self._header_layout = hl
        glyph = "server" if self.is_ssh else "smartphone" if self.is_adb else "folder"
        self.location = IconLabel(glyph, "cyan", 17)
        # Labels may shrink (elided) instead of pushing the buttons out of a narrow split pane.
        self.title_label = ElidedLabel(self._subtitle(), "mono")
        self.title_label.setTextFormat(Qt.PlainText)
        self.status_label = ElidedLabel("", "muted")
        self.status_label.setTextFormat(Qt.PlainText)
        hl.addWidget(self.location)
        self.share_label = QLabel("")                         # "Shared" marker while a plugin watches the pane
        self.share_label.setObjectName("TerminalShareMarker")
        self.share_label.setStyleSheet("color: #e5a50a; font-weight: 600;")
        self.share_label.hide()
        hl.addWidget(self.share_label)
        hl.addWidget(self.title_label, 2)
        self.engine_label = QLabel("")                        # which terminal engine runs this pane
        self.engine_label.setObjectName("TerminalEngineBadge")
        self.engine_label.setProperty("role", "muted")
        hl.addWidget(self.engine_label, 0, Qt.AlignVCenter)
        self._update_engine_badge()
        hl.addWidget(self.status_label, 1)
        self.btn_ai_hint = button("Explain error", "sparkles", "primary",
                                  tooltip="Looks like the last command failed. Ask the AI to explain it "
                                          "(sends the command and its output to your AI provider).",
                                  on_click=self._explain_last_error)
        self.btn_ai_hint.setStyleSheet("padding: 3px 10px;")
        self.btn_ai_hint.hide()
        hl.addWidget(self.btn_ai_hint)
        restart_tip = "Reconnect (Ctrl+Shift+R)" if self.is_ssh else "Restart (Ctrl+Shift+R)"
        stop_tip = "Disconnect" if self.is_ssh else "Stop process"
        self.btn_restart = tool_button("refresh", restart_tip, self.restart, "accent")
        self.btn_stop = tool_button("power", stop_tip, self.disconnect, "danger")
        self.btn_stop.setObjectName("TerminalStop")
        self.btn_close = tool_button("x", "Close pane (Ctrl+Shift+W)", lambda: self.close_requested.emit(self))
        self._closable = False

        def zoom_button(text: str, tip: str, delta: int) -> QToolButton:
            zb = QToolButton()
            zb.setText(text)
            zb.setToolTip(tip)
            zb.setProperty("variant", "ghost")
            zb.setCursor(Qt.PointingHandCursor)
            zb.clicked.connect(lambda _=False, d=delta: self.term.view.zoom(d))
            return zb

        self.btn_find = tool_button("search", "Find in terminal (Ctrl+Shift+F)",
                                    lambda: self.term.view.find_requested.emit())
        btn_copy = tool_button("copy", "Copy selection (Ctrl+Shift+C)", lambda: self.term.view.copy_selection())
        btn_paste = tool_button("clipboard", "Paste (Ctrl+Shift+V)", lambda: self.term.view.paste())
        btn_clear = tool_button("eraser", "Clear terminal buffer", lambda: self.term.view.clear_scrollback())
        btn_smaller = zoom_button("A−", "Smaller text (Ctrl+Shift+- or Ctrl+Wheel)", -1)
        btn_larger = zoom_button("A+", "Larger text (Ctrl+Shift++ or Ctrl+Wheel)", 1)
        btn_right = tool_button("columns", "Split right (Alt+Shift+=)",
                                lambda: self.split_requested.emit(self, Qt.Horizontal), "cyan")
        btn_down = tool_button("rows", "Split down (Alt+Shift+-)",
                               lambda: self.split_requested.emit(self, Qt.Vertical), "cyan")
        # Display order, and the order in which buttons move into the "More" menu when space runs out
        # (first entry = first to go).
        self.zoom_value = QLabel()
        self.zoom_value.setObjectName("TerminalZoom")
        self.zoom_value.setToolTip("Font size in points")
        self.zoom_value.setAlignment(Qt.AlignCenter)
        self.zoom_value.setFixedWidth(38)
        self._zoom_buttons = (btn_smaller, btn_larger)
        self._overflow_order = [btn_smaller, btn_larger, btn_paste, btn_copy, btn_clear, btn_down, btn_right,
                                self.btn_find, self.btn_restart, self.btn_stop, self.btn_close]
        self._groups = []
        for controls in ((self.btn_find, btn_copy, btn_paste, btn_clear),
                         (btn_smaller, self.zoom_value, btn_larger), (btn_right, btn_down),
                         (self.btn_restart, self.btn_stop, self.btn_close)):
            group = QFrame()
            group.setObjectName("PaneTools")
            buttons = QHBoxLayout(group)
            buttons.setContentsMargins(2, 2, 2, 2)
            buttons.setSpacing(1)
            for control in controls:
                if isinstance(control, QToolButton):
                    control.setAccessibleName(control.toolTip())
                    control.setFixedSize(32, 28)
                buttons.addWidget(control)
            self._groups.append((group, controls))
            hl.addWidget(group)
        self.btn_more = tool_button("more", "More actions")
        self.btn_more.setPopupMode(QToolButton.InstantPopup)
        self._more_menu = QMenu(self.btn_more)
        self._more_menu.aboutToShow.connect(self._fill_more_menu)
        self.btn_more.setMenu(self._more_menu)
        hl.addWidget(self.btn_more)
        self._menu_actions = [
            (self.btn_find, "Find in terminal", lambda: self.term.view.find_requested.emit()),
            (btn_copy, "Copy selection", lambda: self.term.view.copy_selection()),
            (btn_paste, "Paste", lambda: self.term.view.paste()),
            (btn_clear, "Clear buffer", lambda: self.term.view.clear_scrollback()),
            (btn_smaller, "Smaller text", lambda: self.term.view.zoom(-1)),
            (btn_larger, "Larger text", lambda: self.term.view.zoom(1)),
            (btn_right, "Split right", lambda: self.split_requested.emit(self, Qt.Horizontal)),
            (btn_down, "Split down", lambda: self.split_requested.emit(self, Qt.Vertical)),
            (self.btn_restart, "Reconnect" if self.is_ssh else "Restart", self.restart),
            (self.btn_stop, "Disconnect" if self.is_ssh else "Stop process", self.disconnect),
            (self.btn_close, "Close pane", lambda: self.close_requested.emit(self)),
        ]
        self.header.installEventFilter(self)
        lay.addWidget(self.header)

        self.term = TerminalWidget(
            self, font_family=s.get("terminal_font_family"), font_size=int(s.get("terminal_font_size")),
            scrollback=int(s.get("terminal_scrollback")), scheme=page.color_scheme(),
            copy_on_select=bool(s.get("terminal_copy_on_select")),
            emulator="rust" if self.engine == "rust" else "pyte")      # the engine's own VT emulator
        view = self.term.view
        view.send.connect(self._send)
        view.suggestions_enabled = bool(s.get("terminal_suggestions"))
        self.zoom_value.setText(f"{view.font_size} pt")
        view.font_size_changed.connect(lambda size: self.zoom_value.setText(f"{size} pt"))
        view.suggestion_provider = self._suggestions
        view.command_entered.connect(self._record_command)
        view.command_entered.connect(self._remember_command)
        view.size_changed.connect(self.session.resize)
        view.title_changed.connect(lambda _t: self.title_changed.emit(self))
        view.installEventFilter(self)
        view.context_actions_provider = lambda: self.page.shell.plugin_context_actions(
            "terminal", self._hook_info())
        view.context_actions = [
            ("-", lambda: None),
            ("Find…\tCtrl+Shift+F", lambda: self.term.view.find_requested.emit()),
            ("Save selection as snippet…", lambda: self.page.new_snippet(view.selected_text())),
            ("Ask AI to explain selection / recent output", self._ask_ai),
            ("-", lambda: None),
            ("Split right", lambda: self.split_requested.emit(self, Qt.Horizontal)),
            ("Split down", lambda: self.split_requested.emit(self, Qt.Vertical)),
            ("-", lambda: None),
            ("Reconnect" if self.is_ssh else "Restart", self.restart),
            ("Disconnect" if self.is_ssh else "Stop process", self.disconnect),
            ("Close pane", lambda: self.close_requested.emit(self)),
        ]
        lay.addWidget(self.term, 1)
        self._hint_timer = QTimer(self, singleShot=True, interval=700, timeout=self._check_for_error)
        self._set_state("idle")

    # -- identity ---------------------------------------------------------------------------------------
    @property
    def is_ssh(self) -> bool:
        return self.profile.kind == "ssh"

    @property
    def is_adb(self) -> bool:
        return self.profile.kind == ADB_KIND

    @property
    def title(self) -> str:
        if self.is_ssh and self.server:
            return f"SSH: {self.server.name}"
        if self.is_adb:
            return f"Android: {self.profile.title or self.profile.serial}"
        return LOCAL_TITLES.get(self.profile.kind, self.profile.kind)

    def _subtitle(self) -> str:
        if self.is_ssh and self.server:
            s = self.server
            return f"{s.username}@{s.host}" + (f":{s.port}" if s.port != 22 else "")
        if self.is_adb:
            return f"adb shell · {self.profile.serial}"
        return self.profile.cwd or local_start_dir()

    def eventFilter(self, obj: QObject, e: QEvent) -> bool:
        if obj is self.header:
            if e.type() == QEvent.Resize and hasattr(self, "_overflow_order"):
                self._fit_header()
        elif hasattr(self, "term") and obj is self.term.view and e.type() == QEvent.FocusIn:
            self.focused.emit(self)
        return False

    # -- responsive header ---------------------------------------------------------------------------
    def set_closable(self, closable: bool) -> None:
        self._closable = closable
        self.engine_label.setVisible(closable)
        self.status_label.setVisible(self.state == "error" or (closable and self.state != "connected"))
        self._fit_header()

    def _fit_header(self) -> None:
        """Show as many header buttons as fit; the rest go into the "More" menu (never squeezed or cut)."""
        hl = self._header_layout
        m = hl.contentsMargins()
        sp = hl.spacing()
        avail = self.header.width() - m.left() - m.right()
        reserved = self.location.width() + min(self.title_label.text_width(), 145) + sp
        if not self.status_label.isHidden():
            reserved += 64 + sp
        if not self.engine_label.isHidden():
            reserved += self.engine_label.sizeHint().width() + sp
        if not self.share_label.isHidden():
            reserved += self.share_label.sizeHint().width() + sp
        if not self.btn_ai_hint.isHidden():
            reserved += self.btn_ai_hint.sizeHint().width() + sp
        candidates = [b for b in self._overflow_order if b is not self.btn_close or self._closable]

        def tool_width(shown):
            total = 0
            for _, controls in self._groups:
                visible = [b for b in controls if b in shown]
                if visible:
                    # Two 2px insets plus a 1px border on each side and 1px between controls.
                    total += 6 + sp + sum(b.width() for b in visible) + len(visible) - 1
                    if self.zoom_value in controls:
                        total += self.zoom_value.width() + 1
            return total

        shown = candidates.copy()
        if reserved + tool_width(shown) > avail:
            budget = avail - reserved - self.btn_more.sizeHint().width() - sp
            while shown and tool_width(shown) > budget:
                if shown[0] in self._zoom_buttons:
                    del shown[:2]
                else:
                    shown.pop(0)
        hidden = [b for b in candidates if b not in shown]
        for b in self._overflow_order:
            b.setVisible(b in shown)
        for group, controls in self._groups:
            group.setVisible(any(b in shown for b in controls))
        self._hidden_buttons = hidden
        self.btn_more.setVisible(bool(hidden))

    def _fill_more_menu(self) -> None:
        self._more_menu.clear()
        hidden = getattr(self, "_hidden_buttons", [])
        for btn, text, fn in self._menu_actions:
            if btn in hidden:
                a = self._more_menu.addAction(text, fn)
                a.setEnabled(btn.isEnabled())

    def set_active(self, active: bool, show_marker: bool) -> None:
        self.header.setProperty("active", "true" if active and show_marker else "false")
        repolish(self.header)

    # -- state ------------------------------------------------------------------------------------------
    def _set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        if state != "connected":
            self.connected_since = None
        elif self.connected_since is None:
            self.connected_since = time.monotonic()
        if self.is_ssh:
            text = {"connecting": "Connecting…", "connected": "Connected", "disconnected": "Disconnected",
                    "error": "Connection failed", "idle": ""}.get(state, state)
        else:
            text = {"connecting": "Starting…", "connected": "Running", "disconnected": "Exited",
                    "error": "Exited with an error", "idle": ""}.get(state, state)
        self.status_label.setText(text + (f" — {detail}" if detail else ""))
        self.status_label.setVisible((self._closable and state != "connected") or state == "error" or bool(detail))
        self._fit_header()
        self.btn_stop.setEnabled(state in ("connecting", "connected"))
        self.state_changed.emit(self)

    @property
    def running(self) -> bool:
        return self.session.running

    # -- lifecycle --------------------------------------------------------------------------------------
    def connect_session(self) -> None:
        if self.session.running:
            return
        self._tail = ""
        self._user_closed = False
        if self.is_adb:
            self._spawn_adb()
            return
        if not self.is_ssh:
            self._spawn_local()
            return
        fresh = self.ctx.servers.get(self.server.id) if self.server and self.server.id else None
        if fresh is None:
            self._abort("This server no longer exists.")
            return
        self.server = fresh
        self._set_state("connecting")
        self.term.view.write_local(f"\x1b[90mConnecting to {self.server.target} …\x1b[0m\n")
        ensure_host_trusted(self.ctx, self.server, self, self._spawn_ssh, self._abort)

    def _abort(self, msg: str) -> None:
        self._set_state("error", msg)
        self.term.view.write_local(f"\x1b[31m✖ {msg}\x1b[0m\n\x1b[90mPress Enter to retry.\x1b[0m\n")

    def _grid(self) -> tuple[int, int]:
        return self.term.view.screen.columns, self.term.view.screen.lines

    def _spawn_local(self) -> None:
        self._set_state("connecting")
        try:
            argv = local_command(self.profile.kind)
        except FileNotFoundError as e:
            self._abort(str(e))
            return
        cols, rows = self._grid()
        try:
            start_dir = self.profile.cwd if self.profile.cwd and Path(self.profile.cwd).is_dir() else local_start_dir()
            self.title_label.setText(start_dir)
            self.title_label.setToolTip(f"Starting folder · {start_dir}")
            self.session.start(argv, local_environment(), cols, rows, cwd=start_dir)
        except Exception as e:
            log.exception("Local terminal spawn failed")
            self._abort(f"Could not start {self.title}: {e}")
            return
        self._set_state("connected")
        self.ctx.log_activity("terminal", f"Opened local {self.title} terminal")
        self._after_start()

    def _spawn_adb(self) -> None:
        """Interactive Android shell. Clearly labelled: these commands run on the phone, not on Windows."""
        self._set_state("connecting")
        try:
            argv = self.ctx.android.adb.argv(["shell"], self.profile.serial)
        except Exception as e:  # noqa: BLE001 - adb missing / invalid serial
            self._abort(error_text(e))
            return
        cols, rows = self._grid()
        env = process.build_env()
        env.setdefault("TERM", "xterm-256color")
        self.term.view.write_local(
            f"\x1b[36m▌ Android shell on {self.profile.title or self.profile.serial} "
            f"(adb -s {self.profile.serial} shell).\x1b[0m\n"
            "\x1b[90m▌ Commands typed here run on the Android device, not on this PC.\x1b[0m\n")
        try:
            self.session.start(argv, env, cols, rows)
        except Exception as e:
            log.exception("adb shell spawn failed")
            self._abort(f"Could not start adb: {e}")
            return
        self._set_state("connected")
        self.ctx.log_activity("android", f"Opened Android shell on {self.profile.title or self.profile.serial}")
        self._after_start()

    def _spawn_ssh(self) -> None:
        mod = self._native_ssh_module()
        if mod is not None:
            self._spawn_native_ssh(mod)
            return
        try:
            inv = self.ctx.builder.ssh_interactive(self.server)
        except Exception as e:  # noqa: BLE001
            self._abort(error_text(e))
            return
        cols, rows = self._grid()
        env = process.build_env(inv.env)
        env.setdefault("TERM", "xterm-256color")
        try:
            self.session.start(inv.args, env, cols, rows)
        except Exception as e:
            log.exception("PTY spawn failed")
            self._abort(f"Could not start ssh.exe: {e}")
            return
        self._ssh_started()

    def _ssh_started(self, via: str = "") -> None:
        self.history_id = self.ctx.history.start(self.server, "terminal", "active")
        self.ctx.bus.server_connected.emit(self.server)
        self.ctx.servers.touch_connected(self.server.id)
        self.ctx.log_activity("terminal", f"Opened terminal session to {self.server.name} ({self.server.target})"
                              + (f" {via}" if via else ""), server=self.server)
        self.ctx.bus.history_changed.emit()
        self._after_start()

    # -- native SSH (optional, Rust engine) -----------------------------------------------------------
    def _native_ssh_module(self):
        """The native engine module when this pane should use native SSH, else None."""
        if not bool(self.ctx.settings.get("terminal_native_ssh")) or self.engine != "rust":
            return None
        engines = getattr(self.ctx, "terminal_engines", None)
        from app.terminal.engine.native_ssh import module_for
        return module_for(engines.backend("rust")) if engines is not None else None

    def _spawn_native_ssh(self, mod) -> None:
        from app.terminal.engine.native_ssh import NativeSshSession, params_for
        try:
            params = params_for(self.ctx, self.server)
        except ValueError as e:
            self._abort(str(e))
            return
        native = NativeSshSession(mod)
        native.connected.connect(self._on_native_connected)
        native.failed.connect(self._abort)
        self.session.use_session(native)
        cols, rows = self._grid()
        self.term.view.write_local("\x1b[90mUsing the native Rust SSH client.\x1b[0m\n")
        native.connect(params, cols, rows)

    def _on_native_connected(self, fingerprint: str) -> None:
        if fingerprint:
            self.term.view.write_local(f"\x1b[90mHost key verified: {fingerprint}\x1b[0m\n")
        self._ssh_started("(native SSH)")

    def _hook_info(self) -> dict:
        return {"kind": self.profile.kind, "title": self.title, "server": self.server if self.is_ssh else None}

    # -- terminal engine -------------------------------------------------------------------------------
    @property
    def engine(self) -> str:
        return getattr(self.session, "engine", None) or getattr(self.session, "engine_name", "python")

    def _update_engine_badge(self) -> None:
        engine = self.engine
        fallback = bool(getattr(self.session, "is_fallback", False))
        text = {"rust": "Rust", "python": "Python"}.get(engine, engine.title())
        self.engine_label.setText(f"{text} (fallback)" if fallback else text)
        sel = getattr(self.session, "selection", None)
        reason = getattr(self.session, "fallback_reason", "") or (sel.reason if sel else "")
        self.engine_label.setToolTip(f"Terminal engine: {text}" + (f"\n{reason}" if reason else ""))
        self.engine_label.setStyleSheet("color: #e5a50a;" if fallback else "")

    def _show_engine_notice(self) -> None:
        """Say once, in the pane, when this session does not run on the engine that was asked for."""
        reason = getattr(self.session, "fallback_reason", "")
        if reason and not self._engine_notice_shown:
            self._engine_notice_shown = True
            self.term.view.write_local(f"\x1b[33m⚠ {reason}\x1b[0m\n")

    def _on_engine_changed(self, _session) -> None:
        self._update_engine_badge()
        self._show_engine_notice()
        self.page.sessions_changed()

    def _after_start(self) -> None:
        self._update_engine_badge()
        self._show_engine_notice()
        self.ctx.bus.terminal_opened.emit(self._hook_info())      # plugin hook (sanitized by app/plugins)
        QTimer.singleShot(0, self.term.view._apply_resize)
        self.page.sessions_changed()
        if self.isVisible():
            self.term.setFocus()

    def _on_data(self, data: str) -> None:
        self.term.view.feed(data)
        self.ctx.terminals.output.emit(self.share_id, data)
        self._tail = (self._tail + data)[-4000:]
        self._output_since_enter = (self._output_since_enter + data)[-20000:]
        if self.ctx.settings.get("ai_error_hints"):
            self._hint_timer.start()
        if self.state == "connecting":
            self._set_state("connected")
            self.page.sessions_changed()

    def _on_exit(self, code) -> None:
        failed = bool(code) and not self._user_closed
        code_text = format_exit_code(code)
        if not self.is_ssh:
            self._set_state("error" if failed else "disconnected", f"exit code {code_text}" if failed else "")
            self.term.view.write_local(
                f"\n\x1b[90m─── {self.title} exited (code {code_text}). Press Enter to restart. ───\x1b[0m\n")
            self.page.sessions_changed()
            return
        reason = self._failure_reason() if failed else ""
        if self.history_id is not None:
            status = "failed" if failed and self.state == "connecting" else "closed"
            self.ctx.history.finish(self.history_id, status, reason or f"exit code {code_text}")
            self.history_id = None
            self.ctx.bus.history_changed.emit()
            if self.server is not None:
                self.ctx.bus.server_disconnected.emit(self.server)
        if failed and self.state == "connecting":
            self._set_state("error", reason)
        else:
            self._set_state("disconnected")
        if failed and self._failure_kind() == "auth":
            self.term.view.write_local("\n" + self._auth_help())
        self.term.view.write_local(
            f"\n\x1b[90m─── Session ended{f' (exit {code_text})' if code not in (None, 0) else ''}. "
            "Press Enter to reconnect. ───\x1b[0m\n")
        self.page.sessions_changed()

    def _failure_kind(self) -> str:
        from app.services.sftp_service import _strip_ansi
        from app.services.ssh_service import classify_error
        return classify_error(_strip_ansi(self._tail), 255).kind

    def _failure_reason(self) -> str:
        from app.services.sftp_service import _strip_ansi
        from app.services.ssh_service import classify_error
        err = classify_error(_strip_ansi(self._tail), 255)
        return err.user_message if err.kind != "unknown" else ""

    def _auth_help(self) -> str:
        """Explain a rejected login in plain words (shown in the terminal, yellow)."""
        s = self.server
        lines = [f"The server rejected the login for '{s.username}'."]
        if s.auth_method.value == "password":
            if self.ctx.credentials.has_password(s.id):
                lines.append("• The saved password was sent and refused. Re-enter it: Server Manager → Edit → Password.")
            else:
                lines.append("• No password is saved; type it when asked, or save it in Server Manager → Edit.")
            if s.username == "root":
                lines.append("• Many servers block password logins for root (PermitRootLogin prohibit-password).")
                lines.append("  Log in with your provider's web console to check, or use an SSH key instead.")
        else:
            lines.append("• Check that the server's ~/.ssh/authorized_keys contains this key's public key.")
        lines.append("• Repeated failures can get your IP blocked by fail2ban for a while.")
        return "".join(f"\x1b[33m{ln}\x1b[0m\n" for ln in lines)

    def _send(self, text: str) -> None:
        if "\r" in text:                     # a new command starts: forget the previous output
            scr = self.term.view.screen
            if not scr.in_alt:
                line = scr.line_text(len(scr.history) + scr.cursor.y).strip()
                typed = text.split("\r")[0].strip()
                self._last_line = line + (typed if typed and not line.endswith(typed) else "")
            self._output_since_enter = ""
            self.btn_ai_hint.hide()
            self._fit_header()
        if self.session.running:
            self.session.write(text)
        elif self.state in ("disconnected", "error") and text in ("\r", "r", "R"):
            self.restart()

    def _ask_ai(self) -> None:
        """Send the selection (or the last screenful) to the AI Debugger — only when the user asks."""
        view = self.term.view
        text = view.selected_text()
        if not text.strip():
            scr = view.screen
            text = "\n".join(scr.line_text(i) for i in range(max(0, scr.total_lines - 60), scr.total_lines))
        self.page.ask_ai("debugger", f"From {self.title}:\n{text.strip()}",
                         display=f"*Explain this output from {self.title}* (attached)")

    # -- AI error hint ----------------------------------------------------------------------------------
    def _remember_command(self, command: str) -> None:
        self._last_command = command

    def _check_for_error(self) -> None:
        from app.ai.prompts import looks_like_error
        from app.services.sftp_service import _strip_ansi
        if self._user_closed:
            return
        view = self.term.view
        try:
            if view.screen.in_alt or not self._output_since_enter or not self.ctx.ai.is_configured() \
                    or not self.ctx.settings.get("ai_include_terminal_context"):
                return
        except Exception:  # noqa: BLE001 - e.g. the app is shutting down; the hint is optional
            return
        if looks_like_error(_strip_ansi(self._output_since_enter)):
            self.btn_ai_hint.show()
            self._fit_header()

    def _explain_last_error(self) -> None:
        from app.ai.prompts import terminal_context
        from app.services.sftp_service import _strip_ansi
        self.btn_ai_hint.hide()
        self._fit_header()
        output = terminal_context(_strip_ansi(self._output_since_enter), max_lines=120)
        from app.core.logging_setup import redact
        shown = redact(self._last_command or self._last_line)
        cmd = f"Command line: {shown}\n" if shown else ""
        short = shown if len(shown) <= 80 else shown[:77] + "…"
        self.page.ask_ai("debugger", f"{cmd}Terminal: {self.title}\nOutput:\n{output}",
                         display=f"*Explain the error* in {self.title}" + (f": `{short}`" if short else ""))

    # -- autocomplete -------------------------------------------------------------------------------
    def _suggestions(self, prefix: str) -> list[Suggestion]:
        snippets = []
        for sn in self.ctx.snippets.list():
            cmd = sn.command.strip()
            if "\n" not in cmd and cmd.startswith(prefix) and cmd != prefix:
                snippets.append(Suggestion(cmd, "snippet"))
        snippets = snippets[:3]
        history = self.ctx.command_history.suggest(self.profile.history_scope, prefix, limit=MAX_ITEMS)
        seen = {x.command for x in snippets}
        out = [Suggestion(c) for c in history if c not in seen][:MAX_ITEMS - len(snippets)]
        return out + snippets

    def _record_command(self, command: str) -> None:
        self.ctx.bus.command_run.emit({**self._hook_info(), "command": command})   # plugin hook (redacted later)
        if not self.ctx.settings.get("terminal_suggestions"):
            return
        if self.is_ssh and not (self.server and self.server.id):
            return
        try:
            self.ctx.command_history.record(self.profile.history_scope, command)
        except Exception as e:  # noqa: BLE001 - history is a convenience, never break the session
            log.warning("Could not save command history: %s", e)

    # -- control ------------------------------------------------------------------------------------
    def restart(self) -> None:
        self.disconnect(quiet=True)
        self.term.view.write_local("\n")
        self.connect_session()

    reconnect = restart

    def disconnect(self, quiet: bool = False) -> None:
        if not self.session.running:
            return
        self._user_closed = True
        self.session.close()
        if self.history_id is not None:
            self.ctx.history.finish(self.history_id, "closed", "Disconnected by user")
            self.history_id = None
            self.ctx.bus.history_changed.emit()
            if self.is_ssh and self.server is not None:
                self.ctx.bus.server_disconnected.emit(self.server)
        self._set_state("disconnected")
        if not quiet:
            what = "Disconnected. Press Enter to reconnect." if self.is_ssh else \
                "Process stopped. Press Enter to restart."
            self.term.view.write_local(f"\n\x1b[90m─── {what} ───\x1b[0m\n")
        self.page.sessions_changed()

    # -- sharing (app/terminal/share_registry.py, used by the plugin API) -------------------------------------
    def share_info(self) -> dict:
        return {"title": self.title, "kind": self.profile.kind, "server": self.server if self.is_ssh else None,
                "cols": self.term.view.screen.columns, "rows": self.term.view.screen.lines,
                "running": self.session.running}

    def share_snapshot(self) -> str:
        from app.terminal.share_registry import screen_to_ansi
        return screen_to_ansi(self.term.view.screen)

    def share_write(self, text: str) -> bool:
        """Keystrokes from a plugin (never restarts a stopped session, unlike typing Enter in the pane)."""
        if not self.session.running:
            return False
        self._send(text)
        return True

    def share_marker(self, text: str) -> None:
        self.share_label.setText(text)
        self.share_label.setToolTip(text)
        self.share_label.setVisible(bool(text))

    def shutdown(self) -> None:
        """Final cleanup before the pane is destroyed: kill the process, stop its threads."""
        self.ctx.terminals.unregister(self.share_id)
        self._user_closed = True
        self._hint_timer.stop()
        if self.history_id is not None and self.session.running:
            self.ctx.history.finish(self.history_id, "closed", "Session closed")
            self.history_id = None
        self.page.manager.release(self.session)


class PaneArea(QWidget):
    """The content of one tab: a tree of QSplitters whose leaves are TerminalSession panes."""

    changed = Signal(object)   # self — active pane, titles or states changed
    emptied = Signal(object)

    def __init__(self, first: TerminalSession):
        super().__init__()
        self.custom_title = ""     # user-chosen tab name ("" = automatic, e.g. "SSH: bd")
        self.color = ""            # user-chosen tab colour ("" = none)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(1, 1, 1, 1)      # inside the rounded panel border
        self._lay.addWidget(first)
        self.active: TerminalSession = first
        self._adopt(first)
        self._refresh_markers()

    # -- tree helpers ---------------------------------------------------------------------------------
    def _top(self) -> QWidget | None:
        item = self._lay.itemAt(0)
        return item.widget() if item else None

    def sessions(self) -> list[TerminalSession]:
        out: list[TerminalSession] = []

        def walk(w: QWidget | None) -> None:
            if isinstance(w, TerminalSession):
                out.append(w)
            elif isinstance(w, QSplitter):
                for i in range(w.count()):
                    walk(w.widget(i))

        walk(self._top())
        return out

    def _adopt(self, s: TerminalSession) -> None:
        s.focused.connect(self._on_focus)
        s.state_changed.connect(lambda _s: self.changed.emit(self))
        s.title_changed.connect(lambda _s: self.changed.emit(self))

    def _on_focus(self, s: TerminalSession) -> None:
        if s is not self.active:
            self.active = s
            self._refresh_markers()
            self.changed.emit(self)

    def _refresh_markers(self) -> None:
        panes = self.sessions()
        multi = len(panes) > 1
        for p in panes:
            p.set_active(p is self.active, multi)
            p.set_closable(multi)

    @staticmethod
    def _new_splitter(orientation) -> QSplitter:
        sp = QSplitter(orientation)
        sp.setObjectName("PaneSplitter")
        sp.setChildrenCollapsible(False)
        sp.setHandleWidth(5)
        return sp

    @staticmethod
    def _equalize(sp: QSplitter) -> None:
        total = sum(sp.sizes()) or 1000
        sp.setSizes([total // sp.count()] * sp.count())

    # -- split / remove -------------------------------------------------------------------------------
    def split(self, pane: TerminalSession, orientation, new: TerminalSession) -> None:
        parent = pane.parentWidget()
        if isinstance(parent, QSplitter):
            idx = parent.indexOf(pane)
            if parent.orientation() == orientation:
                parent.insertWidget(idx + 1, new)
                self._equalize(parent)
            else:
                sizes = parent.sizes()
                sp = self._new_splitter(orientation)
                parent.insertWidget(idx, sp)
                sp.addWidget(pane)
                sp.addWidget(new)
                parent.setSizes(sizes)
                self._equalize(sp)
        else:
            self._lay.removeWidget(pane)
            sp = self._new_splitter(orientation)
            sp.addWidget(pane)
            sp.addWidget(new)
            self._lay.addWidget(sp)
            self._equalize(sp)
        self._adopt(new)
        self.active = new
        self._refresh_markers()
        self.changed.emit(self)

    def remove(self, pane: TerminalSession) -> None:
        """Detach ``pane`` from the tree (the caller shuts it down and deletes it)."""
        neighbours = self.sessions()
        idx = neighbours.index(pane) if pane in neighbours else 0
        parent = pane.parentWidget()
        pane.hide()
        pane.setParent(None)
        if isinstance(parent, QSplitter) and parent.count() == 1:
            only = parent.widget(0)
            grand = parent.parentWidget()
            if isinstance(grand, QSplitter):
                sizes = grand.sizes()
                grand.insertWidget(grand.indexOf(parent), only)
                parent.setParent(None)
                grand.setSizes(sizes)
            else:
                self._lay.removeWidget(parent)
                parent.setParent(None)
                self._lay.addWidget(only)
            parent.deleteLater()
        remaining = self.sessions()
        if not remaining:
            self.emptied.emit(self)
            return
        if pane is self.active:
            self.active = remaining[min(idx, len(remaining) - 1)]
        self._refresh_markers()
        self.active.term.setFocus()
        self.changed.emit(self)

    def focus_neighbour(self, direction: str) -> bool:
        """Move focus to the pane left/right/up/down of the active one (by geometry)."""
        cur = self.active
        c = cur.mapToGlobal(cur.rect().center())
        best, best_d = None, None
        for p in self.sessions():
            if p is cur:
                continue
            q = p.mapToGlobal(p.rect().center())
            d = QPoint(q.x() - c.x(), q.y() - c.y())
            ok = {"left": d.x() < 0 and abs(d.x()) >= abs(d.y()) / 2,
                  "right": d.x() > 0 and abs(d.x()) >= abs(d.y()) / 2,
                  "up": d.y() < 0 and abs(d.y()) >= abs(d.x()) / 2,
                  "down": d.y() > 0 and abs(d.y()) >= abs(d.x()) / 2}[direction]
            if ok:
                dist = d.x() ** 2 + d.y() ** 2
                if best_d is None or dist < best_d:
                    best, best_d = p, dist
        if best is None:
            return False
        best.term.setFocus()
        self._on_focus(best)
        return True
