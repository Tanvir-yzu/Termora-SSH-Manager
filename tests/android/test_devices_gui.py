"""Remote Devices page driven end-to-end against the fake adb / fake scrcpy (no hardware, no network)."""
from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from app.android.manager import AndroidManager
from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.ui.components.android.device_card import DeviceCard
from tests.android.conftest import USB1, USB2


def make_window(qtbot, db_path, fake, memory_keyring):
    ctx = AppContext(db_path, credentials=CredentialStore("DevTest"), openssh=detect(probe_version=False))
    ctx.settings.set("confirm_on_close_sessions", False)
    ctx.settings.set("adb_poll_seconds", 1)
    ctx.android = AndroidManager(ctx.settings, ctx.android_repo, adb_command=fake.command,
                                 scrcpy_command=fake.scrcpy)
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1400, 900)
    w.show()
    return ctx, w


@pytest.fixture
def window(qtbot, tmp_path, fake, memory_keyring):
    ctx, w = make_window(qtbot, tmp_path / "t.db", fake, memory_keyring)
    yield ctx, w
    w.shutdown()
    ctx.close()


def page_of(w):
    return w.pages["devices"]


def wait_devices(qtbot, page, n, ready=None, timeout=15000):
    def ok():
        assert len(page.devices) == n
        if ready is not None:
            assert sum(1 for d in page.devices if d.ready) == ready
    qtbot.waitUntil(ok, timeout=timeout)


# 1. no device: empty state, zero stats, ADB status shown
def test_no_device_empty_state(qtbot, window, fake):
    ctx, w = window
    w.navigate("devices")
    page = page_of(w)
    qtbot.waitUntil(lambda: any(c[:1] == ["devices"] for c in fake.calls()) and not page.monitor._polling,
                    timeout=10000)
    assert page.adb_label.text().startswith("ADB")
    assert page.devices == [] and page.content.currentWidget() is page.empty and page.empty.isVisible()
    assert page.st_total.value.text() == "0" and not page.setup.isVisible()


def test_device_dashboard(qtbot, window, fake):
    _, w = window
    fake.set(devices=[USB1])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    qtbot.waitUntil(lambda: bool(page.devices[0].info), timeout=15000)
    page.open_device(USB1["serial"])
    panel = page.info_panel
    assert panel.phone.level == page.devices[0].info.battery_level
    actions = {b.text(): b for b in panel.actions}
    actions["Play / pause"].click()
    panel.text.setText("hello")
    actions["Send"].click()
    qtbot.waitUntil(lambda: fake.state.get("inputs", [])[-2:] ==
                    [["keyevent", "85"], ["text", "hello"]], timeout=10000)
    panel.text.setText("draft")
    fake.set(devices=[])
    qtbot.waitUntil(lambda: not actions["Send"].isEnabled(), timeout=10000)
    assert not panel.text.text() and panel.phone.level is None


def test_device_row_metrics_and_emulator_hint(qtbot):
    from PySide6.QtWidgets import QProgressBar

    from app.android.models import EMULATOR, READY, SAVED, USB, AndroidDevice, DeviceInfo

    info = DeviceInfo(device_name="Xiaomi Civi 4 Pro", battery_level=61, battery_status="Charging",
                      storage_total_kb=100000, storage_free_kb=70000, resolution="1236x2750", android_version="17")
    row = DeviceCard(AndroidDevice("usb-1", READY, USB, info=info))
    qtbot.addWidget(row)
    row.resize(800, row.sizeHint().height())
    row.show()
    assert row.name.text() == info.device_name
    assert sorted(bar.value() for bar in row.findChildren(QProgressBar)) == [61, 70]
    with qtbot.waitSignal(row.action) as signal:
        row.phone.click()
    assert signal.args == ["control", "usb-1"]

    saved = DeviceCard(AndroidDevice("emulator-5554", SAVED, EMULATOR))
    qtbot.addWidget(saved)
    texts = " ".join(lb.text() for lb in saved.findChildren(QLabel))
    assert "Start the emulator" in texts and "Wi-Fi" not in texts and "USB cable" not in texts


def test_missing_adb_shows_setup(qtbot, tmp_path, fake, memory_keyring):
    ctx = AppContext(tmp_path / "x.db", credentials=CredentialStore("DevTest"), openssh=detect(probe_version=False))
    ctx.android = AndroidManager(ctx.settings, ctx.android_repo, adb_command=[], scrcpy_command=[])
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.show()
    w.navigate("devices")
    page = page_of(w)
    assert page.setup.isVisible() and "not installed" in page.setup_text.text()
    assert not page.btn_wifi.isEnabled()
    w.shutdown()
    ctx.close()


