"""Terminal Session Manager: owns every PTY session the terminal module starts.

Layering::

    TerminalView (PySide6 widget, VT rendering)   app/terminal/terminal_widget.py
        |
    TerminalSessionManager (this module)          one registry for local and SSH sessions
        |
    PtySession (ConPTY backend, I/O threads)      app/terminal/pty_session.py
        |
    cmd.exe / powershell.exe / pwsh.exe / ssh.exe

Each pane gets its own :class:`PtySession` (separate process, pseudo console, screen and input
tracker), so sessions are fully independent. The manager keeps track of them for counting and for a
guaranteed shutdown, and every process joins the kill-on-close Job Object so nothing survives the
application even if it crashes.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject

from app.terminal.jobs import ProcessJob, session_job
from app.terminal.pty_session import PtySession

log = logging.getLogger(__name__)


class TerminalSessionManager(QObject):
    def __init__(self, parent: QObject | None = None, job: ProcessJob | None = None):
        super().__init__(parent)
        self.job = job or session_job()
        self._sessions: list[PtySession] = []

    def create(self, owner: QObject) -> PtySession:
        session = PtySession(owner, job=self.job)
        self._sessions.append(session)
        return session

    def release(self, session: PtySession) -> None:
        """Close ``session`` (if still running) and forget it."""
        try:
            session.close(wait=2)
        except RuntimeError:   # underlying QObject already deleted
            pass
        if session in self._sessions:
            self._sessions.remove(session)

    def sessions(self) -> list[PtySession]:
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
