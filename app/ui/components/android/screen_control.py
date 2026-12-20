"""Screen Control tab: live phone screen (embedded) + control panel.

Live screen · mouse touch control · keyboard input · Home / Back / Recent · screenshot · screen
recording · fullscreen (HD window) · rotate screen — all in one place.
"""
from __future__ import annotations

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QScrollArea, QVBoxLayout,
                               QWidget)

from app.android.models import AndroidDevice
from app.ui.components.android.live_screen import LiveScreen
from app.ui.components.widgets import IconLabel, button, fmt_duration, label, set_icon, tool_button


def _section(title: str, icon: str) -> tuple[QFrame, QVBoxLayout]:
    box = QFrame()
    box.setObjectName("GlassCard")
    v = QVBoxLayout(box)
    v.setContentsMargins(14, 12, 14, 12)
    v.setSpacing(8)
    head = QHBoxLayout()
    head.addWidget(IconLabel(icon, "cyan", 15))
    head.addWidget(label(title, "h2"))
    head.addStretch(1)
    v.addLayout(head)
    return box, v


class ScreenControlPanel(QWidget):
    def __init__(self, page, parent: QWidget | None = None):
        super().__init__(parent)
        self.page = page
        self.ctx = page.ctx
        self.dev: AndroidDevice | None = None
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 12, 12, 12)
        h.setSpacing(14)

        # -- live screen -------------------------------------------------------------------------------------
        left = QFrame()
        left.setObjectName("GlassCard")
        lv = QVBoxLayout(left)
        lv.setContentsMargins(12, 10, 12, 10)
        top = QHBoxLayout()
        top.addWidget(IconLabel("smartphone", "cyan", 15))
        top.addWidget(label("Phone screen", "h2"))
        top.addStretch(1)
        self.fps = label("", "subtle")
        top.addWidget(self.fps)
        self.pause = QCheckBox("Pause")
        self.pause.toggled.connect(lambda on: self.live.set_paused(on))
        top.addWidget(self.pause)
        self.focus_mode = tool_button("maximize", "Hide or show the controls panel", self._toggle_controls)
        self.focus_mode.setCheckable(True)
        self.focus_mode.setAccessibleName("Focus mode")
        top.addWidget(self.focus_mode)
        lv.addLayout(top)
        self.live = LiveScreen(lambda: self.ctx.android.control,
                               keep_awake=page.keep_awake if self.ctx.settings.get("adb_keep_awake") else None)
        self.live.sleeping_changed.connect(self._sleeping)
        self.live.fps_changed.connect(lambda f: self.fps.setText(f"{f:.1f} fps preview"))
        self.live.input_blocked.connect(self._blocked)
        lv.addWidget(self.live, 1)
        nav = QHBoxLayout()
        self.btn_back = button("Back", "arrow-left", None, "Back (also right-click or Esc on the screen)",
                               lambda: self._key("back"))
        self.btn_home = button("Home", "home", "primary", on_click=lambda: self._key("home"))
        self.btn_recent = button("Recent", "grid", None, "Recent apps", lambda: self._key("recent"))
        for b in (self.btn_back, self.btn_home, self.btn_recent):
            b.setMinimumHeight(36)
            nav.addWidget(b, 1)
        lv.addLayout(nav)
        tips = label("Click to tap  ·  Drag to swipe  ·  Right-click to go back  ·  Type to enter text", "muted", wrap=True)
        tips.setAlignment(Qt.AlignCenter)
        lv.addWidget(tips)
        h.addWidget(left, 3)

        # -- controls ----------------------------------------------------------------------------------------
        self.sidebar = scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setMinimumWidth(330)
        side = QWidget()
        side.setObjectName("ScrollContent")
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 4, 0)
        sv.setSpacing(12)
        scroll.setWidget(side)
        h.addWidget(scroll, 2)

        self.banner = label("", "warning", wrap=True)
        self.banner.hide()
        sv.addWidget(self.banner)

        box, v = _section("HD live window", "cast")
        v.addWidget(label("Smooth 60 fps video with full mouse and keyboard control (scrcpy). Alt+F fullscreen, "
                          "Alt+O phone display off.", "subtle", wrap=True))
        row = QGridLayout()
        self.btn_hd = button("Open HD window", "cast", "primary", on_click=lambda: self._act("screen"))
        self.btn_full = button("Fullscreen", "maximize", None, on_click=lambda: self._act("screen_full"))
        self.btn_dark = button("Phone display off", "moon", None, on_click=lambda: self._act("screen_private"))
        row.addWidget(self.btn_hd, 0, 0, 1, 2)
        row.addWidget(self.btn_full, 1, 0)
        row.addWidget(self.btn_dark, 1, 1)
        v.addLayout(row)
        sv.addWidget(box)

        box, v = _section("Phone controls", "smartphone")
        self.btn_wake = button("Wake / unlock", "sun", None, "Turn the phone's screen on and show the lock "
                               "screen (unlock it in the preview or the HD window)", lambda: self._call("wake"))
        v.addWidget(self.btn_wake)
        extra = QHBoxLayout()
        for icon, tip, fn in (("power", "Power button: turns the screen off and locks the phone",
                               lambda: self._key("power")),
                              ("chevron-down", "Volume down", lambda: self._key("volume_down")),
                              ("arrow-up", "Volume up", lambda: self._key("volume_up")),
                              ("bell", "Open notifications", lambda: self._call("notifications")),
                              ("settings", "Open quick settings", lambda: self._call("quick_settings"))):
            extra.addWidget(tool_button(icon, tip, fn))
        extra.addStretch(1)
        v.addLayout(extra)
        sv.addWidget(box)

        box, v = _section("Keyboard", "edit")
        v.addWidget(label("Click the live screen and type, or send text to the focused field on the phone "
                          "(ASCII; use the HD window for other characters).", "subtle", wrap=True))
        kb = QHBoxLayout()
        self.text = QLineEdit()
        self.text.setPlaceholderText("Text to type on the phone…")
        self.text.returnPressed.connect(self._send_text)
        kb.addWidget(self.text, 1)
        kb.addWidget(button("Send", "arrow-right", None, on_click=self._send_text))
        v.addLayout(kb)
        keys = QHBoxLayout()
        for text, name in (("Enter", "enter"), ("⌫", "backspace"), ("Tab", "tab"), ("◀", "left"), ("▶", "right")):
            keys.addWidget(button(text, None, "ghost", on_click=lambda n=name: self._key(n)))
        keys.addStretch(1)
        v.addLayout(keys)
        sv.addWidget(box)

        box, v = _section("Capture", "camera")
        cap = QHBoxLayout()
        self.btn_shot = button("Screenshot", "camera", None, on_click=lambda: self._act("screenshot"))
        self.btn_rec = button("Record", "play", None, on_click=lambda: self._act("record"))
        cap.addWidget(self.btn_shot)
        cap.addWidget(self.btn_rec)
        v.addLayout(cap)
        self.rec_status = label("", "badge-danger")
        self.rec_status.hide()
        v.addWidget(self.rec_status)
        sv.addWidget(box)

        box, v = _section("Rotate screen", "refresh")
        rot = QGridLayout()
        for n, (text, key) in enumerate((("Portrait", "rotate_0"), ("Landscape", "rotate_1"),
                                         ("Upside down", "rotate_2"), ("Landscape ↺", "rotate_3"))):
            rot.addWidget(button(text, None, None, on_click=lambda k=key: self._act(k, refresh=1500)), n // 2, n % 2)
        rot.addWidget(button("Auto-rotate", "refresh", "ghost", on_click=lambda: self._act("rotate_auto")), 2, 0, 1, 2)
        v.addLayout(rot)
        sv.addWidget(box)
        sv.addStretch(1)
        self._timer = QTimer(self, interval=1000, timeout=self._tick)
        self._timer.start()
        self._controls = [self.btn_hd, self.btn_full, self.btn_dark, self.btn_back, self.btn_home, self.btn_recent,
                          self.btn_wake,
                          self.text, self.btn_shot, self.btn_rec]

    # -- device ---------------------------------------------------------------------------------------------
    def _toggle_controls(self):
        self.sidebar.setVisible(not self.focus_mode.isChecked())
        self.live.setFocus()

    def set_device(self, dev: AndroidDevice | None) -> None:
        if not dev or not self.dev or dev.serial != self.dev.serial or not dev.ready:
            self.fps.clear()
            self.text.clear()
            self.banner.hide()
        self.dev = dev
        ready = bool(dev and dev.ready)
        self.live.set_device(dev.serial if ready else None)
        self.pause.setEnabled(ready)
        if not ready:
            self.pause.setChecked(False)
        for w in self._controls:
            w.setEnabled(ready)

        self._tick()

    def _serial(self) -> str:
        return self.dev.serial if self.dev and self.dev.ready else ""

    # -- actions --------------------------------------------------------------------------------------------
    def _act(self, key: str, refresh: int = 400) -> None:
        if self._serial():
            self.page.do_action(key, self._serial())
            QTimer.singleShot(refresh, self.live.refresh_soon)
            QTimer.singleShot(300, self._tick)

    def _key(self, name: str) -> None:
        self.live.key(name)

    def _call(self, method: str) -> None:
        self.live.call(method)

    def _send_text(self) -> None:
        text = self.text.text()
        if text:
            self.live.type_text(text)
            self.text.clear()

    def _sleeping(self, asleep: bool) -> None:
        if asleep:
            self.banner.setText("Wake the phone, then unlock it in the preview.")
            self.banner.setProperty("locked", True)
            self.banner.show()
        elif self.banner.property("locked"):
            self.banner.setProperty("locked", False)
            self.banner.hide()

    def _blocked(self, message: str) -> None:
        self.banner.setText("⚠ " + message)
        self.banner.show()

    def _tick(self) -> None:
        serial = self._serial()
        rec = self.page.recorder.active() if serial else []
        mine = next((r for r in rec if r.serial == serial), None)
        if mine:
            self.rec_status.setText(f"  ●  Recording {fmt_duration(mine.elapsed)}" +
                                    (" — stopping…" if mine.stopping else ""))
            self.rec_status.show()
            self.btn_rec.setText("Stop recording")
            set_icon(self.btn_rec, "stop", "danger")
        else:
            self.rec_status.hide()
            self.btn_rec.setText("Record")
            set_icon(self.btn_rec, "play", "muted")
        running = bool(serial) and self.page.scrcpy.is_running(serial)
        self.btn_hd.setText("Close HD window" if running else "Open HD window")

    def shutdown(self) -> None:
        self._timer.stop()
        self.live.shutdown()


__all__ = ["ScreenControlPanel", "Qt"]