# 2 + 3. USB devices (incl. unauthorized), info, filters, sidebar count, disconnect during use
def test_usb_devices_filters_and_unplug(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1, USB2, {"serial": "UNAUTH9", "state": "unauthorized", "usb": "1-4"}])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 3, ready=2)
    qtbot.waitUntil(lambda: all(d.info for d in page.devices if d.ready), timeout=15000)
    page._last_sig = None
    page._render()
    qtbot.waitUntil(lambda: page.st_connected.value.text() == "2" and page.st_usb.value.text() == "2", timeout=5000)
    assert len(page.device_cards()) == 3
    unauth = next(c for c in page.device_cards() if c.dev.serial == "UNAUTH9")
    texts = " ".join(lb.text() for lb in unauth.findChildren(QLabel))
    assert unauth.dev.info is None and "Allow USB debugging" in texts and "Unauthorized" in texts
    assert not hasattr(unauth, "btn_screen")            # no actions on an unauthorized device
    qtbot.mouseClick(page.st_connected, Qt.LeftButton)
    assert page.seg_buttons["connected"].isChecked()
    assert {c.dev.serial for c in page.device_cards()} == {USB1["serial"], USB2["serial"]}
    assert "Remote Devices" in w.nav_buttons["devices"].text() and "(2)" in w.nav_buttons["devices"].text()
    w.navigate("devices:wifi")
    assert page.filter == "wifi" and page.device_cards() == [] and page.content.currentWidget() is page.no_match
    assert w.nav_sub_buttons["devices:wifi"].isChecked()
    w.navigate("devices:usb")
    assert len(page.device_cards()) == 3
    # remembered after info was read
    assert ctx.android_repo.get(USB1["serial"]) is not None
    # open the workspace, then unplug: panels switch to "not connected"
    page.open_device(USB1["serial"], "files")
    assert page.stack.currentIndex() == 1
    fake.set(devices=[USB2])
    qtbot.waitUntil(lambda: page.ws_state.text() == "Disconnected", timeout=10000)
    assert not page.ws_screen.isEnabled() and not page.files_panel.btn_upload.isEnabled()


# 4 + 5 + 13. Wi-Fi: dialog pair + connect, saved device after restart, auto-reconnect, manual disconnect
def test_wifi_pair_connect_restart_reconnect(qtbot, tmp_path, fake, memory_keyring):
    fake.set(pairing={"192.168.0.50:37001": {"code": "482913", "host": "192.168.0.50"}},
             connectable={"192.168.0.50:41000": {"serial": "192.168.0.50:41000", "model": "Pixel_8",
                                                 "requires_pair": "192.168.0.50"}})
    db = tmp_path / "w.db"
    ctx, w = make_window(qtbot, db, fake, memory_keyring)
    w.navigate("devices")
    page = page_of(w)
    from app.ui.components.android.wifi_dialog import WirelessDialog
    dlg = WirelessDialog(ctx, page)
    dlg.pair_addr.setText("192.168.0.50:37001")
    dlg.pair_code.setText("111111")                      # 8. invalid pairing code
    dlg.pair()
    qtbot.waitUntil(lambda: "wrong pairing code" in dlg.status.text(), timeout=10000)
    dlg.pair_code.setText("482913")
    dlg.connect_after.setText("192.168.0.50:41000")
    with qtbot.waitSignal(dlg.connected, timeout=15000):
        dlg.pair()
    page.monitor.poll()
    wait_devices(qtbot, page, 1, ready=1)
    qtbot.waitUntil(lambda: ctx.android_repo.get("192.168.0.50:41000") is not None, timeout=10000)
    assert page.devices[0].connection == "wifi"
    qtbot.waitUntil(lambda: page.st_wifi.value.text() == "1", timeout=5000)
    w.shutdown()
    ctx.close()

    # Restart Termora while the phone dropped off: the saved device shows, then auto-reconnects.
    fake.set(devices=[])
    ctx2, w2 = make_window(qtbot, db, fake, memory_keyring)
    page2 = page_of(w2)
    ctx2.settings.set("adb_auto_reconnect", False)
    w2.navigate("devices")
    qtbot.waitUntil(lambda: len(page2.devices) == 1 and page2.devices[0].state == "saved", timeout=10000)
    assert page2.device_cards() and page2.device_cards()[0].dev.state == "saved"
    ctx2.settings.set("adb_auto_reconnect", True)
    qtbot.waitUntil(lambda: any(d.ready for d in page2.devices), timeout=20000)
    # user disconnect: auto-reconnect is turned off for that device so it stays disconnected
    dev = next(d for d in page2.devices if d.ready)
    page2.disconnect(dev)
    qtbot.waitUntil(lambda: not any(d.ready for d in page2.devices), timeout=10000)
    assert ctx2.android_repo.get(dev.serial).auto_reconnect is False
    w2.shutdown()
    ctx2.close()


