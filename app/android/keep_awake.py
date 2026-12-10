"""Keep a phone from locking while Termora shows its screen, and put its setting back afterwards.

Android turns the display off after the *screen timeout* (often 30–60 s without touching the phone itself)
and then locks; a display that is off cannot be mirrored, and nothing may bypass the lock screen. While the
embedded live screen is visible, Termora raises ``screen_off_timeout`` to 4 hours and restores the user's
value as soon as the screen is no longer shown. The original value is stored in Termora's settings
(``adb_saved_screen_timeouts``) so it is restored even after a crash, the next time the device connects.

(scrcpy windows do the same themselves with ``--screen-off-timeout``.)
"""
from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)

AWAKE_MS = 4 * 3600 * 1000
SETTING = "adb_saved_screen_timeouts"


class KeepAwake:
    def __init__(self, control_getter, settings):
        self._control = control_getter
        self.settings = settings
        self._lock = threading.Lock()
        self._holders: dict[str, int] = {}      # serial -> number of active users

    def _saved(self) -> dict:
        v = self.settings.get(SETTING) or {}
        return dict(v) if isinstance(v, dict) else {}

    def acquire(self, serial: str) -> None:
        """Blocking (runs adb): call from a worker thread."""
        with self._lock:
            self._holders[serial] = self._holders.get(serial, 0) + 1
            if self._holders[serial] > 1:
                return
            saved = self._saved()
        try:
            ctl = self._control()
            if serial not in saved:
                current = ctl.screen_timeout(serial)
                if current is None or current >= AWAKE_MS:
                    return
                saved[serial] = current
                self.settings.set(SETTING, saved)
            ctl.set_screen_timeout(serial, AWAKE_MS)
            log.info("Keeping %s awake (screen timeout was %s ms)", serial, saved[serial])
        except Exception as e:  # noqa: BLE001 - best effort; mirroring still works
            log.info("Could not raise the screen timeout on %s: %s", serial, e)

    def release(self, serial: str, force: bool = False) -> None:
        """Blocking. Restores the original timeout when the last user lets go."""
        with self._lock:
            n = self._holders.get(serial, 0) - 1
            if n > 0 and not force:
                self._holders[serial] = n
                return
            self._holders.pop(serial, None)
            saved = self._saved()
        original = saved.get(serial)
        if original is None:
            return
        try:
            self._control().set_screen_timeout(serial, int(original))
            saved.pop(serial, None)
            self.settings.set(SETTING, saved)
            log.info("Restored the screen timeout of %s to %s ms", serial, original)
        except Exception as e:  # noqa: BLE001 - kept in settings, retried next time the device connects
            log.info("Could not restore the screen timeout on %s yet: %s", serial, e)

    def restore_leftover(self, serial: str) -> None:
        """A device connected that still has a raised timeout from an earlier session (crash / unplug)."""
        if serial in self._saved() and serial not in self._holders:
            self.release(serial, force=True)

    def release_all(self) -> None:
        for serial in list(self._holders):
            self.release(serial, force=True)
