"""Real-time logcat streaming (``adb logcat -v threadtime``) with batched delivery to the GUI.

A reader thread parses lines into :class:`LogEntry` and queues them; a GUI timer drains the queue
every 150 ms and emits one ``entries`` signal per batch, so a chatty device cannot flood the event
loop. The adb process is put in the cleanup job and terminated on ``stop()``.
"""
from __future__ import annotations

import collections
import logging
import threading

from PySide6.QtCore import QObject, QTimer, Signal

from app.android.adb import Adb, AdbError
from app.android.models import LogEntry
from app.android.parsers import parse_logcat_line
from app.core import process

log = logging.getLogger(__name__)

MAX_QUEUE = 20000


class LogcatStream(QObject):
    entries = Signal(list)          # list[LogEntry]
    stopped = Signal(str)           # reason ("" when stopped by the user)

    def __init__(self, adb: Adb, parent: QObject | None = None):
        super().__init__(parent)
        self.adb = adb
        self.proc = None
        self.serial = ""
        self._queue: collections.deque[LogEntry] = collections.deque(maxlen=MAX_QUEUE)
        self._lock = threading.Lock()
        self._user_stop = False
        self._ended: str | None = None
        self.timer = QTimer(self, interval=150)
        self.timer.timeout.connect(self._drain)

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, serial: str, tail: int = 500) -> None:
        self.stop()
        self.serial = serial
        self._user_stop = False
        self._ended = None
        args = ["logcat", "-v", "threadtime"] + (["-T", str(int(tail))] if tail else [])
        self.proc = self.adb.popen(args, serial)
        try:
            from app.terminal.jobs import session_job
            session_job().assign(self.proc.pid)
        except Exception:  # noqa: BLE001
            pass
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="logcat-reader").start()
        self.timer.start()

    def _read(self, proc) -> None:
        last: LogEntry | None = None
        try:
            for line in proc.stdout:
                e = parse_logcat_line(line)
                if e is None:
                    text = line.rstrip("\r\n")
                    if not text or text.startswith("--------- beginning of"):
                        continue
                    if last is not None:          # continuation of a multi-line message
                        e = LogEntry(last.date, last.time, last.pid, last.tid, last.level, last.tag, text)
                    else:
                        continue
                last = e
                with self._lock:
                    self._queue.append(e)
        except (OSError, ValueError):
            pass
        proc.wait()
        err = ""
        try:
            err = (proc.stderr.read() or "").strip() if proc.stderr else ""
        except (OSError, ValueError):
            pass
        self._ended = err or "logcat ended (device disconnected?)"

    def _drain(self) -> None:
        with self._lock:
            batch = list(self._queue)
            self._queue.clear()
        if batch:
            self.entries.emit(batch)
        if self._ended is not None and not self.running:
            reason = "" if self._user_stop else self._ended
            self._ended = None
            self.timer.stop()
            self.proc = None
            self.stopped.emit(reason)

    def stop(self) -> None:
        if self.proc is not None:
            self._user_stop = True
            process.terminate(self.proc)
            self.proc = None
            self.timer.stop()
            with self._lock:
                self._queue.clear()

    def clear_device_buffer(self, serial: str) -> None:
        """``adb logcat -c`` (blocking; run from a worker)."""
        r = self.adb.run(["logcat", "-c"], serial, timeout=15)
        if r.returncode != 0:
            raise AdbError((r.stderr or "Could not clear the log buffer").strip())