# 7. Wi-Fi connection loss: the device disappears from adb → shown as saved, not connected
def test_wifi_connection_loss(qtbot, window, fake):
    ctx, w = window
    ctx.settings.set("adb_auto_reconnect", False)
    wifi = {"serial": "192.168.0.51:5555", "state": "device", "model": "Galaxy_Tab", "tid": 7}
    fake.set(devices=[wifi])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    qtbot.waitUntil(lambda: ctx.android_repo.get(wifi["serial"]) is not None, timeout=10000)
    fake.set(devices=[])
    qtbot.waitUntil(lambda: page.devices and page.devices[0].state == "saved", timeout=10000)
    assert not page.devices[0].ready


# 11. remote screen: scrcpy started with the serial and Termora's adb, stopped on shutdown; failure reported
def test_scrcpy_launch_and_failure(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    page.do_action("screen", USB1["serial"])
    launches = lambda: [c for c in fake.scrcpy_calls() if "--serial" in c["argv"]]  # noqa: E731
    qtbot.waitUntil(lambda: bool(launches()), timeout=10000)
    call = launches()[0]
    assert call["argv"][:2] == ["--serial", USB1["serial"]] and "--no-audio" not in call["argv"]
    assert call["ADB"] == ctx.android.adb.path
    assert page.scrcpy.is_running(USB1["serial"])
    with qtbot.waitSignal(page.scrcpy.finished, timeout=10000) as stopped:
        page.scrcpy.stop(USB1["serial"])
    assert stopped.args[2] == ""                         # closed by Termora: not reported as an error
    assert not page.scrcpy.is_running(USB1["serial"])
    (fake.base / "scrcpy_mode").write_text("fail")
    with qtbot.waitSignal(page.scrcpy.finished, timeout=10000) as sig:
        page.do_action("screen", USB1["serial"])
    assert "could not find the device" in sig.args[2]


# 9. file manager: browse, upload through the panel (with history), download
def test_file_media_preview(qtbot, window, fake, tmp_path):
    from PySide6.QtGui import QImage

    from app.ui.components.android.media_preview import MediaPreview

    ctx, w = window
    fake.set(devices=[USB1])
    local = tmp_path / "photos"
    local.mkdir()
    ctx.settings.set("adb_download_dir", str(local))
    phone = fake.storage(USB1["serial"]) / "sdcard"
    phone.mkdir(parents=True, exist_ok=True)
    pic = QImage(80, 60, QImage.Format_RGB32)
    pic.fill(Qt.blue)
    for dest in (local / "local.png", phone / "remote.PNG", phone / "save.png"):
        assert pic.save(str(dest))
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "files")
    fm = page.files_panel
    qtbot.waitUntil(lambda: len(fm.local.entries) == 1 and len(fm.remote.entries) == 2, timeout=10000)

    def check_preview(name):
        qtbot.waitUntil(lambda: fm.findChild(MediaPreview) is not None, timeout=10000)
        dialog = fm.findChild(MediaPreview)
        assert dialog.path == local / name
        qtbot.waitUntil(lambda: bool(dialog.photo.scene().items()))
        assert dialog.photo.scene().items()[0].pixmap().size() == pic.size()
        dialog.close()
        qtbot.waitUntil(lambda: fm.findChild(MediaPreview) is None)

    tree = fm.local.tree
    point = tree.visualItemRect(tree.topLevelItem(0)).center()
    qtbot.mouseClick(tree.viewport(), Qt.LeftButton, pos=point)
    qtbot.mouseDClick(tree.viewport(), Qt.LeftButton, pos=point)
    check_preview("local.png")
    fm.remote.tree.topLevelItem(0).setSelected(True)
    assert fm.remote.btn_preview.isVisible()
    fm.remote.btn_preview.click()
    check_preview("remote.PNG")
    fm.download_entries([fm.entries[1]])
    qtbot.waitUntil(lambda: (local / "save.png").exists() and not fm.active_count(), timeout=10000)
    assert fm.findChild(MediaPreview) is None


