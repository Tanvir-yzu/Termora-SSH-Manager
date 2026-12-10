"""Transfer queue for device file transfers (upload = push, download = pull).

* jobs run through ``run_task`` with at most ``concurrency`` running per device;
* **pause** stops the *queue* (no new job starts; running ones finish). ADB cannot pause or resume an
  individual ``push``/``pull`` mid-file, so per-transfer pause is intentionally not offered;
* cancel terminates the adb process; partial files created by the transfer are removed;
* failed / cancelled jobs can be retried; every finished job is written to the transfer history.
"""
from __future__ import annotations

import itertools
import logging
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.android.adb import AdbError
from app.workers.tasks import TaskHandle, run_task

log = logging.getLogger(__name__)

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"
ACTIVE = (QUEUED, RUNNING)
_ids = itertools.count(1)


@dataclass
class TransferJob:
    direction: str                 # upload | download
    serial: str
    device_name: str
    source: str                    # local path (upload) or device path (download)
    target_folder: str             # device folder (upload) or local folder (download)
    target_name: str | None = None  # rename on arrival ("Keep both")
    id: int = field(default_factory=lambda: next(_ids))
    status: str = QUEUED
    done: int | None = None
    total: int | None = None
    elapsed: float = 0.0
    message: str = ""
    result: str = ""
    handle: TaskHandle | None = None

    @property
    def name(self) -> str:
        base = Path(self.source).name if self.direction == "upload" else self.source.rstrip("/").rsplit("/", 1)[-1]
        return self.target_name or base

    @property
    def fraction(self) -> float | None:
        if self.total and self.done is not None:
            return max(0.0, min(1.0, self.done / self.total))
        return None


class TransferQueue(QObject):
    changed = Signal(object)        # TransferJob (status / progress)
    finished = Signal(object)       # TransferJob reached done / failed / cancelled
    drained = Signal()              # nothing queued or running any more

    def __init__(self, files_service_getter, repo, settings, parent: QObject | None = None):
        super().__init__(parent)
        self._files = files_service_getter      # callable → DeviceFileService (the adb path may change)
        self.repo = repo
        self.settings = settings
        self.jobs: list[TransferJob] = []
        self.paused = False
        self._closed = False

    # -- queries ---------------------------------------------------------------------------------------------
    def active_count(self) -> int:
        return sum(1 for j in self.jobs if j.status in ACTIVE)

    def running(self, serial: str | None = None) -> list[TransferJob]:
        return [j for j in self.jobs if j.status == RUNNING and (serial is None or j.serial == serial)]

    def concurrency(self) -> int:
        return max(1, min(4, int(self.settings.get("adb_transfer_concurrency") or 2)))

    # -- control ---------------------------------------------------------------------------------------------
    def add(self, job: TransferJob) -> TransferJob:
        self.jobs.append(job)
        self.changed.emit(job)
        self._pump()
        return job

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if not paused:
            self._pump()

    def cancel(self, job: TransferJob) -> None:
        if job.status == QUEUED:
            job.status = CANCELLED
            job.message = "Cancelled before it started"
            self._record(job)
            self.changed.emit(job)
            self.finished.emit(job)
        elif job.status == RUNNING and job.handle is not None:
            job.handle.cancel_event.set()           # the service terminates adb and cleans up

    def cancel_all(self) -> None:
        for j in list(self.jobs):
            if j.status in ACTIVE:
                self.cancel(j)

    def retry(self, job: TransferJob) -> None:
        if job.status in (FAILED, CANCELLED):
            job.status, job.message, job.done, job.handle = QUEUED, "", None, None
            self.changed.emit(job)
            self._pump()

    def clear_finished(self) -> None:
        self.jobs = [j for j in self.jobs if j.status in ACTIVE]

    def shutdown(self) -> None:
        self._closed = True
        self.cancel_all()

    def device_gone(self, serial: str) -> None:
        """A device disconnected: queued jobs for it fail instead of waiting forever."""
        for j in self.jobs:
            if j.serial == serial and j.status == QUEUED:
                j.status, j.message = FAILED, "The device disconnected"
                self._record(j)
                self.changed.emit(j)
                self.finished.emit(j)

    # -- engine ----------------------------------------------------------------------------------------------
    def _pump(self) -> None:
        if self.paused or self._closed:
            return
        limit = self.concurrency()
        for job in self.jobs:
            if job.status != QUEUED:
                continue
            if len(self.running(job.serial)) >= limit:
                continue
            self._start(job)

    def _start(self, job: TransferJob) -> None:
        files = self._files()
        job.status = RUNNING
        job.message = ""
        if job.direction == "upload":
            fn, kw = files.push, {"remote_name": job.target_name}
        else:
            fn, kw = files.pull, {"dest_name": job.target_name}

        def progress(p: dict) -> None:
            job.done, job.total, job.elapsed = p.get("done"), p.get("total"), p.get("elapsed") or 0.0
            self.changed.emit(job)

        def done(path: str) -> None:
            job.status, job.result = DONE, path
            if job.total is not None:
                job.done = job.total
            self._finish(job)

        def failed(e: BaseException) -> None:
            cancelled = isinstance(e, AdbError) and e.kind == AdbError.CANCELLED
            job.status = CANCELLED if cancelled else FAILED
            job.message = "Cancelled" if cancelled else (getattr(e, "user_message", "") or str(e))
            self._finish(job)

        job.handle = run_task(fn, job.serial, job.source, job.target_folder, on_done=done, on_error=failed,
                              on_progress=progress, context=self, **kw)
        self.changed.emit(job)

    def _finish(self, job: TransferJob) -> None:
        self._record(job)
        self.changed.emit(job)
        self.finished.emit(job)
        self._pump()
        if not self.active_count():
            self.drained.emit()

    def _record(self, job: TransferJob) -> None:
        if job.direction == "upload":
            local, remote = job.source, job.result or f"{job.target_folder.rstrip('/')}/{job.name}"
        else:
            local, remote = job.result or str(Path(job.target_folder) / job.name), job.source
        try:
            self.repo.log_transfer(job.serial, job.device_name, job.direction, local, remote, job.total,
                                   job.status, job.message)
        except Exception as e:  # noqa: BLE001 - history is informational (db may be closing)
            log.debug("Transfer history not written: %s", e)
