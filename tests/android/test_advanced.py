"""Advanced features: profiles, automation engine, recording, rotation, memory, notifications (fake adb)."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from app.android.adb import Adb
from app.android.automation import (OK, AutomationRepository, AutomationRunner, Step, Task, confirmation_items,
                                    summarize, validate_task)
from app.android.manager import AndroidManager
from app.android.parsers import parse_meminfo
from app.android.repository import AndroidDeviceRepository, clean_device_settings, clean_tags
from app.core.errors import ValidationError
from app.database.db import Database
from app.repositories.repositories import SettingsRepository
from tests.android.conftest import USB1, USB2


@pytest.fixture
def env(fake, tmp_path):
    db = Database(tmp_path / "a.db")
    settings = SettingsRepository(db)
    repo = AndroidDeviceRepository(db)
    mgr = AndroidManager(settings, repo, adb_command=fake.command, scrcpy_command=fake.scrcpy)
    yield db, settings, repo, mgr
    db.close()


# ------------------------------------------------------------------------------ profiles
def test_profiles_tags_groups_favorites_settings(env):
    db, _s, repo, mgr = env
    from app.android.models import AndroidDevice
    dev = AndroidDevice(USB1["serial"], "device", "usb", model="SM S918B")
    repo.ensure(dev)
    repo.set_favorite(dev.serial, True)
    assert repo.set_tags(dev.serial, ["Test", " test ", "QA  lab", ""]) == ["Test", "QA lab"]
    repo.set_group(dev.serial, "  Lab   phones ")
    repo.set_device_settings(dev.serial, {"scrcpy_max_size": "1280", "scrcpy_audio": 0, "bogus": 1,
                                          "adb_remote_start_dir": "/sdcard/DCIM/../Download"})
    s = repo.get(dev.serial)
    assert s.favorite and s.tags == ["Test", "QA lab"] and s.group_name == "Lab phones"
    assert s.settings == {"scrcpy_max_size": 1280, "scrcpy_audio": False, "adb_remote_start_dir": "/sdcard/Download"}
    assert repo.groups() == ["Lab phones"] and repo.all_tags() == ["QA lab", "Test"]
    repo.delete_group("Lab phones")
    assert repo.get(dev.serial).group_name == "" and repo.groups() == []
    with pytest.raises(ValidationError):
        clean_device_settings({"adb_remote_start_dir": "relative/path"})
    assert clean_tags(["x" * 50]) == ["x" * 32]


# ------------------------------------------------------------------------------ automation
def lookup(*serials):
    return lambda: {s: f"Phone {s[-3:]}" for s in serials}


def test_task_validation_and_confirmation(tmp_path):
    with pytest.raises(ValidationError, match="name"):
        validate_task(Task("", steps=[Step("wait", {"seconds": 1})], targets={"mode": "all_connected"}))
    with pytest.raises(ValidationError, match="single line"):
        validate_task(Task("t", steps=[Step("shell", {"command": "ls\nreboot"})], targets={"mode": "all_connected"}))
    with pytest.raises(ValidationError, match="full path"):
        validate_task(Task("t", steps=[Step("screenshot", {"folder": "relative"})], targets={"mode": "all_connected"}))
    with pytest.raises(ValidationError):
        validate_task(Task("t", steps=[Step("uninstall", {"package": "x; rm -rf /"})],
                           targets={"mode": "all_connected"}))
    with pytest.raises(ValidationError, match="target"):
        validate_task(Task("t", steps=[Step("wait", {"seconds": 1})], targets={"mode": "selected", "serials": []}))
    missing = Task("t", steps=[Step("screenshot", {"folder": str(tmp_path / "nope")})], targets={"mode": "all_connected"})
    validate_task(missing)                       # saving is fine…
    with pytest.raises(ValidationError, match="does not exist"):
        validate_task(missing, at_run=True)      # …running needs the folder
    t = Task("t", steps=[Step("shell", {"command": "pm list packages"}), Step("reboot"), Step("wait", {"seconds": 1}),
                         Step("uninstall", {"package": "com.x.y"})], targets={"mode": "all_connected"})
    items = confirmation_items(t)
    assert items[0].endswith("pm list packages") and len(items) == 3


def test_automation_run_all_steps_on_two_devices(env, fake, tmp_path):
    db, _s, repo, mgr = env
    fake.set(devices=[USB1, USB2], apk_package="com.termora.demo")
    for d in (USB1, USB2):
        (fake.storage(d["serial"]) / "sdcard" / "Download").mkdir(parents=True)
        (fake.storage(d["serial"]) / "sdcard" / "Download" / "log.txt").write_text(d["serial"])
    out = tmp_path / "out"
    out.mkdir()
    apk = tmp_path / "demo.apk"
    apk.write_bytes(b"PK\x03\x04")
    payload = tmp_path / "payload.txt"
    payload.write_text("hello")
    task = Task("Daily check", "all step types", [
        Step("info", {"folder": str(out)}),
        Step("shell", {"command": "getprop ro.product.model"}),
        Step("install_apk", {"apk": str(apk), "replace": True}),
        Step("push", {"local": str(payload), "remote_folder": "/sdcard/Download"}),
        Step("pull", {"remote": "/sdcard/Download/log.txt", "local_folder": str(out)}),
        Step("screenshot", {"folder": str(out)}),
        Step("logcat", {"folder": str(out), "lines": 100}),
        Step("wait", {"seconds": 0}),
    ], {"mode": "selected", "serials": [USB1["serial"], USB2["serial"]]})
    seen = []
    results = AutomationRunner(mgr, lookup(USB1["serial"], USB2["serial"])).run(task, progress=seen.append)
    assert len(results) == 16 and all(r.status == OK for r in results), [(r.type, r.message) for r in results]
    assert seen == results
    assert results[1].output == "SM S918B"
    for d in (USB1, USB2):
        assert (fake.storage(d["serial"]) / "sdcard" / "Download" / "payload.txt").read_text() == "hello"
        assert fake.state["packages"][d["serial"]] == ["com.termora.demo"]
    assert len(list(out.glob("DeviceInfo_*.json"))) == 2 and len(list(out.glob("Screenshot_*.png"))) == 2
    assert len(list(out.glob("Logcat_*.txt"))) == 2
    pulled = sorted(p.read_text() for p in out.glob("*/log.txt"))
    assert pulled == sorted([USB1["serial"], USB2["serial"]])     # one sub-folder per device
    info = json.loads(next(out.glob("DeviceInfo_*.json")).read_text())
    assert info["android_version"] == "14" and info["mem_total_kb"] == 7812344
    assert summarize(results) == ("success", "16 step(s) succeeded, 0 failed, 0 skipped on 2 device(s)")
    assert len(repo.media(kind="screenshot")) == 2


def test_automation_failure_skip_and_continue(env, fake, tmp_path):
    db, _s, repo, mgr = env
    fake.set(devices=[USB1])
    task = Task("t", steps=[Step("uninstall", {"package": "com.not.installed"}), Step("wait", {"seconds": 0})],
                targets={"mode": "selected", "serials": [USB1["serial"], "OFFLINE1"]})
    r = AutomationRunner(mgr, lookup(USB1["serial"])).run(task)
    assert [(x.serial, x.status) for x in r] == [(USB1["serial"], "failed"), (USB1["serial"], "skipped"),
                                                 ("OFFLINE1", "skipped"), ("OFFLINE1", "skipped")]
    task.continue_on_error = True
    r = AutomationRunner(mgr, lookup(USB1["serial"])).run(task)
    assert [x.status for x in r[:2]] == ["failed", "ok"]
    assert summarize(r)[0] == "partial"


def test_automation_connect_step_and_cancel(env, fake):
    db, _s, repo, mgr = env
    fake.set(devices=[], connectable={"192.168.0.60:5555": {"serial": "192.168.0.60:5555", "model": "Tab"}})
    task = Task("t", steps=[Step("connect", {"address": "192.168.0.60:5555"}), Step("wait", {"seconds": 30}),
                            Step("disconnect")], targets={"mode": "selected", "serials": []})
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    t0 = time.monotonic()
    r = AutomationRunner(mgr, lookup()).run(task, cancel_event=cancel)
    assert time.monotonic() - t0 < 10
    assert [(x.type, x.status) for x in r] == [("connect", "ok"), ("wait", "cancelled"), ("disconnect", "cancelled")]
    assert summarize(r)[0] == "cancelled"


def test_automation_repository_roundtrip(env, tmp_path):
    db, *_ = env
    ar = AutomationRepository(db)
    t = ar.save(Task("Shots", "desc", [Step("screenshot", {"folder": str(tmp_path)})],
                     {"mode": "all_connected", "serials": []}, continue_on_error=True))
    assert t.id and ar.get(t.id).continue_on_error and ar.get(t.id).steps[0].params["folder"] == str(tmp_path)
    run_id = ar.start_run(t)
    ar.mark_interrupted()
    assert ar.runs()[0].status == "interrupted"
    run2 = ar.start_run(t)
    from app.android.automation import StepResult
    ar.finish_run(run2, "success", "1 ok", [StepResult("S", "Phone", 0, "screenshot", "ok", "Saved")])
    runs = ar.runs(task_id=t.id)
    assert runs[0].status == "success" and runs[0].log[0]["message"] == "Saved" and run_id != run2
    ar.delete(t.id)
    assert ar.list() == [] and ar.runs()[0].task_id is None       # history kept, link cleared


# ------------------------------------------------------------------------------ recording / rotation / memory
def test_screen_recording_start_stop_pull_cleanup(qtbot, env, fake, tmp_path):
    db, _s, repo, mgr = env
    from app.android.media import ScreenRecorder
    fake.set(devices=[USB1])
    (fake.storage(USB1["serial"]) / "sdcard" / "Download").mkdir(parents=True)
    rec = ScreenRecorder(lambda: mgr.adb)
    r = rec.start(USB1["serial"], "Galaxy", tmp_path, bitrate_mbps=4, time_limit=60)
    assert rec.is_recording(USB1["serial"])
    time.sleep(1.0)
    with qtbot.waitSignal(rec.finished, timeout=20000) as sig:
        rec.stop(USB1["serial"])
    serial, path, err = sig.args
    assert err == "" and Path(path).is_file() and Path(path).read_bytes().startswith(b"\x00\x00\x00\x18ftyp")
    assert Path(path).parent == tmp_path and Path(path).name.startswith("Recording_Galaxy_")
    remote_dir = fake.storage(USB1["serial"]) / "sdcard" / "Download"
    assert not any(p.name.startswith(".termora_rec_") for p in remote_dir.iterdir()), "temp file removed on device"
    cmd = next(c for c in fake.calls() if c[:3] == ["-s", USB1["serial"], "shell"] and "screenrecord" in c[3])
    assert "--bit-rate 4000000" in cmd[3] and "--time-limit 60" in cmd[3]


def test_screen_recording_unsupported_device(qtbot, env, fake, tmp_path):
    db, _s, repo, mgr = env
    from app.android.media import ScreenRecorder
    fake.set(devices=[USB1], no_screenrecord=True)
    rec = ScreenRecorder(lambda: mgr.adb)
    dest = tmp_path / "media"
    dest.mkdir()
    with qtbot.waitSignal(rec.finished, timeout=20000) as sig:
        rec.start(USB1["serial"], "Galaxy", dest)
    assert sig.args[1] == "" and "no screenrecord" in sig.args[2]
    assert list(dest.iterdir()) == [], "no empty / partial file left behind"


def test_rotation_and_memory(env, fake):
    db, _s, repo, mgr = env
    fake.set(devices=[USB1])
    mgr.devices.rotate(USB1["serial"], 1)
    assert fake.state["settings"] == {"accelerometer_rotation": "0", "user_rotation": "1"}
    mgr.devices.rotate(USB1["serial"], None)
    assert fake.state["settings"]["accelerometer_rotation"] == "1"
    with pytest.raises(ValueError):
        mgr.devices.rotate(USB1["serial"], 5)
    info = mgr.devices.info(USB1["serial"])
    assert info.mem_total_kb == 7812344 and info.mem_available_kb == 3125000
    assert parse_meminfo("MemTotal: 1000 kB\nMemFree: 200 kB\n") == (1000, 200)
    assert parse_meminfo("") == (None, None)


# ------------------------------------------------------------------------------ notifications
def test_notifications_store_toast_and_mute(qtbot, env):
    db, settings, *_ = env
    from app.android.notifications import NotificationCenter
    from app.core.eventbus import EventBus
    bus = EventBus()
    toasts = []
    bus.toast.connect(lambda m, lvl: toasts.append((m, lvl)))
    nc = NotificationCenter(db, settings, bus)
    nc.notify("device_connected", "Pixel 7 via USB", serial="X1")
    settings.set("notify_muted_categories", ["transfer_done"])
    nc.notify("transfer_done", "photo.jpg")
    nc.notify("pairing_failed", "wrong code")
    assert [n.category for n in nc.list()] == ["pairing_failed", "transfer_done", "device_connected"]
    assert nc.unread_count() == 3
    assert toasts == [("Device connected: Pixel 7 via USB", "success"), ("Wi-Fi pairing failed: wrong code", "error")]
    nc.mark_all_read()
    assert nc.unread_count() == 0
    nc.clear()
    assert nc.list() == []