def test_files_panel_upload_download(qtbot, window, fake, tmp_path):
    ctx, w = window
    fake.set(devices=[USB1])
    root = fake.storage(USB1["serial"])
    (root / "sdcard" / "Download").mkdir(parents=True)
    (root / "sdcard" / "notes.txt").write_text("from phone")
    dl = tmp_path / "dl"
    dl.mkdir()
    local = dl / "photo.jpg"
    local.write_bytes(b"\xff\xd8jpeg")
    ctx.settings.set("adb_download_dir", str(dl))
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "files")
    fm = page.files_panel
    qtbot.waitUntil(lambda: fm.remote.tree.topLevelItemCount() == 2, timeout=10000)
    assert fm.remote.tree.topLevelItem(0).text(0) == "Download"
    qtbot.waitUntil(lambda: fm.local.folder == str(dl), timeout=10000)
    fm.local.tree.topLevelItem(0).setSelected(True)
    assert "1 selected" in fm.local.status.text()
    fm.remote.search.setText("NOTES")
    assert fm.remote.tree.topLevelItem(0).isHidden()
    assert not fm.remote.tree.topLevelItem(1).isHidden()
    assert fm.local.selected_items()[0].name == "photo.jpg"
    fm.remote.tree.topLevelItem(1).setSelected(True)
    fm.remote.search.setText("no match")
    assert not fm.remote.selected_items() and not fm.remote.btn_delete.isEnabled()
    assert fm.remote.status.text() == "No matches"
    fm.remote.search.clear()
    qtbot.mouseClick(fm.btn_upload, Qt.LeftButton)
    qtbot.waitUntil(lambda: (root / "sdcard" / "photo.jpg").exists() and not fm.active_count(), timeout=15000)
    qtbot.waitUntil(lambda: fm.remote.tree.topLevelItemCount() == 3, timeout=10000)
    notes = next(i for i, e in enumerate(fm.entries) if e.name == "notes.txt")
    fm.remote.tree.topLevelItem(notes).setSelected(True)
    qtbot.mouseClick(fm.btn_download, Qt.LeftButton)
    qtbot.waitUntil(lambda: (dl / "notes.txt").exists() and not fm.active_count(), timeout=15000)
    assert (dl / "notes.txt").read_text() == "from phone"
    qtbot.waitUntil(lambda: any(e.name == "notes.txt" for e in fm.local.entries), timeout=10000)
    hist = ctx.android_repo.transfers()
    assert [h.direction for h in hist] == ["download", "upload"] and all(h.status == "done" for h in hist)


# 10. APK install dialog on several devices
def test_install_dialog_multi_device(qtbot, window, fake, tmp_path):
    ctx, w = window
    fake.set(devices=[USB1, USB2], apk_package="com.termora.demo")
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 2, ready=2)
    apk = tmp_path / "demo.apk"
    apk.write_bytes(b"PK\x03\x04")
    from app.ui.components.android.apps_panel import InstallDialog
    dlg = InstallDialog(page, page.devices, None, apk=str(apk))
    assert len(dlg.serials()) == 2
    dlg.install()
    qtbot.waitUntil(lambda: dlg.results.text().count("✓") == 2, timeout=20000)
    st = fake.state
    assert st["packages"][USB1["serial"]] == ["com.termora.demo"] == st["packages"][USB2["serial"]]


# Logcat: streaming, level filter, export lines
def test_logcat_stream_and_filter(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "logcat")
    lp = page.logcat_panel
    lp.start()
    qtbot.waitUntil(lambda: len(lp.buffer) == 5, timeout=10000)
    assert "FakeTag4: message number 4" in lp.view.toPlainText()
    lp.level.setCurrentIndex(lp.level.findData("W"))
    assert [ln.split("  ")[-1][:8] for ln in lp.visible_lines()] == ["FakeTag3", "FakeTag4"]
    lp.search.setText("number 4")
    assert len(lp.visible_lines()) == 1
    lp.toggle_pause()
    assert lp.paused
    lp.stop()
    assert not lp.stream.running


def test_logcat_device_disconnect_reports(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1], logcat_exit=True)
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "logcat")
    lp = page.logcat_panel
    lp.start()
    qtbot.waitUntil(lambda: "Stopped:" in lp.status.text(), timeout=10000)
    assert "disconnected" in lp.status.text()


