"""Side toolbar docked to the scrcpy HD window (like QtScrcpy).

A slim vertical bar of icon buttons stays attached to the right edge of the scrcpy window: it follows the
window when it moves or resizes, hides while it is minimised, sits inside the right edge in fullscreen and
closes with it. Windows only (it tracks the scrcpy window with Win32); elsewhere it floats on its own.

Phone actions (Home, Back, Recent, Power, Volume, Notifications, Wake, Show touches, Rotate phone,
Screenshot, Record) go over ADB. scrcpy-only features (fullscreen, phone display off / on, rotate the
window) are sent to the scrcpy window as its keyboard shortcuts (Alt+F, Alt+O, Alt+Shift+O, Alt+←/→).
"""
from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QLayout,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.ui.components import icons
from app.ui.themes import theme
from app.workers.tasks import run_task

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"
GAP = 4


def dock_position(target: QRect, screen: QRect, size: QSize) -> QPoint:
    """Prefer the right, then the left, then inside the screen for fullscreen mirrors."""
    x = target.right() + 1 + GAP
    if x + size.width() > screen.right() + 1:
        left = target.left() - size.width() - GAP
        x = left if left >= screen.left() else target.right() + 1 - size.width() - GAP
    x = max(screen.left(), min(x, screen.right() + 1 - size.width()))
    y = max(screen.top(), min(target.top() + 36, screen.bottom() + 1 - size.height()))
    return QPoint(x, y)


# ------------------------------------------------------------------------------------------------ Win32
def _user32():
    return ctypes.windll.user32


def window_pid(hwnd: int) -> int:
    owner = wintypes.DWORD()
    _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
    return owner.value


def is_pinned(hwnd: int) -> bool:
    return bool(_user32().GetWindowLongW(hwnd, -20) & 0x00000008)  # GWL_EXSTYLE, WS_EX_TOPMOST


def set_pinned(hwnd: int, on: bool) -> None:
    # HWND_TOPMOST and HWND_NOTOPMOST are pointer-sized sentinel values on 64-bit Windows.
    after = wintypes.HWND(-1 if on else -2)
    _user32().SetWindowPos(hwnd, after, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # no size/move/activate


def find_window(pid: int) -> int:
    """The visible top-level window of process ``pid`` (0 if none yet)."""
    if not IS_WINDOWS:
        return 0
    u = _user32()
    found: list[int] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _l):
        if window_pid(hwnd) == pid and u.IsWindowVisible(hwnd) and u.GetWindowTextLengthW(hwnd) > 0:
            found.append(hwnd)
            return False
        return True

    u.EnumWindows(proc(cb), 0)
    return found[0] if found else 0


def window_rect(hwnd: int) -> QRect | None:
    r = wintypes.RECT()
    if not _user32().GetWindowRect(hwnd, ctypes.byref(r)):
        return None
    return QRect(r.left, r.top, r.right - r.left, r.bottom - r.top)


def style_mirror(hwnd: int) -> None:
    """Use Windows 11's native caption, border and corner options without replacing SDL's frame."""
    if not IS_WINDOWS or sys.getwindowsversion().build < 22000:
        return

    def colorref(value: str) -> int:
        color = QColor(value)
        return color.red() | (color.green() << 8) | (color.blue() << 16)

    p = theme.current()
    # DWMWA_WINDOW_CORNER_PREFERENCE, BORDER_COLOR, CAPTION_COLOR and TEXT_COLOR.
    attrs = {33: 2, 34: colorref(p.border_strong), 35: colorref(p.surface), 36: colorref(p.text)}
    try:
        for attr, value in attrs.items():
            data = ctypes.c_uint(value)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr, ctypes.byref(data),
                                                       ctypes.sizeof(data))
    except OSError as exc:
        log.debug("Native caption styling unavailable: %s", exc)


