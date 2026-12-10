"""Screen mirroring and control through scrcpy (https://github.com/Genymobile/scrcpy).

scrcpy opens its own window (SDL) with mouse, keyboard, clipboard sync and — on Android 11+ with
scrcpy 2.0+ — audio forwarding. Termora runs one scrcpy process per device and:

* passes its own adb (``ADB`` variable) so a single ADB server is used;
* builds options for the installed scrcpy version (1.x / 2.x / 3.x flags differ);
* places several windows side by side instead of on top of each other;
* closes a session *gracefully* (WM_CLOSE to its window, so scrcpy restores the phone's screen and
  stops its server on the device) and only kills it if it does not exit within 3 s;
* watches each process; if a device drops off while mirroring and comes back within
  ``RECOVERY_WINDOW`` seconds, the session is restarted automatically;
* puts every process in Termora's Job Object, so none can outlive Termora.

Embedding scrcpy's window inside a Qt widget is deliberately not done: re-parenting a foreign
SDL window is unreliable on Windows (input focus, DPI scaling and fullscreen break).
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QObject, Signal

from app.android.adb import AdbError, validate_serial
from app.core import process

log = logging.getLogger(__name__)

RECOVERY_WINDOW = 120.0
GRACEFUL_TIMEOUT = 3.0
MIN_VERSION = (2, 0)          # older versions work with reduced options (no audio, different flags)


@dataclass
class ScrcpyOptions:
    fullscreen: bool = False
    audio: bool = True
    stay_awake: bool = True
    turn_screen_off: bool = False
    show_touches: bool = False
    always_on_top: bool = False
    read_only: bool = False          # --no-control: view only
    max_size: int = 0                # 0 = native resolution
    bitrate_mbps: int = 8
    max_fps: int = 0
    orientation: str = ""            # "", "0", "90", "180", "270" (scrcpy 3.0+)
    screen_off_timeout: int = 0      # seconds; keeps the phone from sleeping (also over Wi-Fi), restored on exit
    window: tuple[int, int, int] | None = None   # x, y, height (scrcpy keeps the aspect ratio)


def parse_version(text: str) -> tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(g) for g in m.groups() if g is not None) if m else ()


def build_args(scrcpy: list[str], serial: str, title: str, o: ScrcpyOptions,
               version: tuple[int, ...] = ()) -> list[str]:
    """scrcpy command line. ``version`` () = unknown → assume a current (3.x) scrcpy."""
    serial = validate_serial(serial)
    v = version or (3, 0)
    args = [*scrcpy, "--serial", serial, "--window-title", (title or serial)[:120]]
    if o.fullscreen:
        args.append("--fullscreen")
    if v >= (2, 0) and not o.audio:
        args.append("--no-audio")
    if o.stay_awake and not o.read_only:
        args.append("--stay-awake")
    if o.turn_screen_off and not o.read_only:
        args.append("--turn-screen-off")     # phone display off, mirroring continues (restored on close)
    if o.screen_off_timeout and v >= (3, 0):
        args.append(f"--screen-off-timeout={int(o.screen_off_timeout)}")
    if o.show_touches:
        args.append("--show-touches")
    if o.always_on_top:
        args.append("--always-on-top")
    if o.read_only:
        args.append("--no-control")
    if o.max_size:
        args += ["--max-size", str(int(o.max_size))]
    if o.bitrate_mbps:
        args += ["--video-bit-rate" if v >= (2, 0) else "--bit-rate", f"{int(o.bitrate_mbps)}M"]
    if o.max_fps:
        args += ["--max-fps", str(int(o.max_fps))]
    if o.orientation in ("0", "90", "180", "270") and v >= (3, 0):
        args.append(f"--capture-orientation={o.orientation}")
    if o.window and not o.fullscreen:
        x, y, h = (int(n) for n in o.window)
        args += ["--window-x", str(x), "--window-y", str(y), "--window-height", str(max(200, h))]
    return args


def explain(stderr: str) -> str:
    low = stderr.lower()
    if "could not find any adb device" in low or "device not found" in low or "not found" in low and "device" in low:
        return "scrcpy could not find the device. Make sure it is connected and authorized."
    if "unauthorized" in low:
        return "The device is not authorized. Accept the USB debugging prompt on the phone."
    if "audio" in low and ("not supported" in low or "android 11" in low or "disable" in low):
        return "Audio forwarding needs Android 11 or newer. Turn off audio in Settings → Remote Devices."
    if "device disconnected" in low or "connection reset" in low or "broken pipe" in low:
        return "The device was disconnected."
    if input_blocked(stderr):
        return ("The phone blocks clicks and key presses from the PC. On Xiaomi / Redmi / POCO turn on "
                "Developer options → “USB debugging (Security settings)”, then reopen the screen.")
    if "unrecognized option" in low or "unknown option" in low:
        return "This scrcpy version does not support an option Termora used. Update scrcpy (2.0 or newer)."
    lines = [ln for ln in stderr.strip().splitlines() if ln.startswith(("ERROR", "error"))]
    return (lines[-1] if lines else (stderr.strip().splitlines() or ["scrcpy stopped"])[-1]).removeprefix("ERROR: ")


INPUT_BLOCKED_MARKERS = ("inject_events", "injecting input events", "injectinputevent", "inject input")


def input_blocked(line: str) -> bool:
    """scrcpy reports that the device refuses injected touches/keys (Xiaomi "Security settings" off)."""
    low = line.lower()
    return any(m in low for m in INPUT_BLOCKED_MARKERS) or ("permission" in low and "inject" in low)


def _is_disconnect(msg: str) -> bool:
    return "disconnected" in msg.lower()


@dataclass
class Session:
    serial: str
    title: str
    proc: subprocess.Popen
    argv_base: list[str]
    adb_path: str
    options: ScrcpyOptions
    version: tuple[int, ...]
    started: float = field(default_factory=time.monotonic)
    stopping: bool = False
    restarts: int = 0

    @property
    def uptime(self) -> float:
        return time.monotonic() - self.started


# ------------------------------------------------------------------------------------------ windows helpers
def close_windows_of(pid: int) -> int:
    """Post WM_CLOSE to every visible top-level window of ``pid`` (Windows). Returns how many."""
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found: list[int] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    user32.EnumWindows(proc_type(cb), 0)
    for hwnd in found:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)    # WM_CLOSE
    return len(found)


def graceful_stop(proc: subprocess.Popen, timeout: float = GRACEFUL_TIMEOUT) -> None:
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            if close_windows_of(proc.pid):
                proc.wait(timeout)
                return
        else:
            proc.terminate()                         # SIGTERM: scrcpy cleans up
            proc.wait(timeout)
            return
    except subprocess.TimeoutExpired:
        pass
    except Exception as e:  # noqa: BLE001 - fall through to a hard stop
        log.debug("Graceful scrcpy stop failed: %s", e)
    process.terminate(proc)


class ScrcpyManager(QObject):
    started = Signal(str)              # serial
    finished = Signal(str, int, str)   # serial, exit code, message ("" = closed normally)
    recovering = Signal(str)           # serial: waiting for the device to come back
    control_blocked = Signal(str)      # serial: mirroring works but the device refuses input

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._sessions: dict[str, Session] = {}
        self._pending: dict[str, tuple[float, Session]] = {}   # serial -> (lost at, session) for recovery
        self._lock = threading.Lock()
        self._versions: dict[str, tuple[int, ...]] = {}
        self.recovery_enabled = True

    # -- queries ---------------------------------------------------------------------------------------------
    def is_running(self, serial: str) -> bool:
        s = self._sessions.get(serial)
        return s is not None and s.proc.poll() is None

    def running_serials(self) -> list[str]:
        return [s for s in list(self._sessions) if self.is_running(s)]

    def pid_of(self, serial: str) -> int:
        s = self._sessions.get(serial)
        return s.proc.pid if s is not None and s.proc.poll() is None else 0

    def sessions(self) -> list[Session]:
        return [s for s in list(self._sessions.values()) if s.proc.poll() is None]

    def waiting(self) -> list[str]:
        now = time.monotonic()
        return [s for s, (t, _) in list(self._pending.items()) if now - t < RECOVERY_WINDOW]

    def version_of(self, scrcpy: list[str]) -> tuple[int, ...]:
        """Installed scrcpy version (cached per executable; runs ``scrcpy --version`` once)."""
        key = " ".join(scrcpy)
        if key not in self._versions:
            try:
                r = process.run([*scrcpy, "--version"], timeout=15)
                self._versions[key] = parse_version(r.stdout + r.stderr)
            except OSError:
                self._versions[key] = ()
        return self._versions[key]

    # -- launch / stop ---------------------------------------------------------------------------------------
    def launch(self, scrcpy: list[str], adb_path: str, serial: str, title: str, options: ScrcpyOptions,
               version: tuple[int, ...] | None = None) -> None:
        if not scrcpy:
            raise AdbError("scrcpy was not found. Install it from Settings → Remote Devices, or choose scrcpy.exe.",
                           AdbError.NOT_FOUND)
        if self.is_running(serial):
            return
        self._pending.pop(serial, None)
        ver = self.version_of(scrcpy) if version is None else version
        self._start(Session(serial, title, None, list(scrcpy), adb_path, options, ver))  # type: ignore[arg-type]

    def _start(self, sess: Session) -> None:
        argv = build_args(sess.argv_base, sess.serial, sess.title, sess.options, sess.version)
        env = process.build_env({"ADB": sess.adb_path} if sess.adb_path else None)
        log.info("Starting scrcpy for %s (version %s)", sess.serial, ".".join(map(str, sess.version)) or "?")
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                    env=env, text=True, encoding="utf-8", errors="replace",
                                    creationflags=process.CREATE_NO_WINDOW)
        except OSError as e:
            raise AdbError(f"scrcpy could not be started: {e}", AdbError.NOT_FOUND) from e
        try:
            from app.terminal.jobs import session_job
            session_job().assign(proc.pid)
        except Exception:  # noqa: BLE001
            pass
        sess.proc = proc
        sess.started = time.monotonic()
        sess.stopping = False
        with self._lock:
            self._sessions[sess.serial] = sess
        self.started.emit(sess.serial)
        threading.Thread(target=self._watch, args=(sess,), daemon=True, name="scrcpy-watch").start()

    def _watch(self, sess: Session) -> None:
        lines: list[str] = []
        warned = False
        try:
            # read line by line so problems are reported while the window is still open
            for line in (sess.proc.stderr or []):
                lines.append(line)
                if len(lines) > 400:
                    del lines[:200]
                if not warned and input_blocked(line):
                    warned = True
                    self.control_blocked.emit(sess.serial)
        except (OSError, ValueError):
            pass
        err = "".join(lines)
        code = sess.proc.wait()
        with self._lock:
            if self._sessions.get(sess.serial) is sess:
                del self._sessions[sess.serial]
        msg = "" if code == 0 or sess.stopping else explain(err)
        if msg and _is_disconnect(msg) and self.recovery_enabled and sess.uptime > 3:
            self._pending[sess.serial] = (time.monotonic(), sess)
            self.recovering.emit(sess.serial)
            msg = "The device was disconnected. The screen reopens automatically when it is back."
        self.finished.emit(sess.serial, code, msg)   # queued to the GUI thread

    def device_back(self, serial: str) -> bool:
        """Called when ``serial`` is ready again: restart a session lost to a disconnect."""
        item = self._pending.pop(serial, None)
        if not item or time.monotonic() - item[0] > RECOVERY_WINDOW or self.is_running(serial):
            return False
        sess = item[1]
        sess.restarts += 1
        try:
            self._start(replace(sess, proc=None, restarts=sess.restarts))  # type: ignore[arg-type]
        except AdbError as e:
            log.warning("scrcpy recovery for %s failed: %s", serial, e)
            return False
        return True

    def stop(self, serial: str, wait: bool = False) -> None:
        """Close a session gracefully (background thread unless ``wait``)."""
        self._pending.pop(serial, None)
        s = self._sessions.get(serial)
        if s is None:
            return
        s.stopping = True
        if wait:
            graceful_stop(s.proc)
        else:
            threading.Thread(target=graceful_stop, args=(s.proc,), daemon=True, name="scrcpy-stop").start()

    def stop_all(self) -> None:
        """Shutdown: close every window in parallel, then make sure all processes are gone."""
        self._pending.clear()
        procs = []
        for s in list(self._sessions.values()):
            s.stopping = True
            procs.append(s.proc)
        threads = [threading.Thread(target=graceful_stop, args=(p,), daemon=True) for p in procs]
        for t in threads:
            t.start()
        for t in threads:
            t.join(GRACEFUL_TIMEOUT + 2)
