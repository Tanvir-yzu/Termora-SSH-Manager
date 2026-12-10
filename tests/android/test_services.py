"""Services against the fake adb: the scenarios from the Remote Devices test plan (no hardware)."""
from __future__ import annotations

import threading
import time

import pytest

from app.android.adb import Adb, AdbError, sh_quote, split_address, validate_pair_code, validate_serial
from app.android.apps import ApkService
from app.android.devices import DeviceService
from app.android.files import DeviceFileService
from app.core.errors import ValidationError
from tests.android.conftest import USB1, USB2


@pytest.fixture
def svc(fake):
    adb = Adb(fake.command)
    return DeviceService(adb), DeviceFileService(adb), ApkService(adb)


# 1. no device
def test_no_device(fake, svc):
    assert svc[0].list_devices() == []


# 2 + 3. one / several USB devices, including an unauthorized one that exposes nothing
def test_usb_devices_and_unauthorized(fake, svc):
    fake.set(devices=[USB1, USB2, {"serial": "UNAUTH1", "state": "unauthorized", "usb": "1-3"}])
    devs = {d.serial: d for d in svc[0].list_devices()}
    assert devs["R58M12ABCDE"].ready and devs["2A291FDH300"].ready
    assert not devs["UNAUTH1"].ready and devs["UNAUTH1"].model == ""
    info = svc[0].info("R58M12ABCDE")
    assert info.android_version == "14" and info.battery_level == 81 and info.resolution == "1080x2400"
    with pytest.raises(AdbError) as e:
        svc[0].info("UNAUTH1")
    assert e.value.kind == AdbError.UNAUTHORIZED


# 4 + 5 + 8. wireless pairing (wrong code, right code), connect, multiple, disconnect
def test_wireless_pair_connect_disconnect(fake, svc):
    devices = svc[0]
    fake.set(pairing={"192.168.0.50:37001": {"code": "482913", "host": "192.168.0.50"}},
             connectable={"192.168.0.50:41000": {"serial": "192.168.0.50:41000", "model": "Pixel_8",
                                                 "requires_pair": "192.168.0.50"},
                          "192.168.0.51:5555": {"serial": "192.168.0.51:5555", "model": "Galaxy_Tab"}})
    with pytest.raises(AdbError, match="pair it first"):
        devices.connect("192.168.0.50", 41000)
    with pytest.raises(AdbError, match="wrong pairing code"):
        devices.pair("192.168.0.50", 37001, "000000")
    assert "Paired" in devices.pair("192.168.0.50", 37001, "482913")
    # the code went through stdin, never onto the command line
    assert not any("482913" in a for call in fake.calls() for a in call)
    assert devices.connect("192.168.0.50", 41000) == "192.168.0.50:41000"
    devices.connect("192.168.0.51", "5555")
    wifi = [d for d in devices.list_devices() if d.connection == "wifi"]
    assert {d.serial for d in wifi} == {"192.168.0.50:41000", "192.168.0.51:5555"}
    devices.disconnect("192.168.0.50:41000")
    assert [d.serial for d in devices.list_devices()] == ["192.168.0.51:5555"]


# 7. Wi-Fi connection loss / unreachable
def test_connect_refused(fake, svc):
    with pytest.raises(AdbError, match="(?i)refused"):
        svc[0].connect("192.168.0.99", 5555)


def test_validation():
    with pytest.raises(ValidationError):
        validate_pair_code("12345")
    with pytest.raises(ValidationError):
        validate_serial("-s evil")
    with pytest.raises(ValidationError):
        split_address("192.168.0.5")
    assert split_address("192.168.0.5:37123") == ("192.168.0.5", 37123)
    assert sh_quote("a'b") == "'a'\\''b'"


