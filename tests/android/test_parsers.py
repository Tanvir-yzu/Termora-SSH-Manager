"""ADB output parsers, fed with output captured from real devices / adb 35-37."""
from app.android import parsers
from app.android.models import EMULATOR, USB, WIFI

DEVICES = """\
* daemon not running; starting now at tcp:5037
* daemon started successfully
List of devices attached
R58M12ABCDE            device usb:1-1 product:dm3qxxx model:SM_S918B device:dm3q transport_id:3
192.168.0.50:41235     device product:panther model:Pixel_7 device:panther transport_id:5
adb-2A29-x2y._adb-tls-connect._tcp device product:husky model:Pixel_8_Pro device:husky transport_id:6
emulator-5554          offline transport_id:1
0123456789ABCDEF       unauthorized usb:1-2 transport_id:4
ZY22CC                 no permissions (missing udev rules? user is in the plugdev group); see [http://x] usb:3-1

"""


def test_parse_devices_states_and_connection_types():
    devs = {d.serial: d for d in parsers.parse_devices(DEVICES)}
    assert len(devs) == 6
    s = devs["R58M12ABCDE"]
    assert s.state == "device" and s.connection == USB and s.model == "SM S918B" and s.usb_port == "1-1"
    w = devs["192.168.0.50:41235"]
    assert w.connection == WIFI and w.address == "192.168.0.50:41235" and w.model == "Pixel 7"
    assert devs["adb-2A29-x2y._adb-tls-connect._tcp"].connection == WIFI
    assert devs["emulator-5554"].connection == EMULATOR and devs["emulator-5554"].state == "offline"
    assert devs["0123456789ABCDEF"].state == "unauthorized" and not devs["0123456789ABCDEF"].ready
    assert devs["ZY22CC"].state == "no permissions"


def test_parse_devices_empty():
    assert parsers.parse_devices("List of devices attached\n\n") == []


def test_parse_info_sections():
    text = ("[ro.product.manufacturer]: [samsung]\n[ro.product.model]: [SM-S918B]\n"
            "[ro.build.version.release]: [14]\n[ro.build.version.sdk]: [34]\n"
            f"{parsers.SECTION}\nCurrent Battery Service state:\n  AC powered: true\n  status: 5\n  level: 100\n"
            "  scale: 100\n  temperature: 287\n"
            f"{parsers.SECTION}\nPhysical size: 1440x3088\nOverride size: 1080x2316\nPhysical density: 600\n"
            f"{parsers.SECTION}\nFilesystem 1K-blocks Used Available Use% Mounted on\n"
            "/dev/block/dm-50 236102336 98765432 137336904 42% /data\n"
            f"{parsers.SECTION}\nTanvir's S23\n{parsers.SECTION}\n    inet 10.0.0.7/24 brd 10.0.0.255 scope global wlan0")
    info = parsers.parse_info(text)
    assert info.manufacturer == "samsung" and info.model == "SM-S918B" and info.sdk == 34
    assert info.battery_level == 100 and info.battery_status == "Full" and info.powered_by == "AC"
    assert info.battery_temp_c == 28.7
    assert info.resolution == "1080x2316" and info.density == 600
    assert info.storage_total_kb == 236102336 and info.storage_free_kb == 137336904
    assert info.device_name == "Tanvir's S23" and info.display_name == "Tanvir's S23"
    assert info.wifi_ip == "10.0.0.7"


def test_parse_info_missing_sections_are_empty_not_fake():
    info = parsers.parse_info("[ro.product.model]: [Pixel 7]\n")
    assert info.model == "Pixel 7" and info.battery_level is None and info.resolution == ""
    assert info.storage_total_kb is None and info.device_name == ""


def test_parse_ls_toybox():
    text = """total 64
drwxrwx--x  6 root sdcard_rw 3452 2024-05-01 10:22 .
drwx--x--x  4 root sdcard_rw 3452 2024-05-01 10:22 ..
drwxrwx--x  2 u0_a1 sdcard_rw 3452 2024-05-02 09:01 Download
-rw-rw----  1 u0_a1 sdcard_rw 1048576 2024-05-03 18:45 my file (1).mp4
lrw-r--r--  1 root root 21 2009-01-01 08:00 sdcard -> /storage/self/primary/
ls: ./private: Permission denied
"""
    entries = parsers.parse_ls(text, "/sdcard")
    names = [e.name for e in entries]
    assert names == ["Download", "sdcard", "my file (1).mp4"]
    f = entries[2]
    assert f.size == 1048576 and f.path == "/sdcard/my file (1).mp4" and not f.is_dir
    link = entries[1]
    assert link.is_link and link.link_target == "/storage/self/primary/" and link.is_dir


def test_packages_and_details():
    pk = parsers.parse_packages("package:/data/app/~~a==/com.whatsapp-b==/base.apk=com.whatsapp\n"
                                "package:/system/app/x.apk=com.android.x\n")
    assert [p.name for p in pk] == ["com.android.x", "com.whatsapp"]
    d = parsers.parse_package_details("versionCode=241 minSdk=21 targetSdk=34\n versionName=2.24.9.78\n"
                                      " firstInstallTime=2024-05-01 10:00:00\n", pk[1])
    assert d.version_name == "2.24.9.78" and d.version_code == "241" and d.extra["Target SDK"] == "34"
    assert d.first_install == "2024-05-01 10:00:00"


def test_install_results():
    assert parsers.install_result("Performing Streamed Install\nSuccess\n") == (True, "Installed successfully")
    ok, msg = parsers.install_result("adb: failed to install a.apk: Failure [INSTALL_FAILED_VERSION_DOWNGRADE: x]")
    assert not ok and "newer version" in msg and "INSTALL_FAILED_VERSION_DOWNGRADE" in msg


def test_logcat_lines():
    e = parsers.parse_logcat_line("12-10 14:22:01.123  1234  1250 W ActivityManager: Slow operation: 52ms")
    assert e.level == "W" and e.tag == "ActivityManager" and e.message == "Slow operation: 52ms"
    assert e.pid == "1234" and e.time == "14:22:01.123"
    assert parsers.parse_logcat_line("--------- beginning of main") is None
    assert parsers.parse_logcat_line("12-10 14:22:01.123  1  2 A libc: Fatal signal").level == "F"


def test_wireless_results():
    assert parsers.pair_result("Enter pairing code: Successfully paired to 192.168.0.5:37123 [guid=adb-x]")[0]
    ok, msg = parsers.pair_result("Failed: Wrong password or connection was dropped.")
    assert not ok and "wrong pairing code" in msg
    assert parsers.connect_result("connected to 192.168.0.5:5555")[0]
    assert parsers.connect_result("already connected to 192.168.0.5:5555")[0]
    ok, msg = parsers.connect_result("failed to authenticate to 192.168.0.5:41000")
    assert not ok and "pair it first" in msg
    ok, msg = parsers.connect_result("cannot connect to 1.2.3.4:5: No connection could be made because the "
                                     "target machine actively refused it. (10061)")
    assert not ok and "refused" in msg.lower()
    svc = parsers.parse_mdns("List of discovered mdns services\nadb-2A29-x\t_adb-tls-pairing._tcp\t192.168.0.5:37123\n")
    assert svc[0].kind == "pairing" and svc[0].address == "192.168.0.5:37123"
