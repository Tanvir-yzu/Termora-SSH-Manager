"""Side toolbar docked to the scrcpy HD window (like QtScrcpy).

A slim vertical bar of icon buttons stays attached to the right edge of the scrcpy window: it follows the
window when it moves or resizes, hides while it is minimised, sits inside the right edge in fullscreen and
closes with it. Windows only (it tracks the scrcpy window with Win32); elsewhere it floats on its own.

Phone actions (Home, Back, Recent, Power, Volume, Notifications, Wake, Show touches, Rotate phone,
Screenshot, Record) go over ADB. scrcpy-only features (fullscreen, phone display off / on, rotate the
window) are sent to the scrcpy window as its keyboard shortcuts (Alt+F, Alt+O, Alt+Shift+O, Alt+←/→).
"""
from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QMenu, QToolButton, QVBoxLayout, QWidget

from app.ui.components import icons
from app.ui.themes import theme
from app.workers.tasks import run_task

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"
GAP = 4


def dock_position(target: QRect, screen: QRect, size: QSize) -> QPoint:
    """Where the toolbar goes (physical pixels): right of the window, top-aligned; inside the right edge
    when there is no room (fullscreen / window at the screen edge)."""
    x = target.right() + 1 + GAP
    if x + size.width() > screen.right() + 1:
        x = target.right() + 1 - size.width() - GAP
    y = max(screen.top(), min(target.top() + 36, screen.bottom() + 1 - size.height()))
    return QPoint(x, y)


# ------------------------------------------------------------------------------------------------ Win32
def _user32():
    import ctypes
    return ctypes.windll.user32


def find_window(pid: int) -> int:
    """The visible top-level window of process ``pid`` (0 if none yet)."""
    if not IS_WINDOWS:
        return 0
    import ctypes
    from ctypes import wintypes
    u = _user32()
    found: list[int] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _l):
        owner = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and u.IsWindowVisible(hwnd) and u.GetWindowTextLengthW(hwnd) > 0:
            found.append(hwnd)
            return False
        return True

    u.EnumWindows(proc(cb), 0)
    return found[0] if found else 0


def window_rect(hwnd: int) -> QRect | None:
    import ctypes
    from ctypes import wintypes
    r = wintypes.RECT()
    if not _user32().GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return QRect(r.left, r.top, r.right - r.left, r.bottom - r.top)


def monitor_rect(hwnd: int) -> QRect:
    import ctypes
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]
    u = _user32()
    mon = u.MonitorFromWindow(hwnd, 2)          # MONITOR_DEFAULTTONEAREST
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    u.GetMonitorInfoW(mon, ctypes.byref(mi))
    w = mi.rcWork
    return QRect(w.left, w.top, w.right - w.left, w.bottom - w.top)


def send_shortcut(hwnd: int, vk: int, shift: bool = False) -> None:
    """Bring the scrcpy window to the front and press Alt(+Shift)+key (scrcpy's shortcut modifier)."""
    import time
    u = _user32()
    VK_LMENU, VK_LSHIFT, KEYUP = 0xA4, 0xA0, 0x0002
    u.SetForegroundWindow(hwnd)
    time.sleep(0.05)
    u.keybd_event(VK_LMENU, 0, 0, 0)
    if shift:
        u.keybd_event(VK_LSHIFT, 0, 0, 0)
    u.keybd_event(vk, 0, 0, 0)
    u.keybd_event(vk, 0, KEYUP, 0)
    if shift:
        u.keybd_event(VK_LSHIFT, 0, KEYUP, 0)
    u.keybd_event(VK_LMENU, 0, KEYUP, 0)


VK = {"F": 0x46, "O": 0x4F, "LEFT": 0x25, "RIGHT": 0x27}


