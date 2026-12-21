"""Long-lived background controllers driven by Qt timers.

* :class:`StatusMonitor` — periodic TCP+banner reachability probe of every
  saved server (powers online/offline indicators). No authentication.
* :class:`MonitorManager` — per-server metric collection on a configurable
  interval. Never runs two collections for the same server concurrently,
  persists snapshots, and survives connection failures.
"""
from __future__ import annotations

import logging
from datetime import datetime

from PySide6.QtCore import QObject, QTimer

from app.core.context import AppContext
from app.core.errors import SSHError
from app.models.models import MonitoringSnapshot
from app.services.monitoring_service import ProbeResult, tcp_probe
from app.workers.tasks import TaskHandle, run_task

log = logging.getLogger(__name__)

INTERVALS = (5, 10, 30, 60)
# Failures that retrying cannot fix: monitoring pauses instead of hammering the server.
PAUSE_ON = {SSHError.AUTH, SSHError.HOST_KEY_CHANGED, SSHError.HOST_KEY_UNKNOWN}


class StatusMonitor(QObject):
    def __init__(self, ctx: AppContext, parent: QObject | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.status: dict[int, ProbeResult] = {}
        self._inflight: set[int] = set()
        self._timer = QTimer(self, timeout=self.probe_all)
        ctx.bus.servers_changed.connect(self._servers_changed)
        ctx.bus.settings_changed.connect(self._settings_changed)

    def start(self) -> None:
        self._timer.start(max(15, int(self.ctx.settings.get("status_probe_interval"))) * 1000)
        QTimer.singleShot(400, self.probe_all)

    def stop(self) -> None:
        self._timer.stop()

    def _settings_changed(self, key: str) -> None:
        if key == "status_probe_interval" and self._timer.isActive():
            self.start()

    def _servers_changed(self) -> None:
        ids = {s.id for s in self.ctx.servers.list()}
        for sid in list(self.status):
            if sid not in ids:
                del self.status[sid]
        self.probe_all()

    def probe_all(self) -> None:
        for s in self.ctx.servers.list():
            self.probe(s.id, s.host, s.port)

    def probe(self, server_id: int, host: str, port: int) -> None:
        if server_id in self._inflight:
            return
        self._inflight.add(server_id)

        def done(res: ProbeResult) -> None:
            self._inflight.discard(server_id)
            self.status[server_id] = res
            self.ctx.bus.server_status.emit(server_id, res)

        def failed(_e: BaseException) -> None:
            self._inflight.discard(server_id)

        run_task(tcp_probe, host, port, 5.0, on_done=done, on_error=failed, context=self)

    def state(self, server_id: int) -> str:
        r = self.status.get(server_id)
        if r is None:
            return "unknown"
        return "online" if r.online else "offline"

    def counts(self) -> tuple[int, int]:
        online = sum(1 for r in self.status.values() if r.online)
        offline = sum(1 for r in self.status.values() if not r.online)
        return online, offline


class MonitorManager(QObject):
    """Schedules metric collection for the servers the user chose to monitor."""

    SETTINGS_KEY = "monitored_servers"  # {server_id: interval_seconds}

    def __init__(self, ctx: AppContext, parent: QObject | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self.timers: dict[int, QTimer] = {}
        self.intervals: dict[int, int] = {}
        self.inflight: dict[int, TaskHandle] = {}
        self.last: dict[int, MonitoringSnapshot] = {}
        self.errors: dict[int, str] = {}
        ctx.bus.servers_changed.connect(self._prune_deleted)

    def restore(self) -> None:
        saved = self.ctx.settings.get(self.SETTINGS_KEY) or {}
        for sid, interval in dict(saved).items():
            if self.ctx.servers.get(int(sid)):
                self.start(int(sid), int(interval), persist=False)

    def is_monitored(self, server_id: int) -> bool:
        return server_id in self.timers

    def start(self, server_id: int, interval: int | None = None, persist: bool = True) -> None:
        interval = int(interval or self.ctx.settings.get("monitor_interval"))
        if interval not in INTERVALS:
            interval = 10
        self.stop(server_id, persist=False)
        t = QTimer(self)
        t.setInterval(interval * 1000)
        t.timeout.connect(lambda sid=server_id: self.collect(sid))
        t.start()
        self.timers[server_id] = t
        self.intervals[server_id] = interval
        if server_id not in self.last:
            prev = self.ctx.monitoring_repo.latest(server_id)
            if prev:
                self.last[server_id] = prev
        self.collect(server_id)
        if persist:
            self._persist()
        self.ctx.bus.monitoring_changed.emit()

    def stop(self, server_id: int, persist: bool = True) -> None:
        t = self.timers.pop(server_id, None)
        if t:
            t.stop()
            t.deleteLater()
        self.intervals.pop(server_id, None)
        h = self.inflight.pop(server_id, None)
        if h:
            h.cancel()
        if persist:
            self._persist()
            self.ctx.bus.monitoring_changed.emit()

    def stop_all(self) -> None:
        for sid in self.timers.keys() | self.inflight.keys():
            self.stop(sid, persist=False)

    def set_interval(self, server_id: int, interval: int) -> None:
        if server_id in self.timers:
            self.start(server_id, interval)

    def _persist(self) -> None:
        self.ctx.settings.set(self.SETTINGS_KEY, {str(k): v for k, v in self.intervals.items()})

    def _prune_deleted(self) -> None:
        ids = {s.id for s in self.ctx.servers.list()}
        for sid in self.timers.keys() | self.inflight.keys():
            if sid not in ids:
                self.stop(sid)
        for sid in (self.last.keys() | self.errors.keys()) - ids:
            self.last.pop(sid, None)
            self.errors.pop(sid, None)

    def collect(self, server_id: int, *, manual: bool = False) -> None:
        if server_id in self.inflight and self.inflight[server_id].active:
            return  # previous collection still running -> skip this tick
        server = self.ctx.servers.get(server_id)
        if server is None:
            self.stop(server_id)
            return
        prev = self.last.get(server_id)

        def work(cancel_event=None) -> MonitoringSnapshot:
            snap = self.ctx.monitoring.collect(server, prev, cancel_event=cancel_event)
            if not (cancel_event and cancel_event.is_set()):
                snap.id = self.ctx.monitoring_repo.add(snap)
            return snap

        def done(snap: MonitoringSnapshot) -> None:
            self.inflight.pop(server_id, None)
            if not manual and server_id not in self.timers:
                return
            if snap.ssh_ok:
                self.last[server_id] = snap
                self.errors.pop(server_id, None)
            else:
                first_failure = server_id not in self.errors
                self.errors[server_id] = snap.error
                if first_failure:
                    self.ctx.log_activity("monitoring", f"Monitoring {server.name} failed: {snap.error}", "warning", server)
                if snap.error_kind in PAUSE_ON and server_id in self.timers:
                    # Retrying a rejected login every few seconds gets the client IP banned by
                    # fail2ban/sshguard, and a changed host key needs the user's decision.
                    self.ctx.bus.snapshot.emit(server_id, snap)
                    self.stop(server_id)
                    self.ctx.log_activity("monitoring", f"Monitoring {server.name} paused: {snap.error}", "warning",
                                          server)
                    self.ctx.bus.toast.emit(f"Monitoring of {server.name} was paused: {snap.error} "
                                            "Fix it in the Server Manager, then start monitoring again.", "warning")
                    return
            self.ctx.bus.snapshot.emit(server_id, snap)

        def failed(e: BaseException) -> None:
            self.inflight.pop(server_id, None)
            log.warning("Monitoring task failed for %s: %s", server_id, e)

        self.inflight[server_id] = run_task(work, on_done=done, on_error=failed, context=self)

    def collect_now(self, server_id: int) -> None:
        # A manual reading should update the UI even when there is no polling timer.
        self.collect(server_id, manual=True)

    @staticmethod
    def now() -> datetime:
        return datetime.now()
