"""``DeviceMonitor``: keeps the device list current and fills in device information.

* polls ``adb devices -l`` in a worker thread (never on the GUI thread); a device counts as
  connected only when ADB reports the ``device`` state;
* fetches :class:`DeviceInfo` once per newly ready device, then refreshes battery/storage at the
  monitoring interval;
* tries to reconnect remembered Wi-Fi devices (when enabled) with exponential back-off.

Polling ``adb devices`` is used instead of ``adb track-devices``: it is equally fast at a
2-second interval, survives an ADB server restart without special handling, and is trivially
testable with a fake adb.
"""
from __future__ import annotations

import logging
import time

import shiboken6
from PySide6.QtCore import QObject, QTimer, Signal

from app.android.adb import AdbError
from app.android.manager import AndroidManager
from app.android.models import READY, SAVED, UNAUTHORIZED, WIFI, AndroidDevice
from app.workers.tasks import run_task

log = logging.getLogger(__name__)


class DeviceMonitor(QObject):
    devices_changed = Signal(list)         # list[AndroidDevice] (connected + remembered Wi-Fi devices)
    device_added = Signal(object)          # AndroidDevice that became ready
    device_removed = Signal(str)           # serial that disappeared or stopped being ready
    error = Signal(str)                    # ADB-level problem ("" when it recovers)
    device_unauthorized = Signal(object)   # AndroidDevice waiting for the "Allow USB debugging?" prompt

    def __init__(self, manager: AndroidManager, settings, parent: QObject | None = None):
        super().__init__(parent)
        self.manager = manager
        self.settings = settings
        self.devices: dict[str, AndroidDevice] = {}
        self._polling = False
        self._info_pending: set[str] = set()
        self._last_info: dict[str, float] = {}
        self._reconnect_next: dict[str, tuple[float, float]] = {}   # serial -> (next attempt, delay)
        self._reconnect_busy: set[str] = set()
        self._error = ""
        self._stopped = True
        self._saved: dict = {}
        self.active = True              # the UI showing devices is visible (set by the page)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)

    # -- lifecycle -------------------------------------------------------------------------------------------
    def start(self) -> None:
        self._stopped = False
        self.timer.start(max(1, int(self.settings.get("adb_poll_seconds") or 2)) * 1000)
        self.poll()

    def stop(self) -> None:
        self._stopped = True
        self.timer.stop()

    @property
    def running(self) -> bool:
        return not self._stopped

    def poll(self) -> None:
        if self._polling:
            return
        if not self.manager.adb.available:
            self._set_error("ADB was not found.")
            self._publish({})
            return
        self._polling = True
        run_task(self.manager.devices.list_devices, on_done=self._polled, on_error=self._poll_failed, context=self)

    # -- results ---------------------------------------------------------------------------------------------
    def _poll_failed(self, e: BaseException) -> None:
        self._polling = False
        if self._stopped:              # late result after shutdown: the database may already be closed
            return
        self._set_error(getattr(e, "user_message", "") or str(e))
        # ADB itself failed: no device can be confirmed as connected.
        self._publish({})

    def _polled(self, found: list[AndroidDevice]) -> None:
        self._polling = False
        if self._stopped:
            return
        self._set_error("")
        now = time.monotonic()
        self._load_saved()
        current: dict[str, AndroidDevice] = {}
        for d in found:
            old = self.devices.get(d.serial)
            if old and old.state == READY and d.state == READY:
                d.info, d.connected_since = old.info, old.connected_since
            if d.state == READY and d.connected_since is None:
                d.connected_since = now
            saved = self._saved.get(d.serial)
            if saved:
                apply_profile(d, saved)
            current[d.serial] = d
        self._publish(current)
        self._schedule_info(now)
        self._try_reconnect(now)

    def _load_saved(self) -> None:
        """One query per scan (not one per device) for remembered devices."""
        try:
            self._saved = {s.serial: s for s in self.manager.repo.list()}
        except Exception as e:  # noqa: BLE001 - database closing during shutdown
            log.debug("Saved devices unavailable: %s", e)

    def _publish(self, current: dict[str, AndroidDevice]) -> None:
        before = {s: d.state for s, d in self.devices.items()}
        ready_before = {s for s, st in before.items() if st == READY}
        ready_after = {s for s, d in current.items() if d.state == READY}
        self.devices = current
        for s in ready_after - ready_before:
            self._event(current[s], "connected")
            self.device_added.emit(current[s])
        for s in ready_before - ready_after:
            gone = current.get(s)
            self._event(gone or AndroidDevice(s, "offline", "", nickname=self._saved.get(s).nickname
                                              if s in self._saved else ""), "disconnected")
            self.device_removed.emit(s)
        for s, d in current.items():
            if d.state == UNAUTHORIZED and before.get(s) != UNAUTHORIZED:
                self._event(d, "unauthorized")
                self.device_unauthorized.emit(d)
        self.devices_changed.emit(self.all_devices())

    def _event(self, d: AndroidDevice, event: str) -> None:
        try:
            self.manager.repo.log_event(d.serial, d.name, d.connection, event)
        except Exception as e:  # noqa: BLE001 - history must never break monitoring
            log.debug("Could not log device event: %s", e)

    def all_devices(self) -> list[AndroidDevice]:
        """Live devices, then remembered devices that are not connected now (Wi-Fi ones can be
        reconnected from Termora; USB ones are listed as "recently connected")."""
        out = list(self.devices.values())
        live_addresses = {d.address for d in out if d.address}
        for s in self._saved.values():
            if s.serial in self.devices or (s.last_address and s.last_address in live_addresses):
                continue
            wifi = s.connection == WIFI and bool(s.last_address)
            d = AndroidDevice(serial=s.serial, state=SAVED, connection=WIFI if wifi else s.connection,
                              model=s.model, address=s.last_address if wifi else "")
            apply_profile(d, s)
            out.append(d)
        return out

    def reload_profiles(self) -> None:
        """A profile changed (name, tags, favourite…): re-apply and publish without a new scan."""
        self._load_saved()
        for d in self.devices.values():
            if d.serial in self._saved:
                apply_profile(d, self._saved[d.serial])
        self.devices_changed.emit(self.all_devices())

    def _set_error(self, msg: str) -> None:
        if msg != self._error:
            self._error = msg
            self.error.emit(msg)

    @property
    def last_error(self) -> str:
        return self._error

    # -- device information ----------------------------------------------------------------------------------
    def _schedule_info(self, now: float) -> None:
        interval = max(10, int(self.settings.get("adb_info_refresh_seconds") or 30))
        for d in self.devices.values():
            if d.state != READY or d.serial in self._info_pending:
                continue
            if d.info is not None:
                # Periodic battery/storage refresh only while someone looks at it: no adb traffic
                # for hidden pages (a new device is still read once, immediately).
                if not self.active or now - self._last_info.get(d.serial, 0) < interval:
                    continue
            self.refresh_info(d.serial)

    def refresh_info(self, serial: str) -> None:
        if serial in self._info_pending:
            return
        self._info_pending.add(serial)

        def done(info) -> None:
            self._info_pending.discard(serial)
            self._last_info[serial] = time.monotonic()
            d = self.devices.get(serial)
            if self._stopped or d is None or d.state != READY:
                return
            first = d.info is None
            d.info = info
            if first:
                try:
                    self.manager.repo.remember(d)
                except Exception as e:  # noqa: BLE001 - persistence must not break monitoring
                    log.warning("Could not remember device %s: %s", serial, e)
            self.devices_changed.emit(self.all_devices())

        def failed(e: BaseException) -> None:
            self._info_pending.discard(serial)
            self._last_info[serial] = time.monotonic()
            log.info("Device info for %s failed: %s", serial, e)

        run_task(self.manager.devices.info, serial, on_done=done, on_error=failed, context=self)

    # -- Wi-Fi reconnect -------------------------------------------------------------------------------------
    def _try_reconnect(self, now: float) -> None:
        if not self.settings.get("adb_auto_reconnect"):
            return
        live = {d.address for d in self.devices.values() if d.address} | set(self.devices)
        for s in self.manager.repo.wifi_devices():
            if not s.auto_reconnect or s.serial in live or s.last_address in live or s.serial in self._reconnect_busy:
                continue
            next_at, delay = self._reconnect_next.get(s.serial, (0.0, 5.0))
            if now < next_at:
                continue
            self._reconnect_busy.add(s.serial)
            host, _, port = s.last_address.rpartition(":")

            def finish(_r=None, serial=s.serial, delay=delay, ok=True) -> None:
                self._reconnect_busy.discard(serial)
                if self._stopped:
                    return
                if ok:
                    self._reconnect_next.pop(serial, None)
                    QTimer.singleShot(300, self.poll)
                else:
                    self._reconnect_next[serial] = (time.monotonic() + delay, min(delay * 2, 300.0))

            run_task(self.manager.devices.connect, host.strip("[]"), port, 8,
                     on_done=finish, on_error=lambda _e, f=finish: f(ok=False), context=self)

    def reset_backoff(self, serial: str | None = None) -> None:
        if serial:
            self._reconnect_next.pop(serial, None)
        else:
            self._reconnect_next.clear()


def apply_profile(d: AndroidDevice, saved) -> None:
    d.nickname = saved.nickname
    d.last_seen = saved.last_seen
    d.favorite = saved.favorite
    d.tags = list(saved.tags)
    d.group_name = saved.group_name
    d.profile = dict(saved.settings)


def is_alive(obj: QObject) -> bool:
    return shiboken6.isValid(obj)


__all__ = ["DeviceMonitor", "AdbError"]
