"""Settings → Terminal → Engine: choose the Python, Rust or Auto terminal engine.

Edits are pending until **Apply**; the choice only affects terminal sessions opened afterwards (open
panes keep their engine, see app/terminal/engine/engine_manager.py). Health checks that start a test
process run on the worker pool, never on the GUI thread.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QFormLayout, QFrame, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QRadioButton, QScrollArea, QSizePolicy,
                               QVBoxLayout, QWidget)

from app.terminal.engine import config as engine_config
from app.terminal.engine.config import ENGINE_AUTO, ENGINE_PYTHON, ENGINE_RUST, TerminalEngineConfig
from app.terminal.engine.engine_interface import EngineHealth
from app.terminal.engine.engine_manager import ENGINE_TITLES, TerminalEngineManager
from app.ui.components.widgets import button, label, repolish, show_error

log = logging.getLogger(__name__)

CARDS = (
    (ENGINE_PYTHON, "Python Engine", "Existing compatible terminal backend (pywinpty / ptyprocess, pyte)."),
    (ENGINE_RUST, "Rust Engine", "Native terminal backend: Rust PTY, process and I/O management."),
    (ENGINE_AUTO, "Auto Mode", "Automatically choose an available backend: Rust when it is installed and "
                               "healthy, otherwise Python."),
)
PILL_STATE = {"healthy": "ok", "unhealthy": "bad", "unavailable": "warn", "checking": "todo"}


class EngineCard(QFrame):
    clicked = Signal(str)

    def __init__(self, engine: str, title: str, description: str, group: QButtonGroup):
        super().__init__()
        self.engine = engine
        self.setObjectName("EngineCard")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.radio = QRadioButton(title)
        self.radio.setObjectName("EngineTitle")
        self.radio.setAccessibleName(title)
        group.addButton(self.radio)
        self.pill = QLabel("…")
        self.pill.setObjectName("SetupPill")
        top.addWidget(self.radio)
        top.addStretch(1)
        top.addWidget(self.pill)
        lay.addLayout(top)
        self.description = label(description, "muted", wrap=True)
        self.version = label("", "subtle", wrap=True)
        self.detail = label("", "subtle", wrap=True)
        self.detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        for w in (self.description, self.version, self.detail):
            lay.addWidget(w)
        lay.addStretch(1)

    def mousePressEvent(self, e) -> None:  # noqa: N802 - Qt naming
        if e.button() == Qt.LeftButton:
            self.radio.setChecked(True)
        super().mousePressEvent(e)

    def set_selected(self, on: bool) -> None:
        if self.property("selected") != on:
            self.setProperty("selected", on)
            repolish(self)

    def set_status(self, status: str, text: str) -> None:
        self.pill.setText(text)
        self.pill.setProperty("state", PILL_STATE.get(status, "todo"))
        repolish(self.pill)


class TerminalEngineSettings(QWidget):
    """The Settings tab. ``engines`` is the app's :class:`TerminalEngineManager`."""

    applied = Signal(object)          # TerminalEngineConfig

    def __init__(self, ctx, shell=None, engines: TerminalEngineManager | None = None):
        super().__init__()
        self.ctx = ctx
        self.shell = shell
        self.engines: TerminalEngineManager = engines or ctx.terminal_engines
        self._health: dict[str, EngineHealth] = {}
        self._checking = False
        self._loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        body = QWidget()
        body.setObjectName("ScrollContent")
        v = QVBoxLayout(body)
        v.setContentsMargins(28, 20, 28, 24)
        v.setSpacing(14)
        scroll.setWidget(body)
        outer.addWidget(scroll)

        title = label("Terminal Engine", "h2")
        title.setStyleSheet("font-size: 13pt; font-weight: 700;")
        v.addWidget(title)
        v.addWidget(label("Choose which engine runs new terminal sessions. Sessions that are already open keep "
                          "the engine they started with.", "muted", wrap=True))

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.cards: dict[str, EngineCard] = {}
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        for engine, name, desc in CARDS:
            card = EngineCard(engine, name, desc, self.group)
            card.radio.toggled.connect(lambda on, e=engine: on and self._on_engine_picked(e))
            self.cards[engine] = card
        self._columns = 0
        self._layout_cards(3)
        v.addLayout(self.grid)

        self.selected_label = label("", None, wrap=True)
        self.selected_label.setObjectName("EngineSelectedIndicator")
        self.selected_label.setStyleSheet("font-weight: 600;")
        self.sessions_label = label("", "muted", wrap=True)
        self.warning_label = label("", None, wrap=True)
        self.warning_label.setStyleSheet("color: #e5a50a;")
        self.warning_label.hide()
        for w in (self.selected_label, self.sessions_label, self.warning_label):
            v.addWidget(w)

        box = QGroupBox("Options")
        form = QFormLayout(box)
        form.setVerticalSpacing(10)
        form.setHorizontalSpacing(18)
        from app.terminal.profiles import available_local_profiles
        self.default_shell = QComboBox()
        for prof in available_local_profiles():
            self.default_shell.addItem(prof.title, prof.kind)
        self.default_shell.setAccessibleName("Default shell")
        self.fallback = QCheckBox("Enable Python fallback if Rust fails")
        self.fallback.setToolTip("When the Rust engine cannot start a session, start it with the Python engine "
                                 "instead (you will see a notice in the pane). Running sessions are never moved.")
        self.rust_enabled = QCheckBox("Enable the Rust engine (when off, Auto mode always uses Python)")
        self.native_ssh = QCheckBox("Use the native Rust SSH client for SSH terminals (experimental)")
        self.native_ssh.setToolTip(
            "SSH panes that run on the Rust engine connect with Termora's built-in SSH client instead of ssh.exe.\n"
            "Host keys are checked against the same known_hosts file. Password, key and agent login are\n"
            "supported; ssh_config options, jump hosts and keyboard-interactive login are not (use OpenSSH).")
        form.addRow("Default shell", self.default_shell)
        form.addRow("", self.fallback)
        form.addRow("", self.rust_enabled)
        form.addRow("", self.native_ssh)
        v.addWidget(box)

        self.btn_check = button("Run health check", "refresh", tooltip="Start a short test session with each engine",
                                on_click=self.refresh_health)
        self.btn_reset = button("Reset to defaults", on_click=self.reset_to_defaults)
        self.btn_apply = button("Apply", "check", "primary", on_click=self.apply)
        self.dirty_label = label("", "subtle")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.btn_check)
        row.addStretch(1)
        row.addWidget(self.dirty_label)
        row.addWidget(self.btn_reset)
        row.addWidget(self.btn_apply)
        v.addLayout(row)
        v.addStretch(1)

        for sig in (self.default_shell.currentIndexChanged, self.fallback.toggled, self.rust_enabled.toggled,
                    self.native_ssh.toggled):
            sig.connect(lambda *_: self._changed())
        self.engines.health_changed.connect(self._on_health)
        self.load()

    # -- layout -------------------------------------------------------------------------------------------
    def _layout_cards(self, columns: int) -> None:
        if columns == self._columns:
            return
        self._columns = columns
        for card in self.cards.values():
            self.grid.removeWidget(card)
        for i, card in enumerate(self.cards.values()):
            self.grid.addWidget(card, i // columns, i % columns)
        for c in range(3):
            self.grid.setColumnStretch(c, 1 if c < columns else 0)

    def resizeEvent(self, e) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(e)
        self._layout_cards(3 if self.width() >= 760 else 1)

    def showEvent(self, e) -> None:  # noqa: N802 - Qt naming
        super().showEvent(e)
        self._update_sessions()
        if not self._health and not self._checking:
            self.refresh_health()

    # -- state ----------------------------------------------------------------------------------------------
    def selected_engine(self) -> str:
        for engine, card in self.cards.items():
            if card.radio.isChecked():
                return engine
        return ENGINE_AUTO

    def pending_config(self) -> TerminalEngineConfig:
        return TerminalEngineConfig(self.selected_engine(), self.fallback.isChecked(), self.rust_enabled.isChecked(),
                                    self.default_shell.currentData() or "powershell", self.native_ssh.isChecked())

    def load(self, cfg: TerminalEngineConfig | None = None) -> None:
        """Show ``cfg`` (default: the saved settings) in the form."""
        self._loading = True
        try:
            saved = cfg or self.engines.config()
            self.cards[saved.engine].radio.setChecked(True)
            i = self.default_shell.findData(saved.default_shell)
            self.default_shell.setCurrentIndex(max(0, i))
            self.fallback.setChecked(saved.fallback_enabled)
            self.rust_enabled.setChecked(saved.rust_engine_enabled)
            self.native_ssh.setChecked(saved.native_ssh)
        finally:
            self._loading = False
        self._changed()

    def is_dirty(self) -> bool:
        return self.pending_config() != self.engines.config()

    def _on_engine_picked(self, _engine: str) -> None:
        self._changed()

    def _changed(self) -> None:
        if self._loading:
            return
        pending = self.pending_config()
        for engine, card in self.cards.items():
            card.set_selected(engine == pending.engine)
        dirty = self.is_dirty()
        self.btn_apply.setEnabled(dirty)
        self.dirty_label.setText("Unsaved changes" if dirty else "")
        self._update_summary()

    def _update_summary(self) -> None:
        pending = self.pending_config()
        sel = self.engines.select(pending)
        if sel.error:
            self.selected_label.setText(f"Selected: {ENGINE_TITLES[pending.engine]} — new sessions will not start.")
            self.warning_label.setText(sel.error)
            self.warning_label.show()
        else:
            used = ENGINE_TITLES[sel.engine]
            text = f"Selected: {ENGINE_TITLES[pending.engine]}"
            if pending.engine != sel.engine:
                text += f" → new sessions use the {used} engine"
            self.selected_label.setText(text)
            self.warning_label.setVisible(sel.fallback)
            self.warning_label.setText(sel.reason if sel.fallback else "")
        auto = self.cards[ENGINE_AUTO]
        auto_sel = self.engines.select(TerminalEngineConfig(ENGINE_AUTO, pending.fallback_enabled,
                                                            pending.rust_engine_enabled, pending.default_shell))
        auto.set_status("healthy", f"Uses {ENGINE_TITLES[auto_sel.engine]}")
        auto.detail.setText(auto_sel.reason)
        rust_mod = self.engines.backend(ENGINE_RUST)
        ssh_ok = (pending.rust_engine_enabled and getattr(rust_mod, "is_available", lambda: False)()
                  and hasattr(rust_mod._load(), "SshSession"))
        self.native_ssh.setEnabled(bool(ssh_ok) or self.native_ssh.isChecked())
        rust_card = self.cards[ENGINE_RUST]
        rust_card.setProperty("disabled", not pending.rust_engine_enabled)
        repolish(rust_card)

    def _update_sessions(self) -> None:
        page = self.shell.pages.get("terminal") if self.shell is not None and hasattr(self.shell, "pages") else None
        counts = page.manager.engine_counts() if page is not None and hasattr(page, "manager") else {}
        if counts:
            parts = [f"{n} {ENGINE_TITLES.get(e, e)}" for e, n in sorted(counts.items())]
            self.sessions_label.setText("Open sessions: " + ", ".join(parts) + " (they keep their engine)")
        else:
            self.sessions_label.setText("No terminal sessions are open.")

    # -- health ----------------------------------------------------------------------------------------------
    def _show_health(self, health: dict[str, EngineHealth]) -> None:
        for engine in (ENGINE_PYTHON, ENGINE_RUST):
            h = health.get(engine) or self.engines.health(engine)
            card = self.cards[engine]
            card.set_status(h.status, {"healthy": "Healthy", "unhealthy": "Unhealthy",
                                       "unavailable": "Unavailable"}[h.status])
            facts = ", ".join(str(v) for k, v in h.facts.items() if k in ("pty", "emulator")) if h.facts else ""
            card.version.setText(f"Version {h.version}" + (f" · {facts}" if facts else "") if h.version else
                                 "Not installed")
            card.detail.setText(h.detail)
        self._update_summary()

    def refresh_health(self) -> None:
        """Deep health check on the worker pool (starts one short test session per engine)."""
        if self._checking:
            return
        self._checking = True
        self.btn_check.setEnabled(False)
        self._show_health({e: self.engines.health(e) for e in (ENGINE_PYTHON, ENGINE_RUST)})   # cheap, cached
        for engine in (ENGINE_PYTHON, ENGINE_RUST):
            self.cards[engine].set_status("checking", "Checking…")
        from app.workers.tasks import run_task
        run_task(self.engines.refresh_health, deep=True, on_done=self._health_done, on_error=self._health_failed,
                 context=self)

    def _health_done(self, result: dict[str, EngineHealth]) -> None:
        self._checking = False
        self.btn_check.setEnabled(True)
        self._health = dict(result)
        self._show_health(self._health)

    def _health_failed(self, e: BaseException) -> None:
        self._checking = False
        self.btn_check.setEnabled(True)
        log.warning("Terminal engine health check failed: %s", e)
        self._show_health({})

    def _on_health(self, result) -> None:
        if not self._checking:
            self._health = dict(result)
            self._show_health(self._health)

    # -- actions ---------------------------------------------------------------------------------------------
    def apply(self) -> bool:
        cfg = self.pending_config()
        try:
            self.engines.save_config(cfg)
        except Exception as e:  # noqa: BLE001
            show_error(self, "Terminal engine", e)
            return False
        for key in (engine_config.KEY_ENGINE, engine_config.KEY_FALLBACK, engine_config.KEY_RUST_ENABLED,
                    engine_config.KEY_DEFAULT_SHELL, engine_config.KEY_NATIVE_SSH):
            self.ctx.bus.settings_changed.emit(key)
        self._changed()
        self._update_sessions()
        self.applied.emit(cfg)
        self.ctx.bus.toast.emit(f"Terminal engine set to {ENGINE_TITLES[cfg.engine]}. New sessions will use it; "
                                "open sessions keep their engine.", "success")
        return True

    def reset_to_defaults(self) -> None:
        """Put the defaults in the form (Auto, fallback on, Rust on); the shell is left as it is. Click Apply."""
        d = engine_config.DEFAULTS
        self.load(TerminalEngineConfig(d[engine_config.KEY_ENGINE], d[engine_config.KEY_FALLBACK],
                                       d[engine_config.KEY_RUST_ENABLED],
                                       self.default_shell.currentData() or "powershell",
                                       d[engine_config.KEY_NATIVE_SSH]))
