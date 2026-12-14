"""The Python terminal engine: the existing pywinpty (Windows ConPTY) / ptyprocess (Unix) sessions.

This wraps :class:`app.terminal.pty_session.PtySession` unchanged; it is always the fallback.
"""
from __future__ import annotations

import importlib.metadata
import sys

from PySide6.QtCore import QObject

from app.terminal.engine.engine_interface import (
    BackendSession,
    EngineHealth,
    TerminalBackend,
)
from app.terminal.jobs import ProcessJob

_PTY_DIST = "pywinpty" if sys.platform == "win32" else "ptyprocess"


class PythonBackend(TerminalBackend):
    name = "python"
    display_name = "Python Engine"

    def __init__(self) -> None:
        self._error = ""

    def _import(self) -> bool:
        try:
            from app.terminal import ptyproc  # noqa: F401 - imports winpty / ptyprocess
        except Exception as e:  # noqa: BLE001 - report any import problem as "unavailable"
            self._error = f"{_PTY_DIST} could not be loaded: {e}"
            return False
        self._error = ""
        return True

    def is_available(self) -> bool:
        return self._import()

    def get_version(self) -> str:
        try:
            return f"{_PTY_DIST} {importlib.metadata.version(_PTY_DIST)}"
        except importlib.metadata.PackageNotFoundError:
            return _PTY_DIST          # frozen builds may not ship dist-info

    def health_check(self, deep: bool = False) -> EngineHealth:
        ok = self.is_available()
        health = EngineHealth(self.name, ok, ok, self.get_version() if ok else "",
                              "Existing compatible terminal backend." if ok else self._error,
                              {"pty": "conpty (pywinpty)" if sys.platform == "win32" else "ptyprocess",
                               "emulator": "pyte"})
        if ok and deep:
            from app.terminal.engine.selftest import run_python_self_test
            passed, detail = run_python_self_test()
            health.healthy = passed
            health.detail = detail
        return health

    def create_session(self, parent: QObject | None, job: ProcessJob | None) -> BackendSession:
        from app.terminal.pty_session import PtySession

        return PtySession(parent, job=job)
