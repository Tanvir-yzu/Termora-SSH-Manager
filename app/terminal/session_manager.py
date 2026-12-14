"""Terminal Session Manager: owns every PTY session the terminal module starts.

Layering::

    TerminalView (PySide6 widget, VT rendering)   app/terminal/terminal_widget.py
        |
    TerminalSessionManager (this module)          one registry for local and SSH sessions
        |
    EngineSession (app/terminal/engine)           engine chosen per pane: Python / Rust / Auto
        |                           PtySession (Python engine)   RustPtySession (native termora_engine extension)
        |
    cmd.exe / powershell.exe / pwsh.exe / ssh.exe

Each pane gets its own session (separate process, pseudo console, screen and input tracker), so
sessions are fully independent. The manager keeps track of them for counting and for a
guaranteed shutdown, and every process joins the kill-on-close Job Object so nothing survives the
application even if it crashes.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject

from app.terminal.jobs import ProcessJob, session_job
from app.terminal.pty_session import PtySession

if TYPE_CHECKING:
    from app.terminal.engine.engine_manager import TerminalEngineManager

log = logging.getLogger(__name__)


class TerminalSessionManager(QObject):
    def __init__(self, parent: QObject | None = None, job: ProcessJob | None = None,
                 engines: TerminalEngineManager | None = None):
        super().__init__(parent)
        self.job = job or session_job()
        self.engines = engines
        self._sessions: list = []

    def create(self, owner: QObject):
        """A new session for a pane: an :class:`EngineSession` when an engine manager is configured
        (the engine is chosen now and kept for the pane's lifetime), else a Python ``PtySession``."""
        if self.engines is not None:
            session = self.engines.create_session(owner, job=self.job)
        else:
            session = PtySession(owner, job=self.job)
        self._sessions.append(session)
        return session

    def engine_counts(self) -> dict[str, int]:
        """Running sessions per engine (shown in Settings → Terminal)."""
        counts: dict[str, int] = {}
        for s in self.sessions():
            if s.running:
                name = getattr(s, "engine", None) or getattr(s, "engine_name", "python")
                counts[name] = counts.get(name, 0) + 1
        return counts

    def release(self, session) -> None:
        """Close ``session`` (if still running) and forget it."""
        try:
            session.close(wait=2)
        except RuntimeError:   # underlying QObject already deleted
            pass
        if session in self._sessions:
            self._sessions.remove(session)

    def sessions(self) -> list:
        alive = []
        for s in self._sessions:
            try:
                s.running  # noqa: B018 - touch the wrapper to detect deleted objects
                alive.append(s)
            except RuntimeError:
                pass
        self._sessions = alive
        return list(alive)

    def running_count(self) -> int:
        return sum(1 for s in self.sessions() if s.running)

    def shutdown_all(self) -> None:
        for s in self.sessions():
            try:
                s.close(wait=2)
            except Exception as e:  # noqa: BLE001 - keep closing the others
                log.debug("Closing terminal session failed: %s", e)
        self._sessions.clear()
