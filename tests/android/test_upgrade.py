"""Engineering-review upgrade: socket client, security fixes, scrcpy versions/recovery, transfer queue."""
from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import pytest

from app.android.adb import (Adb, AdbError, is_local_network, safe_local_name, validate_remote_path)
from app.android.devices import DeviceService
from app.android.files import DeviceFileService, unique_name
from app.android.scrcpy import ScrcpyOptions, build_args, explain, parse_version
from app.android.server import AdbServer
from app.android.tools import find_adb
from app.core.errors import ValidationError
from tests.android.conftest import USB1, USB2
from tests.android.fake_adb_server import FakeAdbServer


@pytest.fixture
def server(fake):
    s = FakeAdbServer(fake.base)
    yield s
    s.close()


# ------------------------------------------------------------------------------ ADB server socket
def test_socket_listing_and_shell_without_subprocess(fake, server):
    fake.set(devices=[USB1, {"serial": "UNAUTH1", "state": "unauthorized", "usb": "1-3"}])
    svc = DeviceService(Adb(fake.command), AdbServer(port=server.port))
    devs = {d.serial: d for d in svc.list_devices()}
    assert devs[USB1["serial"]].ready and devs["UNAUTH1"].state == "unauthorized"
    info = svc.info(USB1["serial"])
    assert info.android_version == "14" and info.battery_level == 81 and info.resolution == "1080x2400"
    assert svc.subprocess_calls == 0
    assert not any(c[:1] == ["devices"] for c in fake.calls()), "listing must not launch adb.exe"
    with pytest.raises(AdbError) as e:
        svc.info("UNAUTH1")
    assert e.value.kind == AdbError.UNAUTHORIZED
    with pytest.raises(AdbError) as e:
        AdbServer(port=server.port).shell("NOPE", "echo")
    assert e.value.kind == AdbError.DEVICE_GONE


def test_socket_falls_back_to_adb_exe_when_server_is_down(fake):
    fake.set(devices=[USB1])
    with __import__("socket").socket() as s:          # a port nobody listens on
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    svc = DeviceService(Adb(fake.command), AdbServer(port=dead, timeout=1))
    assert [d.serial for d in svc.list_devices()] == [USB1["serial"]]
    assert svc.subprocess_calls == 1


@pytest.mark.skipif(not find_adb(), reason="adb is not installed on this machine")
def test_real_adb_server_protocol():
    """Against the real ADB server of this PC (no phone needed): version and device list."""
    from app.core import process
    process.run([find_adb(), "start-server"], timeout=30)
    s = AdbServer()
    assert s.version() >= 31
    assert s.devices_text().startswith("List of devices attached")
    with pytest.raises(AdbError) as e:
        s.shell("TERMORA-NO-SUCH-SERIAL", "echo")
    assert e.value.kind == AdbError.DEVICE_GONE


# ------------------------------------------------------------------------------ security
def test_remote_path_normalisation_blocks_traversal(fake):
    assert validate_remote_path("/sdcard/a/../b//c/") == "/sdcard/b/c"
    assert validate_remote_path("/sdcard/..") == "/"
    files = DeviceFileService(Adb(fake.command))
    fake.set(devices=[USB1])
    for p in ("/sdcard/../system", "/sdcard/DCIM/../..", "/storage/emulated/0/", "/sdcard/Android"):
        with pytest.raises(AdbError, match="Refusing"):
            files.delete(USB1["serial"], p)
    with pytest.raises(ValidationError):
        validate_remote_path("sdcard/x")
    with pytest.raises(ValidationError):
        validate_remote_path("/sdcard/a\nrm -rf /")


def test_safe_local_names():
    assert safe_local_name("..\\..\\Windows\\evil.dll") == ".._.._Windows_evil.dll"
    assert safe_local_name("a:b*c?.txt") == "a_b_c_.txt"
    assert safe_local_name("CON.txt") == "_CON.txt"
    assert safe_local_name("..") == "_" and safe_local_name("trailing. ") == "trailing"
    assert unique_name("photo.jpg", {"photo.jpg", "photo (1).jpg"}) == "photo (2).jpg"
    assert unique_name("README", {"README"}) == "README (1)"


