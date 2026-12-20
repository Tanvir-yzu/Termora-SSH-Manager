"""GUI: profiles, Device Monitor, Media Studio, Automation Center, Transfers, Notifications (fake adb)."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QDialog

from app.android.automation import Step, Task
from tests.android.conftest import USB1, USB2
from tests.android.test_devices_gui import make_window, page_of, wait_devices


@pytest.fixture
def window(qtbot, tmp_path, fake, memory_keyring):
    ctx, w = make_window(qtbot, tmp_path / "t.db", fake, memory_keyring)
    ctx.settings.set("adb_media_dir", str(tmp_path))
    yield ctx, w
    w.shutdown()
    ctx.close()


def test_profile_favorite_tags_group_and_device_settings(qtbot, window, fake, monkeypatch):
    ctx, w = window
    fake.set(devices=[USB1, USB2])
    w.navigate("devices")
    page = page_of(w)
    wait_devices(qtbot, page, 2, ready=2)
    dev = page.device(USB2["serial"])
    page.do_action("favorite", dev.serial)
    qtbot.waitUntil(lambda: page.device(USB2["serial"]).favorite, timeout=5000)
    page.set_filter("favorites")
    assert [c.dev.serial for c in page.device_cards()] == [USB2["serial"]]
    page.set_filter("all")
    from app.ui.components.android.profile_dialog import DeviceProfileDialog
    dlg = DeviceProfileDialog(ctx, page.device(USB1["serial"]), page)
    dlg.name.setText("QA phone")
    dlg.group.setCurrentText("Lab")
    dlg.tags.setText("android14, qa, qa")
    dlg.max_size.custom.setChecked(True)
    dlg.max_size.spin.setValue(1024)
    dlg.audio.setCurrentIndex(2)                      # Off
    dlg.save()
    assert dlg.result() == QDialog.Accepted
    page.monitor.reload_profiles()
    d1 = page.device(USB1["serial"])
    assert d1.name == "QA phone" and d1.tags == ["android14", "qa"] and d1.group_name == "Lab"
    opts = page._options(False, d1)
    assert opts.max_size == 1024 and opts.audio is False
    assert page._options(False, page.device(USB2["serial"])).max_size == 0      # global for the other one
    page.search.setText("android14")
    assert [c.dev.serial for c in page.device_cards()] == [USB1["serial"]]
    page.search.clear()
    page.group_box.setCurrentIndex(page.group_box.findData("custom"))
    heads = [c.text() for c in page.cards if not hasattr(c, "dev")]
    assert heads == ["Lab  ·  1", "Ungrouped  ·  1"]


def test_device_monitor_shows_real_metrics_only(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    w.navigate("devmonitor")
    mon = w.pages["devmonitor"]
    page = page_of(w)
    wait_devices(qtbot, page, 1, ready=1)
    qtbot.waitUntil(lambda: page.devices[0].info is not None, timeout=10000)
    mon.render()
    assert len(mon.cards) == 1
    from app.ui.components.widgets import MetricBar
    bars = {b.title.text(): b.value.text() for b in mon.cards[0].findChildren(MetricBar)}
    assert bars["Battery"].startswith("81%") and "7.5 GB" in bars["Memory"] and "free of" in bars["Storage (/data)"]


def test_media_studio_screenshot_and_recording(qtbot, window, fake, tmp_path):
    ctx, w = window
    fake.set(devices=[USB1])
    (fake.storage(USB1["serial"]) / "sdcard" / "Download").mkdir(parents=True)
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    w.navigate("media")
    media = w.pages["media"]
    assert media.device.currentData() == USB1["serial"]
    media.screenshot()
    qtbot.waitUntil(lambda: media.gallery.count() == 1, timeout=10000)
    media.toggle_record()
    qtbot.waitUntil(lambda: page.recorder.is_recording(USB1["serial"]), timeout=5000)
    qtbot.waitUntil(lambda: media.rec_status.isVisible(), timeout=5000)
    qtbot.wait(800)
    with qtbot.waitSignal(page.recorder.finished, timeout=20000):
        media.toggle_record()
    qtbot.waitUntil(lambda: media.recordings.topLevelItemCount() == 1, timeout=10000)
    kinds = sorted(m.kind for m in ctx.android_repo.media())
    assert kinds == ["recording", "screenshot"]
    assert {n.category for n in ctx.notifications.list()} >= {"recording", "device_connected"}


def test_automation_page_run_with_confirmation(qtbot, window, fake, tmp_path, monkeypatch):
    ctx, w = window
    fake.set(devices=[USB1, USB2])
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 2, ready=2)
    task = ctx.automation_repo.save(Task("Check", "info + shell", [
        Step("info", {"folder": str(tmp_path)}), Step("shell", {"command": "getprop ro.product.model"})],
        {"mode": "all_connected", "serials": []}))
    w.navigate("automation")
    auto = w.pages["automation"]
    assert auto.current().id == task.id
    asked = []
    import app.ui.pages.automation_page as ap
    monkeypatch.setattr(ap, "confirm", lambda _p, _t, text, *_a, **_k: asked.append(text) or False)
    auto.run_selected()
    assert asked and "getprop ro.product.model" in asked[0] and auto._handle is None, "declined: nothing ran"
    monkeypatch.setattr(ap, "confirm", lambda *_a, **_k: True)
    auto.run_selected()
    qtbot.waitUntil(lambda: auto._handle is None and auto.live.topLevelItemCount() == 4, timeout=20000)
    assert [auto.live.topLevelItem(i).text(2) for i in range(4)] == ["ok"] * 4
    runs = ctx.automation_repo.runs()
    assert runs[0].status == "success" and len(runs[0].log) == 4
    assert any(n.category == "automation_done" for n in ctx.notifications.list())
    assert len(list(tmp_path.glob("DeviceInfo_*.json"))) == 2
    # the activity log records the run but never the command text
    acts = [a.message for a in ctx.activity_repo.recent(50)] if hasattr(ctx.activity_repo, "recent") else []
    assert not any("getprop" in a for a in acts)


def test_transfers_page_shares_the_queue(qtbot, window, fake, tmp_path):
    ctx, w = window
    fake.set(devices=[USB1])
    (fake.storage(USB1["serial"]) / "sdcard").mkdir(parents=True)
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "files")
    fm = page.files_panel
    qtbot.waitUntil(lambda: fm.remote.folder == "/sdcard", timeout=10000)
    f = tmp_path / "x.bin"
    f.write_bytes(b"x" * 10)
    fm.upload_paths([str(f)])
    w.navigate("transfers")
    tp = w.pages["transfers"]
    assert tp.view is not None and tp.view.queue is page.transfer_queue
    qtbot.waitUntil(lambda: tp.view.tree.topLevelItemCount() == 1, timeout=10000)
    qtbot.waitUntil(lambda: not page.transfer_queue.active_count(), timeout=15000)
    qtbot.waitUntil(lambda: any(n.category == "transfer_done" for n in ctx.notifications.list()), timeout=5000)


def test_notifications_page_and_bell(qtbot, window, fake):
    ctx, w = window
    ctx.notifications.notify("transfer_failed", "photo.jpg: permission denied")
    ctx.notifications.notify("device_connected", "Pixel 7")
    assert w.bell.text().strip() == "2"
    w.navigate("notifications")
    np_ = w.pages["notifications"]
    assert np_.tree.topLevelItemCount() == 2
    np_.category.setCurrentIndex(np_.category.findData("transfer_failed"))
    assert np_.tree.topLevelItemCount() == 1
    ctx.notifications.mark_all_read()
    assert w.bell.text() == ""
    np_.unread.setChecked(True)
    assert np_.tree.topLevelItemCount() == 0


# ---------------------------------------------------------------------------- clickable screen (Xiaomi input)
def test_xiaomi_without_input_permission_is_explained(qtbot, window, fake, monkeypatch):
    ctx, w = window
    fake.set(devices=[USB1], props={USB1["serial"]: {"ro.product.manufacturer": "Xiaomi"}})
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    assert ctx.android.devices.input_control_status(USB1["serial"]) == (False, "Xiaomi")
    shown = []
    monkeypatch.setattr(page, "_input_blocked_dialog", lambda dev, maker, *a, **k: shown.append((dev.serial, maker)))
    page.do_action("screen", USB1["serial"])
    qtbot.waitUntil(lambda: bool(shown), timeout=10000)
    assert shown == [(USB1["serial"], "Xiaomi")] and not page.scrcpy.running_serials(), "explained, not launched"
    ctx.android.devices.open_developer_options(USB1["serial"])
    assert fake.state["activities"] == ["android.settings.APPLICATION_DEVELOPMENT_SETTINGS"]
    # once "USB debugging (Security settings)" is on, the screen opens with control
    fake.set(props={USB1["serial"]: {"ro.product.manufacturer": "Xiaomi", "persist.security.adbinput": "1"}})
    assert ctx.android.devices.input_control_status(USB1["serial"]) == (True, "Xiaomi")
    page.do_action("screen", USB1["serial"])
    qtbot.waitUntil(lambda: page.scrcpy.is_running(USB1["serial"]), timeout=10000)
    qtbot.waitUntil(lambda: any("--serial" in c["argv"] for c in fake.scrcpy_calls()), timeout=10000)
    launch = next(c for c in fake.scrcpy_calls() if "--serial" in c["argv"])
    assert "--no-control" not in launch["argv"], "mouse and keyboard control enabled"
    page.scrcpy.stop(USB1["serial"], wait=True)


def test_view_only_fallback_and_live_input_blocked_signal(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page._launch_screen(page.device(USB1["serial"]), read_only=True)
    qtbot.waitUntil(lambda: any("--serial" in c["argv"] for c in fake.scrcpy_calls()), timeout=10000)
    assert "--no-control" in next(c for c in fake.scrcpy_calls() if "--serial" in c["argv"])["argv"]
    page.scrcpy.stop(USB1["serial"], wait=True)
    # a phone that refuses input while mirroring is reported at once (window still open)
    (fake.base / "scrcpy_mode").write_text("inject")
    page._control_blocked = lambda s: None          # keep the modal dialog out of the test
    with qtbot.waitSignal(page.scrcpy.control_blocked, timeout=15000) as sig:
        page._launch_screen(page.device(USB1["serial"]))
    assert sig.args == [USB1["serial"]] and page.scrcpy.is_running(USB1["serial"])
    page.scrcpy.stop(USB1["serial"], wait=True)


# ---------------------------------------------------------------------------- phone display off while mirroring
def test_screen_with_phone_display_off(qtbot, window, fake):
    from app.android.scrcpy import ScrcpyOptions, build_args
    ctx, w = window
    fake.set(devices=[USB1])
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page.do_action("screen_private_full", USB1["serial"])
    qtbot.waitUntil(lambda: any("--serial" in c["argv"] for c in fake.scrcpy_calls()), timeout=10000)
    argv = next(c for c in fake.scrcpy_calls() if "--serial" in c["argv"])["argv"]
    assert "--turn-screen-off" in argv and "--stay-awake" in argv and "--fullscreen" in argv
    assert "--screen-off-timeout=14400" in argv and "--no-control" not in argv
    page.scrcpy.stop(USB1["serial"], wait=True)
    # old scrcpy (< 3.0) has no --screen-off-timeout; view-only cannot turn the display off
    old = build_args(["scrcpy"], "S1", "T", ScrcpyOptions(turn_screen_off=True, screen_off_timeout=60), (2, 4))
    assert "--turn-screen-off" in old and not any(a.startswith("--screen-off-timeout") for a in old)
    ro = build_args(["scrcpy"], "S1", "T", ScrcpyOptions(turn_screen_off=True, read_only=True), (3, 1))
    assert "--turn-screen-off" not in ro and "--no-control" in ro


# ---------------------------------------------------------------------------- Screen Control tab
def test_phone_frame_touch_geometry(qtbot):
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QImage

    from app.ui.components.android.live_screen import LiveScreen

    live = LiveScreen(lambda: None)
    qtbot.addWidget(live)
    try:
        live.resize(640, 480)
        for width, height in ((1080, 2400), (2400, 1080)):
            live.image = QImage(width, height, QImage.Format_RGB32)
            r = live._target()
            assert live.to_device(r.center()) == (width // 2, height // 2)
            assert live.to_device(QPointF(r.left() - 3, r.center().y())) is None
            assert live.to_device(r.topRight()) is None
            assert live.to_device(r.bottomRight() - QPointF(r.width() / 4, r.height() / 4)) == (
                3 * width // 4, 3 * height // 4)
    finally:
        live.shutdown()


def test_screen_control_live_view_touch_keys_text(qtbot, window, fake):
    from PySide6.QtCore import QPoint, Qt as QtC
    ctx, w = window
    fake.set(devices=[USB1])
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"])
    qtbot.mouseClick(page.info_panel.phone, QtC.LeftButton)
    sc = page.screen_panel
    assert page.ws_tabs.currentWidget() is sc
    live = sc.live
    qtbot.waitUntil(lambda: live.image is not None, timeout=15000)
    assert (live.image.width(), live.image.height()) == (100, 200)
    sc.focus_mode.click()
    assert sc.sidebar.isHidden()
    sc.focus_mode.click()
    assert not sc.sidebar.isHidden()
    sc.pause.click()
    assert live.to_device(live._target().center()) is None
    sc.pause.click()
    qtbot.waitUntil(lambda: not live._message, timeout=10000)
    # click in the middle of the shown image → tap at the middle of the phone screen
    r = live._target()
    assert live.to_device(r.topLeft()) is None
    qtbot.mouseClick(live, QtC.LeftButton, pos=QPoint(int(r.center().x()), int(r.center().y())))
    qtbot.waitUntil(lambda: any(i[0] == "tap" for i in fake.state.get("inputs", [])), timeout=10000)
    tap = next(i for i in fake.state["inputs"] if i[0] == "tap")
    assert abs(int(tap[1]) - 50) <= 1 and abs(int(tap[2]) - 100) <= 1, tap
    # drag → swipe
    top = QPoint(int(r.center().x()), int(r.top() + r.height() * 0.8))
    bottom = QPoint(int(r.center().x()), int(r.top() + r.height() * 0.2))
    qtbot.mousePress(live, QtC.LeftButton, pos=top)
    qtbot.mouseRelease(live, QtC.LeftButton, pos=bottom)
    qtbot.waitUntil(lambda: any(i[0] == "swipe" for i in fake.state.get("inputs", [])), timeout=10000)
    # Home / Back / Recent buttons → key events 3 / 4 / 187
    for b in (sc.btn_home, sc.btn_back, sc.btn_recent):
        qtbot.mouseClick(b, QtC.LeftButton)
    qtbot.waitUntil(lambda: [i for i in fake.state.get("inputs", []) if i[0] == "keyevent"] ==
                    [["keyevent", "3"], ["keyevent", "4"], ["keyevent", "187"]], timeout=10000)
    # keyboard: type into the live screen and send text from the field
    live.setFocus()
    qtbot.keyClicks(live, "hi you")
    qtbot.keyClick(live, QtC.Key_Return)
    qtbot.waitUntil(lambda: ["text", "hi%syou"] in fake.state.get("inputs", []) and
                    ["keyevent", "66"] in fake.state.get("inputs", []), timeout=10000)
    sc.text.setText("abc")
    sc._send_text()
    qtbot.waitUntil(lambda: ["text", "abc"] in fake.state.get("inputs", []), timeout=10000)
    sc._call("notifications")
    qtbot.waitUntil(lambda: ["statusbar", "expand-notifications"] in fake.state.get("inputs", []), timeout=10000)
    # rotate + screenshot from the panel
    sc._act("rotate_1")
    qtbot.waitUntil(lambda: fake.state.get("settings", {}).get("user_rotation") == "1", timeout=10000)


def test_screen_control_reports_blocked_input(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1], input_blocked=True)
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "screen")
    sc = page.screen_panel
    sc._key("home")
    qtbot.waitUntil(lambda: sc.banner.isVisible(), timeout=10000)
    assert "USB debugging (Security settings)" in sc.banner.text()


# ---------------------------------------------------------------------------- keep mirroring when the phone would lock
def test_keep_awake_raises_and_restores_timeout(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1], settings={"screen_off_timeout": "60000"})
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "screen")
    qtbot.waitUntil(lambda: fake.state["settings"]["screen_off_timeout"] == "14400000", timeout=10000)
    assert ctx.settings.get("adb_saved_screen_timeouts") == {USB1["serial"]: 60000}
    page.show_overview()                                   # screen no longer shown → original value back
    qtbot.waitUntil(lambda: fake.state["settings"]["screen_off_timeout"] == "60000" and
                    ctx.settings.get("adb_saved_screen_timeouts") == {}, timeout=10000)


def test_leftover_timeout_restored_after_crash(qtbot, window, fake):
    ctx, w = window
    ctx.settings.set("adb_saved_screen_timeouts", {USB1["serial"]: 30000})   # Termora crashed while mirroring
    fake.set(devices=[USB1], settings={"screen_off_timeout": "14400000"})
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    qtbot.waitUntil(lambda: fake.state["settings"]["screen_off_timeout"] == "30000" and
                    ctx.settings.get("adb_saved_screen_timeouts") == {}, timeout=10000)


def test_locked_phone_shows_overlay_and_click_wakes(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1], asleep=True)
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page.open_device(USB1["serial"], "screen")
    sc = page.screen_panel
    qtbot.waitUntil(lambda: sc.live.sleeping and sc.banner.isVisible(), timeout=15000)
    assert "unlock" in sc.banner.text()
    from PySide6.QtCore import Qt as QtC
    qtbot.mouseClick(sc.live, QtC.LeftButton)              # click the "locked" overlay → wake
    qtbot.waitUntil(lambda: fake.state.get("inputs", [])[-2:] == [["keyevent", "224"], ["keyevent", "82"]],
                    timeout=10000)
    qtbot.waitUntil(lambda: not sc.live.sleeping and not sc.banner.isVisible(), timeout=15000)
    qtbot.waitUntil(lambda: sc.live.image is not None, timeout=10000)


def test_hd_window_always_keeps_phone_awake(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page._launch_screen(page.device(USB1["serial"]))
    qtbot.waitUntil(lambda: any("--serial" in c["argv"] for c in fake.scrcpy_calls()), timeout=10000)
    argv = next(c for c in fake.scrcpy_calls() if "--serial" in c["argv"])["argv"]
    assert "--stay-awake" in argv and "--screen-off-timeout=14400" in argv and "--turn-screen-off" not in argv
    page.scrcpy.stop(USB1["serial"], wait=True)


# ---------------------------------------------------------------------------- toolbar docked to the HD window
def test_toolbar_dock_position():
    from PySide6.QtCore import QRect, QSize
    from app.ui.components.android.screen_toolbar import dock_position
    screen = QRect(0, 0, 2560, 1600)
    size = QSize(69, 867)
    p = dock_position(QRect(13, 67, 648, 1449), screen, size)
    assert (p.x(), p.y()) == (13 + 648 + 4, 67 + 36)                     # right of the window, near the top
    full = dock_position(QRect(0, 0, 2560, 1600), screen, size)
    assert full.x() == 2560 - 69 - 4 and full.y() >= 0                 # fullscreen: inside the right edge
    low = dock_position(QRect(100, 1200, 400, 380), screen, size)
    assert low.y() + 867 <= 1600                                        # never below the screen
    right_edge = QRect(2160, 100, 400, 900)
    left = dock_position(right_edge, screen, size)
    assert left.x() + size.width() < right_edge.left()
    offscreen = dock_position(QRect(2500, 0, 700, 900), screen, size)
    assert screen.contains(QRect(offscreen, size))


def test_toolbar_recovers_after_window_changes(qtbot, window, monkeypatch):
    from unittest.mock import Mock

    from PySide6.QtCore import QRect, Qt

    from app.ui.components.android import screen_toolbar as dock

    _, w = window
    page = page_of(w)
    native = Mock()
    native.IsIconic.return_value = False
    native.IsWindowVisible.return_value = True
    native.GetWindow.return_value = 0
    native.GetWindowLongW.side_effect = lambda hwnd, _: 8 if hwnd == 101 else 0
    monkeypatch.setattr(dock, "IS_WINDOWS", True)
    monkeypatch.setattr(dock, "_user32", lambda: native)
    monkeypatch.setattr(dock, "window_pid", lambda hwnd: 42)
    monkeypatch.setattr(dock, "find_window", Mock(side_effect=[101, 0, 102]))
    monkeypatch.setattr(dock, "monitor_rect", lambda _: QRect(0, 0, 3840, 2160))
    monkeypatch.setattr(dock, "window_rect", lambda _: QRect(50, 50, 800, 300))
    monkeypatch.setattr(dock, "style_mirror", Mock())
    monkeypatch.setattr(page.scrcpy, "pid_of", lambda _: 42)
    tb = dock.ScreenToolbar(page, USB1["serial"], 42)
    qtbot.addWidget(tb)
    tb.setAttribute(Qt.WA_DontShowOnScreen)
    monkeypatch.setattr(tb, "_move_physical", Mock())
    tb._follow_win32()
    assert tb.isVisible() and not tb.buttons["power"].isHidden()
    assert native.SetWindowLongPtrW.call_args.args[2].value == 101
    assert native.SetWindowPos.call_args.args[1].value == dock.wintypes.HWND(-1).value

    native.IsIconic.return_value = True
    tb._follow_win32()
    assert not tb.isVisible()
    native.IsIconic.return_value = False
    tb._follow_win32()
    assert tb.isVisible()

    # Native visibility can be lost even though Qt still thinks the toolbar is shown.
    native.IsWindowVisible.side_effect = lambda hwnd: hwnd == 101
    tb._follow_win32()
    native.ShowWindow.assert_called_once_with(int(tb.winId()), 4)
    monkeypatch.setattr(dock, "window_pid", lambda hwnd: 0 if hwnd == 101 else 42)
    tb._follow_win32()
    assert tb.timer.isActive() and not tb.isVisible()
    native.IsWindowVisible.side_effect = None
    tb._follow_win32()
    assert tb.hwnd == 102 and tb.isVisible()
    assert native.SetWindowLongPtrW.call_args.args[2].value == 102
    tb.timer.stop()


def test_toolbar_hover_names(qtbot, window):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QEnterEvent
    from PySide6.QtWidgets import QApplication

    from app.ui.components.android.screen_toolbar import ScreenToolbar

    _, w = window
    tb = ScreenToolbar(page_of(w), USB1["serial"], 0)
    qtbot.addWidget(tb)
    tb.timer.stop()
    tb.setAttribute(Qt.WA_DontShowOnScreen)
    tb._popup.setAttribute(Qt.WA_DontShowOnScreen)
    tb.show()
    point = QPointF(1, 1)
    for key, button in tb.buttons.items():
        QApplication.sendEvent(button, QEnterEvent(point, point, point))
        assert tb.hover_label.isVisible()
        assert tb.hover_label.text() == button.accessibleName() != ""
        if key == "display":
            tb.display_off = True
            tb.refresh_icons()
            assert tb.hover_label.text() == "Turn phone display on (Alt+Shift+O)"
        QApplication.sendEvent(button, QEvent(QEvent.Leave))
        assert not tb.hover_label.isVisible()
    QApplication.sendEvent(tb.buttons["home"], QEnterEvent(point, point, point))
    assert tb.hover_label.text() == "Home"
    tb.hide()
    assert not tb.hover_label.isVisible()


def test_toolbar_opens_with_screen_and_buttons_work(qtbot, window, fake):
    ctx, w = window
    fake.set(devices=[USB1])
    page = page_of(w)
    w.navigate("devices")
    wait_devices(qtbot, page, 1, ready=1)
    page._launch_screen(page.device(USB1["serial"]))
    qtbot.waitUntil(lambda: USB1["serial"] in page.toolbars, timeout=10000)
    tb = page.toolbars[USB1["serial"]]
    assert {"home", "back", "recent", "power", "vol_up", "vol_down", "notifications", "wake", "touches",
            "display", "fullscreen", "rotate", "screenshot", "record"} <= set(tb.buttons)
    tb._fit(640)
    assert tb.height() <= 640 and not tb.buttons["wake"].isHidden()
    tb._fit(320)
    assert tb.height() <= 320 and tb.buttons["wake"].isHidden()
    assert not tb.buttons["back"].isHidden()
    tb.buttons["collapse"].click()
    assert tb.height() < 120 and tb.buttons["back"].isHidden()
    assert not tb.buttons["menu"].isHidden()
    tb.buttons["collapse"].click()
    tb._fit(800)
    assert all(not b.isHidden() for b in tb.buttons.values())
    for key in ("home", "back", "recent", "vol_up"):
        tb.buttons[key].click()
    qtbot.waitUntil(lambda: [i for i in fake.state.get("inputs", []) if i[0] == "keyevent"] ==
                    [["keyevent", "3"], ["keyevent", "4"], ["keyevent", "187"], ["keyevent", "24"]], timeout=10000)
    tb.buttons["notifications"].click()
    qtbot.waitUntil(lambda: ["statusbar", "expand-notifications"] in fake.state.get("inputs", []), timeout=10000)
    tb.buttons["touches"].click()
    qtbot.waitUntil(lambda: fake.state.get("settings", {}).get("show_touches") == "1", timeout=10000)
    qtbot.waitUntil(lambda: tb.buttons["touches"].property("active") is True)
    # closing the screen closes the toolbar and restores "show touches"
    page.scrcpy.stop(USB1["serial"], wait=True)
    qtbot.waitUntil(lambda: USB1["serial"] not in page.toolbars, timeout=10000)
    qtbot.waitUntil(lambda: fake.state.get("settings", {}).get("show_touches") == "0", timeout=10000)
    ctx.settings.set("scrcpy_side_toolbar", False)
    page._launch_screen(page.device(USB1["serial"]))
    qtbot.waitUntil(lambda: page.scrcpy.is_running(USB1["serial"]), timeout=10000)
    qtbot.wait(300)
    assert USB1["serial"] not in page.toolbars, "toolbar can be switched off in Settings"
    page.scrcpy.stop(USB1["serial"], wait=True)