# ADB terminal: a clearly labelled Android tab in the Terminal page running "adb -s <serial> shell"
def test_adb_shell_tab(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    page.do_action("shell", USB1["serial"])
    term = w.pages["terminal"]
    tab = term.current_tab()
    assert tab.profile.kind == "adb" and tab.profile.serial == USB1["serial"]
    assert tab.title.startswith("Android: ")
    assert term.tab_bar.tabText(term.tabs.currentIndex()).startswith("Android: ")
    qtbot.waitUntil(lambda: "panther:/ $" in tab._tail, timeout=15000)
    screen = tab.term.view.screen
    shown = "\n".join(screen.line_text(i) for i in range(len(screen.history) + screen.lines))
    assert "Commands typed here run on the Android device" in shown
    assert tab.profile.history_scope == f"adb:{USB1['serial']}"


# 12. ADB failure while running: an error banner, and no device is claimed as connected
def test_adb_failure_during_monitoring(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    fake.set(fail="server")
    qtbot.waitUntil(lambda: page.setup.isVisible() and "ADB problem" in page.setup_text.text(), timeout=10000)
    assert page.devices == [] or all(d.state == "saved" for d in page.devices)
    fake.set(fail="")
    qtbot.waitUntil(lambda: not page.setup.isVisible() and any(d.ready for d in page.devices), timeout=10000)


# Settings: invalid tool paths are rejected, valid ones applied
def test_settings_path_validation(qtbot, window, fake, tmp_path):
    ctx, w = window
    panel = w.pages["settings"].remote_devices
    panel.adb_path.setText(str(tmp_path / "nothing" / "adb.exe"))
    panel._apply_path("adb", panel.adb_path)
    assert "does not exist" in panel.adb_status.text() and ctx.settings.get("adb_path") == ""
    wrong = tmp_path / "notepad.exe"
    wrong.write_text("x")
    panel.adb_path.setText(str(wrong))
    panel._apply_path("adb", panel.adb_path)
    assert "Choose adb" in panel.adb_status.text()
    w.pages["settings"].show_remote_devices()
    assert w.pages["settings"].tabs.currentWidget() is panel


def test_sidebar_has_device_section(qtbot, window):
    ctx, w = window
    assert {"devices:all", "devices:usb", "devices:wifi"} <= set(w.nav_sub_buttons)
    assert "devices" in w.nav_buttons and w.stack.indexOf(w.pages["devices"]) >= 0
    qtbot.mouseClick(w.nav_sub_buttons["devices:usb"], Qt.LeftButton)
    assert w.stack.currentWidget() is w.pages["devices"] and w.pages["devices"].filter == "usb"


# ---------------------------------------------------------------------------- upgrade: dashboard features
def test_skeleton_until_first_scan_then_cards(qtbot, window, fake):
    ctx, w = window
    page = page_of(w)
    assert page.content.currentWidget() is page.skeletons        # before any scan finished
    assert page._workspace is None                                # workspace is built lazily
    fake.set(devices=[USB1])
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    assert page.content.currentWidget() is page.scroll


def test_search_sort_group_and_sidebar_counts(qtbot, window, fake):
    ctx, w = window
    wifi = {"serial": "192.168.0.51:5555", "state": "device", "model": "Galaxy_Tab", "tid": 7}
    fake.set(devices=[USB1, USB2, wifi, {"serial": "UNAUTH9", "state": "unauthorized", "usb": "1-4"}])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 4, ready=3)
    heads = [c.text() for c in page.cards if not isinstance(c, DeviceCard)]
    assert heads == ["Connected  ·  3", "Needs attention  ·  1"]
    page.group_box.setCurrentIndex(page.group_box.findData("connection"))
    heads = [c.text() for c in page.cards if not isinstance(c, DeviceCard)]
    assert heads == ["USB  ·  3", "Wi-Fi  ·  1"]
    assert ctx.settings.get("adb_dashboard_group") == "connection"
    page.search.setText("galaxy")
    assert [c.dev.serial for c in page.device_cards()] == [wifi["serial"]]
    page.search.setText("zzz-nothing")
    assert page.content.currentWidget() is page.no_match
    page.search.clear()
    page.group_box.setCurrentIndex(page.group_box.findData("none"))
    page.sort_box.setCurrentIndex(page.sort_box.findData("name"))
    names = [c.dev.name for c in page.device_cards() if c.dev.ready]
    assert names == sorted(names, key=str.lower)
    assert w.nav_sub_buttons["devices:wifi"].text().endswith("1")
    assert w.nav_sub_buttons["devices:usb"].text().endswith("2")


def test_batch_selection_screenshots_and_screens(qtbot, window, fake, tmp_path):
    ctx, w = window
    ctx.settings.set("adb_download_dir", str(tmp_path))
    fake.set(devices=[USB1, USB2])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 2, ready=2)
    assert not page.batch.isVisible()
    page.select_all()
    assert page.selected == {USB1["serial"], USB2["serial"]} and page.batch.isVisible()
    assert all(c.check.isChecked() for c in page.device_cards())
    page.batch_action("screenshot")
    qtbot.waitUntil(lambda: len(list(tmp_path.glob("Screenshot_*.png"))) == 2, timeout=15000)
    page.batch_action("screen")
    qtbot.waitUntil(lambda: len(page.scrcpy.running_serials()) == 2, timeout=15000)
    qtbot.waitUntil(lambda: page.sessions_bar.isVisible(), timeout=5000)
    qtbot.waitUntil(lambda: sum("--serial" in c["argv"] for c in fake.scrcpy_calls()) == 2, timeout=10000)
    calls = fake.scrcpy_calls()
    xs = sorted(int(c["argv"][c["argv"].index("--window-x") + 1]) for c in calls if "--window-x" in c["argv"])
    assert len(xs) == 2 and xs[0] != xs[1], "two windows are placed side by side"
    page._stop_all_screens()
    qtbot.waitUntil(lambda: not page.scrcpy.running_serials(), timeout=15000)
    qtbot.waitUntil(lambda: not page.sessions_bar.isVisible(), timeout=5000)
    page.clear_selection()
    assert not page.batch.isVisible()