def test_download_with_hostile_names_stays_in_folder(fake, tmp_path):
    fake.set(devices=[USB1], odd_names={"/sdcard/bad": ["x\\..\\..\\evil.txt"]})
    root = fake.storage(USB1["serial"])
    (root / "sdcard" / "bad").mkdir(parents=True)
    (root / "sdcard" / "bad" / "ok.txt").write_text("ok")
    (root / "sdcard" / "we:ird?.txt").write_text("data")
    files = DeviceFileService(Adb(fake.command))
    out = tmp_path / "out"
    out.mkdir()
    pulled = Path(files.pull(USB1["serial"], "/sdcard/we:ird?.txt", str(out)))
    assert pulled.parent == out and pulled.name == "we_ird_.txt" and pulled.read_text() == "data"
    with pytest.raises(AdbError, match="Windows cannot store safely"):
        files.pull(USB1["serial"], "/sdcard/bad", str(out))
    assert list(out.iterdir()) == [pulled]


def test_keep_both_names_and_rename(fake, tmp_path):
    fake.set(devices=[USB1])
    root = fake.storage(USB1["serial"])
    (root / "sdcard").mkdir(parents=True)
    (root / "sdcard" / "a.txt").write_text("old")
    files = DeviceFileService(Adb(fake.command))
    local = tmp_path / "a.txt"
    local.write_text("new")
    name = files.unique_remote_name(USB1["serial"], "/sdcard", "a.txt")
    assert name == "a (1).txt"
    files.push(USB1["serial"], str(local), "/sdcard", remote_name=name)
    assert (root / "sdcard" / "a.txt").read_text() == "old" and (root / "sdcard" / "a (1).txt").read_text() == "new"
    files.rename(USB1["serial"], "/sdcard/a (1).txt", "b.txt")
    assert (root / "sdcard" / "b.txt").exists()
    with pytest.raises(AdbError, match="already exists"):
        files.rename(USB1["serial"], "/sdcard/b.txt", "a.txt")
    with pytest.raises(ValidationError):
        files.rename(USB1["serial"], "/sdcard/b.txt", "../x")


def test_public_address_detection():
    assert is_local_network("192.168.0.5") and is_local_network("10.1.2.3") and is_local_network("fe80::1%3")
    assert is_local_network("8.8.8.8") is False
    assert is_local_network("phone.local") is None


# ------------------------------------------------------------------------------ scrcpy
def test_scrcpy_args_follow_version():
    o = ScrcpyOptions(audio=False, bitrate_mbps=6, orientation="90", window=(10, 20, 900))
    v3 = build_args(["scrcpy"], "SER1", "T", o, (3, 1))
    assert "--no-audio" in v3 and "--video-bit-rate" in v3 and "--capture-orientation=90" in v3
    assert v3[v3.index("--window-x") + 1] == "10" and v3[v3.index("--window-height") + 1] == "900"
    v1 = build_args(["scrcpy"], "SER1", "T", o, (1, 25))
    assert "--no-audio" not in v1 and "--bit-rate" in v1 and not any("orientation" in a for a in v1)
    full = build_args(["scrcpy"], "SER1", "T", ScrcpyOptions(fullscreen=True, window=(1, 2, 3)), (3, 0))
    assert "--fullscreen" in full and "--window-x" not in full
    assert parse_version("scrcpy 3.1 <https://github.com/Genymobile/scrcpy>") == (3, 1)
    assert "Update scrcpy" in explain("ERROR: unrecognized option '--video-bit-rate'")