# 9. file upload / download, browse, mkdir, delete, injection-safe names
def test_files_roundtrip(fake, svc, tmp_path):
    files = svc[1]
    fake.set(devices=[USB1])
    root = fake.storage(USB1["serial"])
    (root / "sdcard" / "Download").mkdir(parents=True)
    (root / "sdcard" / "DCIM").mkdir()
    names = [e.name for e in files.list(USB1["serial"], "/sdcard")]
    assert names == ["DCIM", "Download"]
    local = tmp_path / "it's a; test.txt"
    local.write_text("hello android")
    progress = []
    remote = files.push(USB1["serial"], str(local), "/sdcard/Download", progress=progress.append)
    assert remote == "/sdcard/Download/it's a; test.txt"
    assert (root / "sdcard" / "Download" / local.name).read_text() == "hello android"
    assert progress and progress[-1]["done"] == progress[-1]["total"] == len("hello android")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    pulled = files.pull(USB1["serial"], remote, str(out_dir))
    assert open(pulled).read() == "hello android"
    files.mkdir(USB1["serial"], "/sdcard", "New folder")
    assert (root / "sdcard" / "New folder").is_dir()
    files.delete(USB1["serial"], "/sdcard/New folder")
    assert not (root / "sdcard" / "New folder").exists()
    with pytest.raises(AdbError):
        files.delete(USB1["serial"], "/sdcard")
    with pytest.raises(ValidationError):
        files.mkdir(USB1["serial"], "/sdcard", "../escape")


def test_permission_denied_folder(fake, svc):
    fake.set(devices=[USB1])
    (fake.storage(USB1["serial"]) / "data" / "private").mkdir(parents=True)
    with pytest.raises(AdbError, match="does not allow"):
        svc[1].list(USB1["serial"], "/data/private")


def test_cancel_upload_removes_partial(fake, svc, tmp_path):
    fake.set(devices=[USB1], slow=5)
    (fake.storage(USB1["serial"]) / "sdcard").mkdir(parents=True)
    local = tmp_path / "big.bin"
    local.write_bytes(b"x" * 1000)
    cancel = threading.Event()
    threading.Timer(0.8, cancel.set).start()
    t = time.monotonic()
    with pytest.raises(AdbError) as e:
        svc[1].push(USB1["serial"], str(local), "/sdcard", cancel_event=cancel)
    assert e.value.kind == AdbError.CANCELLED and time.monotonic() - t < 4.5


# 6. USB disconnection during an operation
def test_device_gone_mid_operation(fake, svc):
    fake.set(devices=[USB1])
    assert svc[0].info(USB1["serial"]).model
    fake.set(devices=[])
    with pytest.raises(AdbError) as e:
        svc[1].list(USB1["serial"], "/sdcard")
    assert e.value.kind == AdbError.DEVICE_GONE


# 10. APK installation, failures, uninstall
def test_apk_install_and_uninstall(fake, svc, tmp_path):
    apps = svc[2]
    fake.set(devices=[USB1, USB2], apk_package="com.termora.demo")
    apk = tmp_path / "demo.apk"
    apk.write_bytes(b"PK\x03\x04rest")
    for serial in (USB1["serial"], USB2["serial"]):
        assert apps.install(serial, str(apk)) == "Installed successfully"
    pk = apps.packages(USB1["serial"])
    assert [p.name for p in pk] == ["com.termora.demo"]
    d = apps.details(USB1["serial"], pk[0])
    assert d.version_name == "1.4.2"
    fake.set(install_failure="INSTALL_FAILED_VERSION_DOWNGRADE")
    with pytest.raises(AdbError, match="newer version"):
        apps.install(USB1["serial"], str(apk))
    assert "Uninstalled" in apps.uninstall(USB1["serial"], "com.termora.demo")
    with pytest.raises(AdbError):
        apps.uninstall(USB1["serial"], "com.termora.demo")
    bad = tmp_path / "bad.apk"
    bad.write_text("not a zip")
    with pytest.raises(ValidationError):
        apps.install(USB1["serial"], str(bad))
    with pytest.raises(ValidationError):
        apps.uninstall(USB1["serial"], "com.x; reboot")


# 12. ADB process failure
def test_adb_server_failure_and_missing_adb(fake, svc):
    fake.set(fail="server")
    with pytest.raises(AdbError) as e:
        svc[0].list_devices()
    assert e.value.kind == AdbError.SERVER
    with pytest.raises(AdbError) as e:
        DeviceService(Adb(None)).list_devices()
    assert e.value.kind == AdbError.NOT_FOUND
    with pytest.raises(AdbError) as e:
        DeviceService(Adb([r"C:\nope\adb.exe"])).list_devices()
    assert e.value.kind == AdbError.NOT_FOUND


def test_tcpip_and_screenshot(fake, svc, tmp_path):
    fake.set(devices=[USB1])
    assert svc[0].enable_tcpip(USB1["serial"]) == "192.168.0.50:5555"
    png = svc[0].screenshot(USB1["serial"], tmp_path / "s.png")
    assert png.read_bytes().startswith(b"\x89PNG")