def monitor_rect(hwnd: int) -> QRect:
    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]
    u = _user32()
    u.MonitorFromWindow.restype = wintypes.HANDLE
    mon = u.MonitorFromWindow(hwnd, 2)          # MONITOR_DEFAULTTONEAREST
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    u.GetMonitorInfoW(wintypes.HANDLE(mon), ctypes.byref(mi))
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
        session = next((s for s in page.scrcpy.sessions() if s.serial == serial), None)
        self.display_off = bool(session and session.options.turn_screen_off and not session.options.read_only)
        self.touches_on: bool | None = None
        self._touches_original: str | None = None
        self.setObjectName("ScreenToolbar")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("Termora mirror controls")
        self._hovered: QToolButton | None = None
        self._popup = QWidget(self, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput
                              | Qt.WindowDoesNotAcceptFocus)
        self._popup.setAttribute(Qt.WA_ShowWithoutActivating)
        self._popup.setAttribute(Qt.WA_TranslucentBackground)
        layout = QVBoxLayout(self._popup)
        layout.setContentsMargins(0, 0, 0, 0)
        self.hover_label = QLabel()
        self.hover_label.setObjectName("MirrorHoverLabel")
        self.hover_label.setTextFormat(Qt.PlainText)
        layout.addWidget(self.hover_label)
        self.collapsed = False
        self._layout_state = None
        self._available_height = 800
        self.buttons: dict[str, QToolButton] = {}
        self._icons: dict[str, str] = {}
        self._groups = []
        v = QVBoxLayout(self)
        v.setSizeConstraint(QLayout.SetFixedSize)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        groups = [
            [
                ("menu", "smartphone", "Device menu", self._menu),
                ("fullscreen", "maximize", "Fullscreen (Alt+F)", lambda: self._shortcut("F")),
                ("collapse", "chevrons-down", "Collapse controls", self._toggle_compact),
            ],
            [
                ("back", "arrow-left", "Back", lambda: self._key("back")),
                ("home", "circle", "Home", lambda: self._key("home")),
                ("recent", "recent", "Recent apps", lambda: self._key("recent")),
            ],
            [
                ("notifications", "bell", "Open notifications", lambda: self._control("notifications")),
                ("vol_up", "volume-up", "Volume up", lambda: self._key("volume_up")),
                ("vol_down", "volume-down", "Volume down", lambda: self._key("volume_down")),
                ("wake", "sun", "Wake the phone", lambda: self._control("wake")),
                ("power", "power", "Power button", lambda: self._key("power")),
            ],
            [
                ("touches", "eye", "Show touches", self._toggle_touches),
                ("display", "eye-off", "Turn phone display off (Alt+O)", self._toggle_display),
                ("rotate", "rotate", "Rotate the window (Alt+Right)", lambda: self._shortcut("RIGHT")),
                ("screenshot", "camera", "Save screenshot", lambda: page.do_action("screenshot", serial)),
                ("record", "record", "Start recording", lambda: page.do_action("record", serial)),
            ],
        ]
        for group in groups:
            capsule = QFrame()
            capsule.setObjectName("MirrorGroup")
            stack = QVBoxLayout(capsule)
            stack.setContentsMargins(5, 5, 5, 5)
            stack.setSpacing(1)
            keys = []
            for key, icon, tip, fn in group:
                b = QToolButton()
                b.setObjectName("ToolbarButton")
                b.setProperty("action", key)
                b.setToolTip(tip)
                b.setAccessibleName(tip)
                b.setCursor(Qt.PointingHandCursor)
                b.setFocusPolicy(Qt.NoFocus)
                b.installEventFilter(self)
                b.clicked.connect(lambda _=False, f=fn: f())
                stack.addWidget(b)
                self.buttons[key] = b
                self._icons[key] = icon
                keys.append(key)
            v.addWidget(capsule)
            self._groups.append((capsule, keys))
        self._fit(self._available_height)
        self.refresh_icons()
        import queue
        import threading
        self._queue: queue.Queue = queue.Queue()
        self._errors.connect(lambda m: self.page.toast(m, "error"))
        threading.Thread(target=self._worker, daemon=True, name="toolbar-input").start()
        self.timer = QTimer(self, interval=60, timeout=self._follow)
        self.timer.start()
        if not IS_WINDOWS:
            self.show()

    # -- appearance -----------------------------------------------------------------------------------------
    def eventFilter(self, obj, event):
        if isinstance(obj, QToolButton):
            kind = event.type()
            if kind == QEvent.ToolTip:
                return True  # Suppress Qt's delayed tooltip while the immediate label is visible.
            if kind == QEvent.Enter:
                self._hovered = obj
                self._show_label(obj)
            elif self._hovered is obj:
                if kind == QEvent.ToolTipChange:
                    self._show_label(obj)
                elif kind in (QEvent.Leave, QEvent.Hide, QEvent.MouseButtonPress):
                    self._hovered = None
                    self._popup.hide()
        return super().eventFilter(obj, event)

    def _show_label(self, button: QToolButton) -> None:
        self.hover_label.setText(button.toolTip())
        popup = self._popup
        popup.adjustSize()
        screen = button.screen().availableGeometry()
        origin = self.mapToGlobal(QPoint())
        x = origin.x() + self.width() + 8
        if x + popup.width() > screen.right() + 1:
            x = origin.x() - popup.width() - 8
        y = button.mapToGlobal(button.rect().center()).y() - popup.height() // 2
        popup.move(max(screen.left(), x), max(screen.top(), min(y, screen.bottom() + 1 - popup.height())))
        popup.show()

    def hideEvent(self, event) -> None:
        self._hovered = None
        self._popup.hide()
        super().hideEvent(event)

    def _toggle_compact(self) -> None:
        self.collapsed = not self.collapsed
        self._fit(self._available_height)
        self.refresh_icons()

    def _fit(self, height: int) -> None:
        """Fit the monitor in logical pixels, with the device menu retaining hidden actions."""
        self._available_height = height
        # Four capsule borders and padding, three gaps, plus one pixel between buttons.
        size = min(38, max(28, (height - 80) // len(self.buttons)))
        compact = height < 28 * len(self.buttons) + 80
        state = self.collapsed, compact, height < 310, size
        if state == self._layout_state:
            return
        self._layout_state = state
        visible = set(self.buttons)
        if compact:
            visible = {"menu", "fullscreen", "collapse", "back", "home", "recent", "screenshot", "record"}
        if self.collapsed or height < 310:
            visible = {"menu", "collapse"}
        for capsule, keys in self._groups:
            capsule.setVisible(bool(visible.intersection(keys)))
            for key in keys:
                b = self.buttons[key]
                b.setVisible(key in visible)
                b.setFixedSize(size, size)
                extent = 19 if size >= 34 else 16
                b.setIconSize(QSize(extent, extent))
            capsule.layout().invalidate()
            capsule.layout().activate()
        self.layout().invalidate()
        self.layout().activate()

    def refresh_icons(self) -> None:
        p = theme.current()
        recording = self.page.recorder.is_recording(self.serial)
        active = {"touches": self.touches_on, "display": self.display_off, "record": recording}
        tips = {
            "collapse": "Expand controls" if self.collapsed else "Collapse controls",
            "record": "Stop recording" if recording else "Start recording",
            "touches": "Hide touches" if self.touches_on else "Show touches",
            "display": "Turn phone display on (Alt+Shift+O)" if self.display_off else "Turn phone display off (Alt+O)",
        }
        for key, b in self.buttons.items():
            if key in tips:
                b.setToolTip(tips[key])
                b.setAccessibleName(tips[key])
            enabled = bool(active.get(key))
            color = {"menu": p.success, "home": p.accent, "power": p.danger,
                     "record": p.danger, "collapse": p.muted}.get(key, p.cyan if enabled else p.text)
            name = self._icons[key]
            if key == "record" and recording:
                name = "stop"
            elif key == "collapse" and not self.collapsed:
                name = "chevrons-up"
            elif key == "display" and self.display_off:
                name = "moon"
            b.setIcon(icons.icon(name, color, 19))
            if b.property("active") != enabled:
                b.setProperty("active", enabled)
                b.style().unpolish(b)
                b.style().polish(b)

    def refresh_theme(self) -> None:
        self.refresh_icons()
        if self.hwnd:
            style_mirror(self.hwnd)

    # -- docking --------------------------------------------------------------------------------------------
    def _follow(self) -> None:
        if not IS_WINDOWS:
            return
        try:
            self._follow_win32()
        except Exception as e:  # noqa: BLE001 - a transient Win32 failure must not kill the follow timer
            log.debug("Toolbar follow tick failed: %s", e)

    def _follow_win32(self) -> None:
        u = _user32()
        # SDL can replace its native window without ending the mirror session.
        if self.hwnd and (window_pid(self.hwnd) != self.pid or not u.IsWindowVisible(self.hwnd)):
            self.hwnd = 0
            self.hide()
        if not self.hwnd:
            if self.page.scrcpy.pid_of(self.serial) != self.pid:
                self.close()
                return
            self.hwnd = find_window(self.pid)
            if not self.hwnd:
                self.timer.setInterval(250)
                return
            self.timer.setInterval(60)
            style_mirror(self.hwnd)
        if u.IsIconic(self.hwnd):
            if self.isVisible():
                self.hide()
            return
        rect = window_rect(self.hwnd)
        if rect is None or rect.isEmpty():
            return
        screen = monitor_rect(self.hwnd)
        if screen.isEmpty():
            return
        ratio = self.devicePixelRatioF()
        # Rotating or shrinking the phone should not hide any controls.
        self._fit(int(screen.height() / ratio))
        pos = dock_position(rect, screen, self._physical_size())
        if not self.isVisible():
            self.show()
        mine = int(self.winId())
        # Qt may reset the native owner during show(), especially after a minimize/restore.
        if u.GetWindow(mine, 4) != self.hwnd:  # GW_OWNER
            u.SetWindowLongPtrW(mine, -8, wintypes.HWND(self.hwnd))  # GWLP_HWNDPARENT
        if not u.IsWindowVisible(mine):
            u.ShowWindow(mine, 4)  # SW_SHOWNOACTIVATE
        self._move_physical(pos)
        self._keep_above()

    def _keep_above(self) -> None:
        """Track the actual mirror pin state, including scrcpy's own always-on-top option."""
        u = _user32()
        mine = int(self.winId())
        pinned = is_pinned(self.hwnd)
        if is_pinned(mine) != pinned:
            set_pinned(mine, pinned)
        elif u.GetForegroundWindow() == self.hwnd and u.GetWindow(mine, 3) == self.hwnd:
            # GW_HWNDPREV points above the toolbar. Raise it if the mirror is covering it.
            u.SetWindowPos(mine, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)

    def _physical_size(self) -> QSize:
        ratio = self.devicePixelRatioF() or 1.0
        return QSize(int(self.width() * ratio), int(self.height() * ratio))

    def _move_physical(self, pos: QPoint) -> None:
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
        hidden = [b for b in self.buttons.values() if b.isHidden()]
        for b in hidden:
            m.addAction(b.icon(), b.toolTip(), b.click)
        if hidden:
            m.addSeparator()
        top = m.addAction(icons.icon("pin", muted, 16), "Keep the screen window on top")
        top.setCheckable(True)
        top.setChecked(bool(IS_WINDOWS and self.hwnd and is_pinned(self.hwnd)))
        top.toggled.connect(self._set_on_top)
        m.addAction(icons.icon("smartphone", muted, 16), "Open the device in Termora",
                    lambda: (self.page.shell.bring_to_front(), self.page.shell.navigate("devices"),
                             self.page.open_device(self.serial, "screen")))
        m.addSeparator()
        m.addAction(icons.icon("x", theme.current().danger, 16), "Close the screen",
                    lambda: self.page.scrcpy.stop(self.serial))
        m.exec(self.buttons["menu"].mapToGlobal(QPoint(-m.sizeHint().width() - 4, 0)))

    def _set_on_top(self, on: bool) -> None:
        if IS_WINDOWS and self.hwnd:
            set_pinned(self.hwnd, on)
            self._keep_above()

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
