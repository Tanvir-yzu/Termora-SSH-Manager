"""Fake engines for engine-manager tests (no processes are started)."""
from __future__ import annotations

from PySide6.QtCore import QObject

from app.terminal.engine.engine_interface import (
    BackendSession,
    EngineHealth,
    TerminalBackend,
)


class FakeSettings(dict):
    def get(self, key, default=None):
        return super().get(key, default)

    def set(self, key, value):
        self[key] = value


class FakeSession(BackendSession):
    def __init__(self, engine: str, parent=None, fail_start: Exception | None = None):
        super().__init__(parent)
        self.engine_name = engine
        self.fail_start = fail_start
        self.started_with = None
        self.writes: list[str] = []
        self.closed = False
        self._running = False
        self.pid = 1234

    @property
    def running(self) -> bool:
        return self._running

    def start(self, args, env, cols, rows, cwd=None):
        if self.fail_start:
            raise self.fail_start
        self.started_with = (list(args), cols, rows, cwd)
        self._running = True

    def write(self, text):
        self.writes.append(text)

    def resize(self, cols, rows):
        pass

    def close(self, wait=3.0):
        self.closed = True
        self._running = False


class FakeBackend(TerminalBackend):
    def __init__(self, name: str, available: bool = True, healthy: bool = True,
                 fail_start: Exception | None = None):
        self.name = name
        self.available = available
        self.healthy = healthy
        self.fail_start = fail_start
        self.sessions: list[FakeSession] = []
        self.deep_checks = 0

    def is_available(self) -> bool:
        return self.available

    def get_version(self) -> str:
        return "9.9" if self.available else ""

    def health_check(self, deep: bool = False) -> EngineHealth:
        if deep:
            self.deep_checks += 1
        return EngineHealth(self.name, self.available, self.available and self.healthy, self.get_version(),
                            "" if self.available else f"{self.name} missing")

    def create_session(self, parent: QObject | None, job) -> FakeSession:
        s = FakeSession(self.name, parent, self.fail_start)
        self.sessions.append(s)
        return s
