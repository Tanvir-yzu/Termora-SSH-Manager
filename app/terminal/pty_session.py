"""A ConPTY-backed child process with background reader and writer threads.

The GUI thread never touches the pseudo console pipes directly: output is read on a reader thread
and delivered with a queued Qt signal; input is queued and written on a writer thread, so a child
that stops reading (or a huge paste) can never freeze the interface. Every child is placed in the
application's kill-on-close Job Object (see :mod:`app.terminal.jobs`) so it cannot be orphaned.
"""
from __future__ import annotations

import logging
import queue
import subprocess
import sys
import threading
import time

from PySide6.QtCore import QObject

from app.core.logging_setup import redact
from app.terminal.engine.engine_interface import BackendSession
from app.terminal.jobs import ProcessJob, session_job

log = logging.getLogger(__name__)

_STOP = object()


class PtySession(BackendSession):
    """The Python terminal engine's session (pywinpty / ptyprocess). Signals come from BackendSession."""

    engine_name = "python"

    def __init__(self, parent: QObject | None = None, job: ProcessJob | None = None):
        super().__init__(parent)
        self._proc = None
        self._reader_thread: threading.Thread | None = None
        self._writer_thread: threading.Thread | None = None
        self._writes: queue.Queue = queue.Queue()
        self._closing = False
        self._job = job
        self.pid: int | None = None
        self.in_job = False

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.isalive()

    def start(self, args: list[str], env: dict[str, str], cols: int, rows: int, cwd: str | None = None) -> None:
        from app.terminal.ptyproc import PtyProcess

        if self.running:
            raise RuntimeError("session already running")
        self._closing = False
        log.info("PTY start: %s", redact(subprocess.list2cmdline(args)))
        proc = PtyProcess.spawn(list(args), cwd=cwd, env=env, dimensions=(max(2, rows), max(10, cols)))
        self._proc = proc
        self.pid = getattr(proc, "pid", None)
        self.in_job = (self._job or session_job()).assign(self.pid)
        if not self.in_job and sys.platform == "win32":   # Linux: the pty hangs up the shell on exit instead
            log.warning("Terminal process %s could not be added to the cleanup job", self.pid)
        self._writes = queue.Queue()
        self._reader_thread = threading.Thread(target=self._reader, args=(proc,), daemon=True, name="pty-reader")
        self._writer_thread = threading.Thread(target=self._writer, args=(proc, self._writes), daemon=True,
                                               name="pty-writer")
        self._reader_thread.start()
        self._writer_thread.start()

    # -- threads ------------------------------------------------------------------------------------
    def _reader(self, proc) -> None:
        while True:
            try:
                data = proc.read(65536)
            except EOFError:
                break
            except Exception as e:  # noqa: BLE001  # pragma: no cover - platform specific
                log.debug("PTY read error: %s", e)
                break
            if data:
                self.data_received.emit(data)
        deadline = time.monotonic() + 2
        while proc.isalive() and time.monotonic() < deadline:
            time.sleep(0.05)
        code = proc.exitstatus
        if not self._closing and proc is self._proc:
            self.exited.emit(code)

    @staticmethod
    def _writer(proc, writes: queue.Queue) -> None:
        while True:
            item = writes.get()
            if item is _STOP:
                return
            try:
                if proc.isalive():
                    proc.write(item)
            except Exception as e:  # noqa: BLE001  # pragma: no cover
                log.debug("PTY write failed: %s", e)

    # -- API (GUI thread) ---------------------------------------------------------------------------
    def write(self, text: str) -> None:
        if self._proc is not None and text:
            self._writes.put(text)

    def resize(self, cols: int, rows: int) -> None:
        if self._proc is not None and self._proc.isalive():
            try:
                self._proc.setwinsize(max(2, rows), max(10, cols))
            except Exception as e:  # noqa: BLE001  # pragma: no cover
                log.debug("PTY resize failed: %s", e)

    def close(self, wait: float = 3.0) -> None:
        """Terminate the child and stop both threads. Safe to call repeatedly."""
        self._closing = True
        proc, self._proc = self._proc, None
        self._writes.put(_STOP)
        if proc is not None:
            try:
                if proc.isalive():
                    proc.terminate(force=True)
            except Exception as e:  # noqa: BLE001  # pragma: no cover
                log.debug("PTY terminate failed: %s", e)
        for t in (self._reader_thread, self._writer_thread):
            if t is not None:
                t.join(wait)
        self._reader_thread = self._writer_thread = None
