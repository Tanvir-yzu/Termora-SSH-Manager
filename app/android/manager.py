"""``AndroidManager``: the ADB executable plus the services built on it.

Re-resolved whenever the ADB path setting changes, so every service always uses the same adb
(important: two different adb versions keep killing each other's server on port 5037).
"""
from __future__ import annotations

import logging

from app.android.adb import Adb
from app.android.apps import ApkService
from app.android.devices import DeviceService
from app.android.files import DeviceFileService
from app.android.repository import AndroidDeviceRepository
from app.android.tools import find_adb, find_scrcpy

log = logging.getLogger(__name__)


class AndroidManager:
    def __init__(self, settings, repo: AndroidDeviceRepository, adb_command: list[str] | None = None,
                 scrcpy_command: list[str] | None = None, server=None):
        self.settings = settings
        self.repo = repo
        self._adb_override = adb_command
        self._scrcpy_override = scrcpy_command
        self._server_override = server
        self.reload()

    def reload(self) -> None:
        if self._adb_override is not None:
            cmd = self._adb_override
        else:
            path = find_adb(self.settings.get("adb_path") or "")
            cmd = [path] if path else []
        self.adb = Adb(cmd)
        # The socket shortcut is only used with a real adb (a test double has no server behind it).
        server = None
        if self._adb_override is None and cmd and self.settings.get("adb_use_server_socket"):
            from app.android.server import AdbServer
            server = AdbServer()
        elif self._server_override is not None:
            server = self._server_override
        self.devices = DeviceService(self.adb, server)
        from app.android.control import PhoneControl
        self.control = PhoneControl(self.adb, server)
        self.files = DeviceFileService(self.adb)
        self.apps = ApkService(self.adb)
        log.info("ADB: %s", self.adb.path or "not found")

    @property
    def scrcpy_command(self) -> list[str]:
        if self._scrcpy_override is not None:
            return list(self._scrcpy_override)
        path = find_scrcpy(self.settings.get("scrcpy_path") or "")
        return [path] if path else []
