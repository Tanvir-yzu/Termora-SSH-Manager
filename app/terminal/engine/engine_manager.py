"""Chooses the terminal engine for each *new* session.

Rules (see docs/TERMINAL_ENGINE_SELECTOR.md):

* **python** – always the existing engine.
* **rust**   – the native engine; if it is unavailable, the Python engine is used only when the
  fallback is enabled, otherwise the session fails with a clear message.
* **auto**   – Rust when it is enabled, installed, version-compatible and has not failed in this
  run; otherwise Python.

The choice is made once per pane, when the pane is created. Changing the setting never touches
sessions that are already open, and a session is never restarted or re-run behind the user's back.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal

from app.terminal.engine import config as engine_config
from app.terminal.engine.config import (
    ENGINE_AUTO,
    ENGINE_PYTHON,
    ENGINE_RUST,
    TerminalEngineConfig,
)
from app.terminal.engine.engine_interface import EngineHealth, TerminalBackend
from app.terminal.engine.python_backend import PythonBackend
from app.terminal.engine.rust_backend import RustBackend

log = logging.getLogger(__name__)

ENGINE_TITLES = {ENGINE_PYTHON: "Python", ENGINE_RUST: "Rust", ENGINE_AUTO: "Auto"}


@dataclass(frozen=True)
class EngineSelection:
    engine: str               # engine that will run the session: "python" | "rust"
    requested: str            # the setting: "auto" | "python" | "rust"
    reason: str               # shown in the pane tooltip / Settings
    fallback: bool = False    # True when this is not what was asked for
    allow_fallback: bool = False   # may a failed Rust start switch this session to Python?
    error: str = ""           # set when no engine may be used (Rust forced, unavailable, no fallback)


class TerminalEngineManager(QObject):
    #: Emitted (on the GUI thread) after a health refresh: dict[str, EngineHealth].
    health_changed = Signal(object)

    def __init__(self, settings, backends: dict[str, TerminalBackend] | None = None,
                 parent: QObject | None = None):
        super().__init__(parent)
        self.settings = settings
        self.backends: dict[str, TerminalBackend] = backends or {
            ENGINE_PYTHON: PythonBackend(), ENGINE_RUST: RustBackend()}
        self._failures: dict[str, str] = {}          # engine -> reason it failed in this run
        self._health: dict[str, EngineHealth] = {}
        self._lock = threading.Lock()

    # -- configuration ---------------------------------------------------------------------------------
    def config(self) -> TerminalEngineConfig:
        return engine_config.load(self.settings)

    def save_config(self, cfg: TerminalEngineConfig) -> None:
        engine_config.save(self.settings, cfg)

    def backend(self, name: str) -> TerminalBackend:
        return self.backends[name]

    # -- health ------------------------------------------------------------------------------------------
    def health(self, name: str) -> EngineHealth:
        """Last known health (shallow check on first use; never starts a process)."""
        with self._lock:
            cached = self._health.get(name)
        if cached is None:
            cached = self.backends[name].health_check(deep=False)
            with self._lock:
                self._health.setdefault(name, cached)
        failure = self._failures.get(name)
        if failure and cached.healthy:
            return EngineHealth(cached.engine, cached.available, False, cached.version,
                                f"Failed in this session: {failure}", cached.facts)
        return cached

    def refresh_health(self, deep: bool = True) -> dict[str, EngineHealth]:
        """Re-check every engine. ``deep`` starts a short test process: call it from a worker thread."""
        result = {name: b.health_check(deep=deep) for name, b in self.backends.items()}
        with self._lock:
            self._health.update(result)
            for name, h in result.items():
                if h.healthy:
                    self._failures.pop(name, None)     # a passing deep check clears an earlier failure
        self.health_changed.emit(result)
        return result

    def note_failure(self, name: str, reason: str) -> None:
        """A real session of ``name`` failed to start: Auto mode avoids it until a health check passes."""
        log.warning("Terminal engine %s failed: %s", name, reason)
        self._failures[name] = reason

    # -- selection ---------------------------------------------------------------------------------------
    def _rust_usable(self, cfg: TerminalEngineConfig) -> tuple[bool, str]:
        if not cfg.rust_engine_enabled:
            return False, "The Rust engine is turned off in Settings."
        h = self.health(ENGINE_RUST)
        if not h.available:
            return False, h.detail or "The Rust engine is not installed."
        if not h.healthy:
            return False, h.detail or "The Rust engine is not healthy."
        return True, ""

    def select(self, cfg: TerminalEngineConfig | None = None) -> EngineSelection:
        cfg = cfg or self.config()
        if cfg.engine == ENGINE_PYTHON:
            return EngineSelection(ENGINE_PYTHON, cfg.engine, "Python engine selected in Settings.")
        ok, why = self._rust_usable(cfg)
        if cfg.engine == ENGINE_RUST:
            if ok:
                return EngineSelection(ENGINE_RUST, cfg.engine, "Rust engine selected in Settings.",
                                       allow_fallback=cfg.fallback_enabled)
            if cfg.fallback_enabled:
                return EngineSelection(ENGINE_PYTHON, cfg.engine, f"Rust engine unavailable: {why} "
                                       "Using the Python engine (fallback is on).", fallback=True)
            return EngineSelection(ENGINE_RUST, cfg.engine, why, error=(
                f"The Rust terminal engine is unavailable: {why} Turn on the Python fallback or choose "
                "another engine in Settings → Terminal."))
        # auto
        if ok:
            return EngineSelection(ENGINE_RUST, cfg.engine, "Auto mode: the Rust engine is available.",
                                   allow_fallback=cfg.fallback_enabled)
        return EngineSelection(ENGINE_PYTHON, cfg.engine, f"Auto mode: {why} Using the Python engine.")

    def create_session(self, parent: QObject | None, job=None):
        from app.terminal.engine.terminal_adapter import EngineSession

        return EngineSession(self, parent, job)

    def shutdown(self) -> None:
        for b in self.backends.values():
            try:
                b.shutdown()
            except Exception as e:  # noqa: BLE001
                log.debug("Engine shutdown failed: %s", e)
