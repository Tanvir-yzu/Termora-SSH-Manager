"""Phone control over ADB: live screen frames and input (tap, swipe, keys, text, navigation).

Used by the Screen Control tab (embedded preview + control panel). Frames are PNG screenshots
(``screencap -p``, ~1–2 per second on a modern phone — Android has to encode each frame); the scrcpy
window is the smooth 60 fps view. Every command goes over the ADB server socket when available (no
``adb.exe`` launch per tap) and falls back to ``adb.exe``.

Input uses Android's own ``input`` tool, so the same rules apply as for scrcpy: Xiaomi / Redmi / POCO need
Developer options → "USB debugging (Security settings)". Text: ``input text`` supports ASCII only.
"""
from __future__ import annotations

import re

from app.android.adb import Adb, AdbError, sh_quote

# Android key codes (android.view.KeyEvent)
KEY = {
    "media_previous": 88, "media_play_pause": 85, "media_next": 87,
    "home": 3, "back": 4, "recent": 187, "power": 26, "volume_up": 24, "volume_down": 25, "menu": 82,
    "enter": 66, "backspace": 67, "delete": 112, "tab": 61, "escape": 111, "space": 62,
    "up": 19, "down": 20, "left": 21, "right": 22, "page_up": 92, "page_down": 93, "move_home": 122,
    "move_end": 123, "wakeup": 224, "sleep": 223,
}
_BLOCKED = re.compile(r"INJECT_EVENTS|SecurityException|not allowed to inject", re.I)
_TEXT_OK = re.compile(r"^[\x20-\x7e]+$")


class InputBlocked(AdbError):
    """The phone refused injected input (Xiaomi "USB debugging (Security settings)" off)."""


class PhoneControl:
    def __init__(self, adb: Adb, server=None):
        self.adb = adb
        self.server = server

    # -- transport ------------------------------------------------------------------------------------------
    def _shell(self, serial: str, command: str, timeout: float = 10.0) -> str:
        if self.server is not None:
            try:
                return self.server.shell(serial, command, timeout=timeout)
            except ConnectionError:
                pass
        return self.adb.shell(serial, command, timeout=timeout)

    def _input(self, serial: str, command: str) -> None:
        out = self._shell(serial, f"input {command}")
        if _BLOCKED.search(out or ""):
            raise InputBlocked("The phone blocks taps and keys from the PC. On Xiaomi / Redmi / POCO turn on "
                               "Developer options → “USB debugging (Security settings)”.")

    # -- screen ---------------------------------------------------------------------------------------------
    def frame(self, serial: str) -> bytes:
        """One PNG screenshot of the current screen."""
        data = b""
        if self.server is not None:
            try:
                data = self.server.exec_bytes(serial, "screencap -p", timeout=15)
            except ConnectionError:
                data = b""
        if not data:
            import subprocess

            from app.core import process
            r = subprocess.run(self.adb.argv(["exec-out", "screencap", "-p"], serial), capture_output=True,
                               timeout=20, creationflags=process.CREATE_NO_WINDOW)
            data = r.stdout
        if not data.startswith(b"\x89PNG"):
            from app.android.adb import classify
            raise classify(data[:300].decode("utf-8", "replace") or "No screen image")
        return data

    # -- input ----------------------------------------------------------------------------------------------
    def tap(self, serial: str, x: int, y: int) -> None:
        self._input(serial, f"tap {int(x)} {int(y)}")

    def swipe(self, serial: str, x1: int, y1: int, x2: int, y2: int, ms: int = 250) -> None:
        ms = max(40, min(int(ms), 5000))
        self._input(serial, f"swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {ms}")

    def long_press(self, serial: str, x: int, y: int, ms: int = 700) -> None:
        self.swipe(serial, x, y, x, y, ms)

    def key(self, serial: str, name_or_code) -> None:
        code = KEY.get(name_or_code, name_or_code) if isinstance(name_or_code, str) else name_or_code
        if not isinstance(code, int) or not 0 <= code <= 400:
            raise ValueError(f"Unknown key {name_or_code!r}")
        self._input(serial, f"keyevent {code}")

    def text(self, serial: str, text: str) -> None:
        """Type ASCII text into the focused field (``input text``; spaces are sent as %s)."""
        if not text:
            return
        if not _TEXT_OK.match(text):
            raise AdbError("Only plain ASCII text can be typed through ADB. Use the HD window for other "
                           "characters.")
        self._input(serial, "text " + sh_quote(text.replace("%", "\\%").replace(" ", "%s")))

    # -- awake / lock --------------------------------------------------------------------------------------
    def is_awake(self, serial: str) -> bool:
        """False when the display is off (sleeping / locked by the power button or the timeout)."""
        out = self._shell(serial, "dumpsys power | grep -m1 mWakefulness=", timeout=10)
        return "Awake" in out or "mWakefulness" not in out

    def wake(self, serial: str) -> None:
        """Turn the display on (KEYCODE_WAKEUP) and dismiss a swipe-only lock screen (KEYCODE_MENU).
        A PIN / pattern / fingerprint lock stays: the user unlocks it (e.g. types the PIN in the mirror)."""
        self._input(serial, "keyevent 224")
        self._input(serial, "keyevent 82")

    def screen_timeout(self, serial: str) -> int | None:
        out = self._shell(serial, "settings get system screen_off_timeout", timeout=10).strip()
        return int(out) if out.isdigit() else None

    def set_screen_timeout(self, serial: str, ms: int) -> None:
        ms = max(10_000, min(int(ms), 24 * 3600 * 1000))
        self._shell(serial, f"settings put system screen_off_timeout {ms}", timeout=10)

    def notifications(self, serial: str) -> None:
        self._shell(serial, "cmd statusbar expand-notifications")

    def quick_settings(self, serial: str) -> None:
        self._shell(serial, "cmd statusbar expand-settings")
