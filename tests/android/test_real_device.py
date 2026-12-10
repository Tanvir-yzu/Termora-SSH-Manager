"""Opt-in checks against a REAL Android device. Skipped unless TERMORA_REAL_DEVICE=<serial> is set.

Only non-destructive operations: listing, info, file listing, screenshot, a 3 s recording (the temporary
file on the device is removed), logcat export, and a small test file pushed to /sdcard/Download, pulled
back and deleted. No APK install, no setting changes, no reboot.

    set TERMORA_REAL_DEVICE=<serial> && venv\\Scripts\\python -m pytest tests/android/test_real_device.py -v
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.android.adb import Adb
from app.android.automation import OK, AutomationRunner, Step, Task
from app.android.devices import DeviceService
from app.android.files import DeviceFileService
from app.android.server import AdbServer
from app.android.tools import find_adb

SERIAL = os.environ.get("TERMORA_REAL_DEVICE", "")
pytestmark = pytest.mark.skipif(not SERIAL or not find_adb(), reason="set TERMORA_REAL_DEVICE=<serial> to run")


@pytest.fixture(scope="module")
def adb():
    return Adb([find_adb()])


def test_listing_via_server_socket(adb):
    svc = DeviceService(adb, AdbServer())
    devs = {d.serial: d for d in svc.list_devices()}
    assert svc.subprocess_calls == 0, "the ADB server socket was used"
    assert SERIAL in devs and devs[SERIAL].ready and devs[SERIAL].connection in ("usb", "wifi")


def test_device_info_is_real(adb):
    info = DeviceService(adb, AdbServer()).info(SERIAL)
    assert info.manufacturer and info.model and info.android_version and info.sdk
    assert info.battery_level is not None and 0 <= info.battery_level <= 100
    assert info.resolution and "x" in info.resolution
    assert info.storage_total_kb and info.storage_free_kb is not None
    assert info.mem_total_kb and info.mem_available_kb


def test_browse_and_file_roundtrip(adb, tmp_path):
    files = DeviceFileService(adb)
    names = {e.name for e in files.list(SERIAL, "/sdcard")}
    assert "Download" in names
    local = tmp_path / "termora_selftest.txt"
    local.write_text("Termora real-device self-test " + time.strftime("%H:%M:%S"))
    remote = files.push(SERIAL, str(local), "/sdcard/Download")
    try:
        out = tmp_path / "back"
        out.mkdir()
        pulled = Path(files.pull(SERIAL, remote, str(out)))
        assert pulled.read_text() == local.read_text()
    finally:
        files.delete(SERIAL, remote)
    assert "termora_selftest.txt" not in {e.name for e in files.list(SERIAL, "/sdcard/Download")}


def test_screenshot_and_logcat_automation(adb, tmp_path):
    from app.android.manager import AndroidManager
    from app.android.repository import AndroidDeviceRepository
    from app.database.db import Database
    from app.repositories.repositories import SettingsRepository
    db = Database(tmp_path / "r.db")
    try:
        mgr = AndroidManager(SettingsRepository(db), AndroidDeviceRepository(db))
        task = Task("real", steps=[Step("screenshot", {"folder": str(tmp_path)}),
                                   Step("logcat", {"folder": str(tmp_path), "lines": 200}),
                                   Step("info", {"folder": str(tmp_path)})],
                    targets={"mode": "selected", "serials": [SERIAL]})
        results = AutomationRunner(mgr, lambda: {SERIAL: "Real device"}).run(task)
        assert [r.status for r in results] == [OK, OK, OK], [r.message for r in results]
        png = next(tmp_path.glob("Screenshot_*.png"))
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" and png.stat().st_size > 10000
        assert next(tmp_path.glob("Logcat_*.txt")).stat().st_size > 0
    finally:
        db.close()


def test_short_recording_is_saved_and_cleaned(qtbot, adb, tmp_path):
    from app.android.media import REMOTE_DIR, ScreenRecorder
    rec = ScreenRecorder(lambda: adb)
    rec.start(SERIAL, "Real device", tmp_path, bitrate_mbps=4, time_limit=20)
    time.sleep(3)
    with qtbot.waitSignal(rec.finished, timeout=60000) as sig:
        rec.stop(SERIAL)
    _serial, path, err = sig.args
    assert err == "", err
    data = Path(path).read_bytes()
    assert len(data) > 1000 and b"ftyp" in data[:64], "a finalised MP4"
    left = DeviceFileService(adb).list(SERIAL, REMOTE_DIR)
    assert not any(e.name.startswith(".termora_rec_") for e in left), "temporary recording removed from the device"
