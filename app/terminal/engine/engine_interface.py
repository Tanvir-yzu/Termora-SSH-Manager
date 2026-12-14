"""The contract every terminal engine implements.

Two levels:

* :class:`TerminalBackend` – one per engine (Python, Rust): availability, version, health and a
  factory for sessions.
* :class:`BackendSession` – one per terminal pane: a ``QObject`` with the exact API the existing
  terminal pane already uses (``start / write / resize / close / running / pid``).

Reading is *push based*: each session reads on its own background thread and delivers output via the
``data_received`` signal (queued onto the GUI thread). A pull-style ``read()`` on the GUI thread
would have to block, so the "read" half of the contract is that signal plus ``exited``.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from app.terminal.jobs import ProcessJob


@dataclass
class EngineHealth:
    """Result of :meth:`TerminalBackend.health_check`."""

    engine: str
    available: bool
    healthy: bool
    version: str = ""
    detail: str = ""                 # human readable reason / summary shown in Settings
    facts: dict = field(default_factory=dict)

    @property
    def status(self) -> str:
        if not self.available:
            return "unavailable"
        return "healthy" if self.healthy else "unhealthy"


class BackendSession(QObject):
    """A single PTY child process. Subclasses must emit the two signals from any thread."""

    data_received = Signal(str)
    exited = Signal(object)          # exit code (int) or None

    engine_name: str = ""

    @property
    @abstractmethod
    def running(self) -> bool: ...

    @abstractmethod
    def start(self, args: list[str], env: dict[str, str], cols: int, rows: int, cwd: str | None = None) -> None:
        """Spawn ``args`` in a new pseudo terminal. Raises on failure (nothing was started)."""

    @abstractmethod
    def write(self, text: str) -> None:
        """Queue keystrokes for the child; never blocks the caller."""

    @abstractmethod
    def resize(self, cols: int, rows: int) -> None: ...

    @abstractmethod
    def close(self, wait: float = 3.0) -> None:
        """Terminate the child and stop all threads. Safe to call repeatedly."""


class TerminalBackend(ABC):
    name: str = ""
    display_name: str = ""

    def initialize(self) -> EngineHealth:
        """Load the engine (import modules) and report what was found. Cheap; no process is started."""
        return self.health_check(deep=False)

    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    def get_version(self) -> str: ...

    @abstractmethod
    def health_check(self, deep: bool = False) -> EngineHealth:
        """``deep=True`` additionally starts a short real PTY session (run it off the GUI thread)."""

    @abstractmethod
    def create_session(self, parent: QObject | None, job: ProcessJob | None) -> BackendSession: ...

    def shutdown(self) -> None:
        """Release engine-wide resources. Sessions are closed by their owners."""