def test_scrcpy_recovery_after_disconnect(qtbot, fake):
    from app.android.scrcpy import ScrcpyManager
    from tests.android.conftest import FAKE_SCRCPY
    (fake.base / "scrcpy_mode").write_text("disconnect")
    m = ScrcpyManager()
    with qtbot.waitSignal(m.recovering, timeout=15000):
        m.launch(FAKE_SCRCPY, "adb", USB1["serial"], "T", ScrcpyOptions(), version=(3, 1))
    assert USB1["serial"] in m.waiting() and not m.is_running(USB1["serial"])
    (fake.base / "scrcpy_mode").write_text("")
    with qtbot.waitSignal(m.started, timeout=10000):
        assert m.device_back(USB1["serial"])
    assert m.is_running(USB1["serial"]) and m.sessions()[0].restarts == 1
    qtbot.waitUntil(lambda: len(fake.scrcpy_calls()) == 2, timeout=10000)    # the relaunch really ran
    m.stop(USB1["serial"], wait=True)
    assert not m.is_running(USB1["serial"])


# ------------------------------------------------------------------------------ transfer queue
@pytest.fixture
def queue(qtbot, fake, tmp_path):
    from app.android.repository import AndroidDeviceRepository
    from app.android.transfers import TransferQueue
    from app.database.db import Database
    from app.repositories.repositories import SettingsRepository
    db = Database(tmp_path / "q.db")
    settings = SettingsRepository(db)
    settings.set("adb_transfer_concurrency", 1)
    files = DeviceFileService(Adb(fake.command))
    q = TransferQueue(lambda: files, AndroidDeviceRepository(db), settings)
    yield q
    q.shutdown()
    db.close()


def test_queue_concurrency_pause_cancel_retry(qtbot, queue, fake, tmp_path):
    from app.android.transfers import CANCELLED, DONE, FAILED, QUEUED, RUNNING, TransferJob
    fake.set(devices=[USB1])
    (fake.storage(USB1["serial"]) / "sdcard").mkdir(parents=True)
    srcs = []
    for i in range(3):
        p = tmp_path / f"f{i}.bin"
        p.write_bytes(b"x" * (100 + i))
        srcs.append(p)
    queue.set_paused(True)
    jobs = [queue.add(TransferJob("upload", USB1["serial"], "Phone", str(p), "/sdcard")) for p in srcs]
    assert all(j.status == QUEUED for j in jobs), "paused queue starts nothing"
    queue.cancel(jobs[2])
    assert jobs[2].status == CANCELLED
    queue.set_paused(False)
    assert [j.status for j in jobs[:2]] == [RUNNING, QUEUED], "concurrency 1 per device"
    qtbot.waitUntil(lambda: all(j.status == DONE for j in jobs[:2]), timeout=20000)
    queue.retry(jobs[2])
    qtbot.waitUntil(lambda: jobs[2].status == DONE, timeout=10000)
    root = fake.storage(USB1["serial"]) / "sdcard"
    assert sorted(p.name for p in root.iterdir()) == ["f0.bin", "f1.bin", "f2.bin"]
    hist = [h.status for h in queue.repo.transfers()]
    assert hist.count("done") == 3 and "cancelled" in hist
    # a running transfer can be cancelled; the partial upload is removed
    fake.set(slow=5)
    big = tmp_path / "big.bin"
    big.write_bytes(b"y" * 1000)
    j = queue.add(TransferJob("upload", USB1["serial"], "Phone", str(big), "/sdcard"))
    qtbot.waitUntil(lambda: j.status == RUNNING, timeout=5000)
    time.sleep(0.8)
    queue.cancel(j)
    qtbot.waitUntil(lambda: j.status == CANCELLED, timeout=10000)
    assert not (root / "big.bin").exists()
    # device gone: queued jobs fail instead of waiting forever
    queue.set_paused(True)
    k = queue.add(TransferJob("upload", USB1["serial"], "Phone", str(big), "/sdcard"))
    queue.device_gone(USB1["serial"])
    assert k.status == FAILED and "disconnected" in k.message