# ------------------------------------------------------------------------------------------------ toolbar
class ScreenToolbar(QFrame):
    _errors = Signal(str)

    def __init__(self, page, serial: str, pid: int):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
                         | (Qt.WindowStaysOnTopHint if not IS_WINDOWS else Qt.Widget))
        self.page = page
        self.ctx = page.ctx
        self.serial = serial
        self.pid = pid
        self.hwnd = 0
        self._owned = False
        self.display_off = False
        self.touches_on: bool | None = None
        self._touches_original: str | None = None
        self.setObjectName("ScreenToolbar")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose)
        v = QVBoxLayout(self)
        v.setContentsMargins(5, 6, 5, 6)
        v.setSpacing(3)
        self.buttons: dict[str, QToolButton] = {}
        spec = [
            ("menu", "smartphone", "Termora — device menu", self._menu),
            ("fullscreen", "maximize", "Fullscreen (Alt+F)", lambda: self._shortcut("F")),
            None,
            ("notifications", "chevrons-down", "Open notifications", lambda: self._control("notifications")),
            ("wake", "circle", "Wake the phone / show the lock screen", lambda: self._control("wake")),
            ("touches", "eye", "Show touches on the phone", self._toggle_touches),
            ("display", "eye-off", "Phone display off — keep mirroring (Alt+O)", self._toggle_display),
            ("power", "power", "Power button", lambda: self._key("power")),
            ("vol_up", "volume-up", "Volume up", lambda: self._key("volume_up")),
            ("vol_down", "volume-down", "Volume down", lambda: self._key("volume_down")),
            None,
            ("recent", "recent", "Recent apps", lambda: self._key("recent")),
            ("home", "square", "Home", lambda: self._key("home")),
            ("back", "arrow-left", "Back", lambda: self._key("back")),
            None,
            ("rotate", "rotate", "Rotate the window (Alt+→)", lambda: self._shortcut("RIGHT")),
            ("screenshot", "camera", "Screenshot to this PC", lambda: self.page.do_action("screenshot", serial)),
            ("record", "play", "Start / stop recording", lambda: self.page.do_action("record", serial)),
        ]
        for item in spec:
            if item is None:
                sep = QFrame()
                sep.setObjectName("ToolbarSep")
                sep.setFixedHeight(1)
                v.addWidget(sep)
                continue
            key, icon, tip, fn = item
            b = QToolButton()
            b.setObjectName("ToolbarButton")
            b.setToolTip(tip)
            b.setIconSize(QSize(18, 18))
            b.setFixedSize(34, 34)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, f=fn: f())
            v.addWidget(b)
            self.buttons[key] = b
        self.refresh_icons()
        self.adjustSize()
        import queue
        import threading
        self._queue: queue.Queue = queue.Queue()
        self._errors.connect(lambda m: self.page.toast(m, "error"))
        threading.Thread(target=self._worker, daemon=True, name="toolbar-input").start()
        self.timer = QTimer(self, interval=60, timeout=self._follow)
        self._tries = 0
        self.timer.start()
        if not IS_WINDOWS:
            self.show()

    # -- appearance -----------------------------------------------------------------------------------------
    def refresh_icons(self) -> None:
        p = theme.current()
        names = {"menu": "smartphone", "fullscreen": "maximize", "notifications": "chevrons-down", "wake": "circle",
                 "touches": "eye", "display": "eye-off", "power": "power", "vol_up": "volume-up",
                 "vol_down": "volume-down", "recent": "recent", "home": "square", "back": "arrow-left",
                 "rotate": "rotate", "screenshot": "camera", "record": "play"}
        recording = self.page.recorder.is_recording(self.serial)
        for key, b in self.buttons.items():
            color = p.text
            if key == "menu":
                color = p.success
            elif key == "display" and self.display_off:
                color = p.cyan
            elif key == "touches" and self.touches_on:
                color = p.cyan
            elif key == "record" and recording:
                color = p.danger
            name = "stop" if key == "record" and recording else names[key]
            b.setIcon(icons.icon(name, color, 18))

    # -- docking --------------------------------------------------------------------------------------------
    def _follow(self) -> None:
        if not IS_WINDOWS:
            return
        try:
            self._follow_win32()
        except Exception as e:  # noqa: BLE001 - a transient Win32 failure must not kill the follow timer
            log.debug("Toolbar follow tick failed: %s", e)

    def _follow_win32(self) -> None:
        if not self.hwnd:
            self._tries += 1
            self.hwnd = find_window(self.pid)
            if not self.hwnd:
                if self._tries > 400:          # ~24 s without a window: give up quietly
                    self.close()
                return
            self._attach()
        u = _user32()
        if not u.IsWindow(self.hwnd):
            self.close()
            return
        if u.IsIconic(self.hwnd) or not u.IsWindowVisible(self.hwnd):
            if self.isVisible():
                self.hide()
            return
        rect = window_rect(self.hwnd)
        if rect is None:
            return
        pos = dock_position(rect, monitor_rect(self.hwnd), self._physical_size())
        first = not self.isVisible()
        if first:
            self.show()
        self._move_physical(pos)
        self._keep_above(first)
        if self.buttons["record"].property("rec") != self.page.recorder.is_recording(self.serial):
            self.buttons["record"].setProperty("rec", self.page.recorder.is_recording(self.serial))
            self.refresh_icons()

    def _keep_above(self, force: bool = False) -> None:
        """Keep the bar directly above the scrcpy window while the user works with either of them."""
        u = _user32()
        mine = int(self.winId())
        fg = u.GetForegroundWindow()
        if not (force or fg in (self.hwnd, mine)):
            return
        SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0010
        on_top = bool(self.property("on_top"))
        insert = -1 if on_top else 0            # HWND_TOPMOST when the screen is pinned on top, else HWND_TOP
        if u.GetWindow(mine, 3) != self.hwnd or force:   # GW_HWNDPREV ≠ scrcpy → not right above it yet
            u.SetWindowPos(mine, insert, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def _attach(self) -> None:
        """Make the scrcpy window the owner: the bar stays above it and minimises with it."""
        try:
            import ctypes
            GWLP_HWNDPARENT = -8
            ctypes.windll.user32.SetWindowLongPtrW(int(self.winId()), GWLP_HWNDPARENT, self.hwnd)
            self._owned = True
        except Exception as e:  # noqa: BLE001
            log.debug("Could not attach toolbar: %s", e)
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)

    def _physical_size(self) -> QSize:
        ratio = self.devicePixelRatioF() or 1.0
        return QSize(int(self.width() * ratio), int(self.height() * ratio))

    def _move_physical(self, pos: QPoint) -> None:
        import ctypes
        SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
        ctypes.windll.user32.SetWindowPos(int(self.winId()), 0, pos.x(), pos.y(), 0, 0,
                                          SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)

    # -- actions --------------------------------------------------------------------------------------------
    def _control(self, method: str, *args) -> None:
        """Phone actions go through one ordered queue (fast clicks reach the phone in click order)."""
        self._queue.put((method, args))

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            method, args = item
            try:
                getattr(self.ctx.android.control, method)(self.serial, *args)
            except Exception as e:  # noqa: BLE001 - shown as a toast on the GUI thread
                self._errors.emit(getattr(e, "user_message", "") or str(e))

    def _key(self, name: str) -> None:
        self._control("key", name)

    def _shortcut(self, key: str, shift: bool = False) -> None:
        if IS_WINDOWS and self.hwnd:
            send_shortcut(self.hwnd, VK[key], shift)

    def _toggle_display(self) -> None:
        self.display_off = not self.display_off
        self._shortcut("O", shift=not self.display_off)       # Alt+O off · Alt+Shift+O on
        self.buttons["display"].setToolTip("Phone display on (Alt+Shift+O)" if self.display_off
                                           else "Phone display off — keep mirroring (Alt+O)")
        self.refresh_icons()

    def _toggle_touches(self) -> None:
        ctl = self.ctx.android.control

        def work():
            if self._touches_original is None:
                self._touches_original = ctl._shell(self.serial, "settings get system show_touches").strip() or "0"
            on = not bool(self.touches_on)
            ctl._shell(self.serial, f"settings put system show_touches {1 if on else 0}")
            return on

        def done(on: bool) -> None:
            self.touches_on = on
            self.refresh_icons()

        run_task(work, on_done=done, on_error=lambda e: self.page.toast(str(e), "error"), context=self)

    def _menu(self) -> None:
        m = QMenu(self)
        muted = theme.current().muted
        top = m.addAction(icons.icon("pin", muted, 16), "Keep the screen window on top")
        top.setCheckable(True)
        top.setChecked(bool(self.property("on_top")))
        top.toggled.connect(self._set_on_top)
        m.addAction(icons.icon("smartphone", muted, 16), "Open the device in Termora",
                    lambda: (self.page.shell.bring_to_front(), self.page.shell.navigate("devices"),
                             self.page.open_device(self.serial, "screen")))
        m.addSeparator()
        m.addAction(icons.icon("x", theme.current().danger, 16), "Close the screen",
                    lambda: self.page.scrcpy.stop(self.serial))
        m.exec(self.buttons["menu"].mapToGlobal(QPoint(-m.sizeHint().width() - 4, 0)))

    def _set_on_top(self, on: bool) -> None:
        self.setProperty("on_top", on)
        if IS_WINDOWS and self.hwnd:
            import ctypes
            HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
            SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0010
            ctypes.windll.user32.SetWindowPos(self.hwnd, HWND_TOPMOST if on else HWND_NOTOPMOST, 0, 0, 0, 0,
                                              SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def cleanup(self) -> None:
        """Stop following, end the input worker and restore "show touches" (idempotent)."""
        if getattr(self, "_cleaned", False):
            return
        self._cleaned = True
        self.timer.stop()
        self._queue.put(None)
        # The original is captured in the worker *before* the setting is changed, so restore whenever it was
        # captured — also when the screen closes before the toggle's GUI callback set ``touches_on``.
        if self._touches_original is not None:
            original = self._touches_original
            ctl, serial = self.ctx.android.control, self.serial
            run_task(lambda: ctl._shell(serial, f"settings put system show_touches {original}"))

    def closeEvent(self, e) -> None:
        self.cleanup()
        super().closeEvent(e)
