"""Embedded live phone screen: click = tap, drag = swipe, hold = long-press, wheel = scroll,
right-click = Back, keyboard = typing. Frames are screenshots (~1–2 fps); the scrcpy HD window is the
smooth view. Capture runs only while the widget is visible; input is sent in order by one worker thread.
"""
from __future__ import annotations

import queue
import threading
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from app.android.control import InputBlocked
from app.ui.themes import theme

KEYMAP = {Qt.Key_Return: "enter", Qt.Key_Enter: "enter", Qt.Key_Backspace: "backspace", Qt.Key_Delete: "delete",
          Qt.Key_Tab: "tab", Qt.Key_Escape: "back", Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left",
          Qt.Key_Right: "right", Qt.Key_PageUp: "page_up", Qt.Key_PageDown: "page_down", Qt.Key_Home: "move_home",
          Qt.Key_End: "move_end"}


class _Bridge(QObject):
    frame = Signal(bytes)
    error = Signal(str)
    blocked = Signal(str)
    asleep = Signal(bool)


class LiveScreen(QWidget):
    fps_changed = Signal(float)
    input_blocked = Signal(str)
    status = Signal(str)
    sleeping_changed = Signal(bool)          # the phone's display went off (locked) / came back

    def __init__(self, control_getter, parent: QWidget | None = None, keep_awake=None):
        super().__init__(parent)
        self._control = control_getter          # callable → PhoneControl (adb path may change)
        self.keep_awake = keep_awake             # KeepAwake (optional): no auto-lock while shown
        self.sleeping = False
        self.serial = ""
        self.image: QImage | None = None
        self.paused = False
        self._bridge = _Bridge()
        self._bridge.frame.connect(self._on_frame)
        self._bridge.error.connect(self._on_error)
        self._bridge.blocked.connect(self.input_blocked)
        self._bridge.asleep.connect(self._on_asleep)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._inputs: queue.Queue = queue.Queue()
        self._input_thread = threading.Thread(target=self._input_loop, daemon=True, name="phone-input")
        self._input_thread.start()
        self._press: tuple[QPointF, float] | None = None
        self._text_buf = ""
        self._text_timer = QTimer(self, singleShot=True, interval=180, timeout=self._flush_text)
        self._message = "Connect a device to see its screen."
        self._frames: list[float] = []
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(False)
        self.setMinimumSize(260, 420)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Click = tap · drag = swipe · hold = long-press · wheel = scroll · right-click = Back · "
                        "type to send text (click here first)")

    # -- lifecycle ------------------------------------------------------------------------------------------
    def set_device(self, serial: str | None) -> None:
        if serial == self.serial:
            return
        self.serial = serial or ""
        self.image = None
        self._message = "Loading the screen…" if self.serial else "Device not connected."
        self.update()
        self._restart()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self._restart()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.stop()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if paused:
            self.stop()
            self._message = "Preview paused."
            self.update()
        else:
            self._restart()

    def _restart(self) -> None:
        self.stop()
        if not self.serial or self.paused or not self.isVisible():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._capture_loop, args=(self.serial, self._stop), daemon=True,
                                        name="live-screen")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def shutdown(self) -> None:
        self.stop()
        self._inputs.put(None)

    def refresh_soon(self) -> None:
        """Grab the next frame right away (after an action)."""
        self._wake.set()

    # -- capture --------------------------------------------------------------------------------------------
    def _capture_loop(self, serial: str, stop: threading.Event) -> None:
        holding = False
        if self.keep_awake is not None:
            self.keep_awake.acquire(serial)
            holding = True
        try:
            self._capture(serial, stop)
        finally:
            if holding:
                self.keep_awake.release(serial)

    def _capture(self, serial: str, stop: threading.Event) -> None:
        failures = 0
        last_check = 0.0
        asleep = False
        while not stop.is_set():
            self._wake.clear()
            now = time.monotonic()
            if now - last_check > (2.0 if asleep else 4.0):
                last_check = now
                try:
                    awake = self._control().is_awake(serial)
                except Exception:  # noqa: BLE001 - frame errors are reported below
                    awake = True
                if (not awake) != asleep:
                    asleep = not awake
                    self._bridge.asleep.emit(asleep)
            if asleep:                  # a display that is off cannot be captured: wait for it to wake
                self._wake.wait(2.0)
                last_check = 0.0 if self._wake.is_set() else last_check
                continue
            try:
                data = self._control().frame(serial)
                failures = 0
                if not stop.is_set():
                    self._bridge.frame.emit(data)
            except Exception as e:  # noqa: BLE001 - shown on the widget, retried with back-off
                failures += 1
                if not stop.is_set():
                    self._bridge.error.emit(getattr(e, "user_message", "") or str(e))
                if stop.wait(min(10.0, 1.5 * failures)):
                    return
                continue
            self._wake.wait(0.05)             # tiny pause; frames are limited by the phone's encoder

    def _on_frame(self, data: bytes) -> None:
        img = QImage.fromData(data, "PNG")
        if img.isNull():
            return
        self.image = img
        self._message = ""
        now = time.monotonic()
        self._frames = [t for t in self._frames if now - t < 5] + [now]
        if len(self._frames) > 1:
            self.fps_changed.emit((len(self._frames) - 1) / (self._frames[-1] - self._frames[0]))
        self.update()

    def _on_asleep(self, asleep: bool) -> None:
        self.sleeping = asleep
        self._message = ("The phone's screen is off (locked). Click here to wake it, then unlock it on this "
                         "screen (type your PIN or swipe).") if asleep else ""
        self.sleeping_changed.emit(asleep)
        self.update()

    def _on_error(self, text: str) -> None:
        self._message = text
        if self.image is None:
            self.update()
        self.status.emit(text)

    # -- geometry -------------------------------------------------------------------------------------------
    def _target(self) -> QRectF:
        if self.image is None:
            return QRectF()
        w, h = self.image.width(), self.image.height()
        avail = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        scale = min(avail.width() / w, avail.height() / h)
        tw, th = w * scale, h * scale
        return QRectF(avail.x() + (avail.width() - tw) / 2, avail.y() + (avail.height() - th) / 2, tw, th)

    def to_device(self, pos: QPointF) -> tuple[int, int] | None:
        r = self._target()
        if r.isEmpty() or not r.contains(pos):
            return None
        x = (pos.x() - r.x()) / r.width() * self.image.width()
        y = (pos.y() - r.y()) / r.height() * self.image.height()
        return int(x), int(y)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        pal = theme.current()
        if self.image is not None:
            r = self._target()
            path = QPainterPath()
            path.addRoundedRect(r, 18, 18)
            p.setClipPath(path)
            p.drawImage(r, self.image)
            p.setClipping(False)
            p.setPen(QPen(QColor(pal.cyan if self.hasFocus() else pal.border_strong), 2))
            p.drawRoundedRect(r, 18, 18)
        if self._message and self.image is not None and self.sleeping:
            p.fillRect(self._target(), QColor(0, 0, 0, 170))
        if self._message:
            p.setPen(QColor(pal.text if self.sleeping else pal.muted))
            f = QFont(self.font())
            f.setPointSizeF(10)
            p.setFont(f)
            p.drawText(self.rect().adjusted(20, 20, -20, -20), Qt.AlignCenter | Qt.TextWordWrap, self._message)
        p.end()

    # -- input ----------------------------------------------------------------------------------------------
    def _send(self, method: str, *args) -> None:
        if self.serial:
            self._inputs.put((self.serial, method, args))

    def _input_loop(self) -> None:
        while True:
            item = self._inputs.get()
            if item is None:
                return
            serial, method, args = item
            try:
                getattr(self._control(), method)(serial, *args)
            except InputBlocked as e:
                self._bridge.blocked.emit(e.user_message)
            except Exception as e:  # noqa: BLE001
                self._bridge.error.emit(getattr(e, "user_message", "") or str(e))
            self._wake.set()

    def mousePressEvent(self, e) -> None:
        self.setFocus()
        if self.sleeping:
            self._send("wake")
            self._press = None
            return
        if e.button() == Qt.RightButton:
            self._send("key", "back")
            return
        if e.button() == Qt.LeftButton:
            self._press = (e.position(), time.monotonic())

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.LeftButton or self._press is None:
            return
        start, t0 = self._press
        self._press = None
        a, b = self.to_device(start), self.to_device(e.position())
        if a is None:
            return
        b = b or a
        held = (time.monotonic() - t0) * 1000
        moved = (e.position() - start).manhattanLength()
        if moved < 6:
            if held > 550:
                self._send("long_press", a[0], a[1], int(held))
            else:
                self._send("tap", a[0], a[1])
        else:
            self._send("swipe", a[0], a[1], b[0], b[1], int(max(80, min(held, 1500))))

    def wheelEvent(self, e) -> None:
        if self.image is None:
            return
        c = self.to_device(e.position()) or (self.image.width() // 2, self.image.height() // 2)
        dist = int(self.image.height() * 0.25) * (1 if e.angleDelta().y() < 0 else -1)
        y2 = max(1, min(self.image.height() - 1, c[1] - dist))
        self._send("swipe", c[0], c[1], c[0], y2, 180)

    def keyPressEvent(self, e) -> None:
        name = KEYMAP.get(e.key())
        if name:
            self._flush_text()
            self._send("key", name)
            return
        text = e.text()
        if text and text.isprintable():
            self._text_buf += text
            self._text_timer.start()           # batch fast typing into one "input text" call
            return
        super().keyPressEvent(e)

    def _flush_text(self) -> None:
        if self._text_buf:
            buf, self._text_buf = self._text_buf, ""
            self._send("text", buf)

    def type_text(self, text: str) -> None:
        self._send("text", text)

    def key(self, name: str) -> None:
        self._send("key", name)

    def call(self, method: str, *args) -> None:
        self._send(method, *args)