def test_connection_history_events(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    qtbot.waitUntil(lambda: ctx.android_repo.get(USB1["serial"]) is not None, timeout=10000)
    fake.set(devices=[])
    qtbot.waitUntil(lambda: not any(d.ready for d in page.devices), timeout=10000)
    fake.set(devices=[{"serial": "NEWPHONE", "state": "unauthorized", "usb": "1-9"}])
    qtbot.waitUntil(lambda: any(d.serial == "NEWPHONE" for d in page.devices), timeout=10000)
    events = [(e.serial, e.event) for e in reversed(ctx.android_repo.events())]
    assert events == [(USB1["serial"], "connected"), (USB1["serial"], "disconnected"), ("NEWPHONE", "unauthorized")]
    # remembered USB phone now listed under "Recently connected" with when it was seen
    recent = next(c for c in page.device_cards() if c.dev.serial == USB1["serial"])
    assert recent.dev.state == "saved" and recent.dev.last_seen


def test_file_conflicts_keep_both_skip(qtbot, window, fake, tmp_path, monkeypatch):
    ctx, w = window
    fake.set(devices=[USB1])
    root = fake.storage(USB1["serial"])
    (root / "sdcard").mkdir(parents=True)
    (root / "sdcard" / "a.txt").write_text("old")
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "files")
    fm = page.files_panel
    qtbot.waitUntil(lambda: fm.remote.tree.topLevelItemCount() == 1, timeout=10000)
    local = tmp_path / "a.txt"
    local.write_text("new")
    from app.ui.components.android import file_manager as fmod
    monkeypatch.setattr(fmod.ConflictDialog, "exec", lambda self: 1)
    monkeypatch.setattr(fmod.ConflictDialog, "choice", lambda self: fmod.ConflictDialog.KEEP_BOTH)
    fm.upload_paths([str(local)])
    qtbot.waitUntil(lambda: (root / "sdcard" / "a (1).txt").exists() and not fm.active_count(), timeout=15000)
    assert (root / "sdcard" / "a.txt").read_text() == "old"
    qtbot.waitUntil(lambda: fm.remote.tree.topLevelItemCount() == 2, timeout=10000)
    monkeypatch.setattr(fmod.ConflictDialog, "choice", lambda self: fmod.ConflictDialog.SKIP)
    n = len(fm.queue.jobs)
    fm.upload_paths([str(local)])
    assert len(fm.queue.jobs) == n, "skipped: nothing queued"
    # the queue view shows every job with its result
    assert fm.queue_view.tree.topLevelItemCount() == 1
    assert fm.queue_view.tree.topLevelItem(0).text(4) == "Done"
