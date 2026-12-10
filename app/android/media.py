"""Screenshots and screen recordings (Screenshot & Recording Studio).

Recording uses Android's own ``screenrecord`` (Android 4.4+; not on Wear OS / some TV builds). It
writes an MP4 on the device; Termora stops it with **SIGINT** (so the MP4 is finalised — killing the
adb client would leave a broken file), pulls it to the PC and deletes the temporary file on the device.
Android limits one recording to 180 s; DRM-protected content records as black, by design.
"""
from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.android.adb import Adb, AdbError, safe_local_name, sh_quote, validate_serial
from app.core import process

log = logging.getLogger(__name__)

MAX_SECONDS = 180
REMOTE_DIR = "/sdcard/Download"


def default_media_dir(settings) -> Path:
    custom = settings.get("adb_media_dir")
    if custom and Path(custom).is_dir():
        return Path(custom)
    d = Path.home() / "Pictures" / "Termora"
    d.mkdir(parents=True, exist_ok=True)
    return d


def media_name(device_name: str, kind: str, ext: str) -> str:
    base = "".join(c if c.isalnum() or c in "-_" else "_" for c in device_name)[:40] or "device"
    return safe_local_name(f"{'Screenshot' if kind == 'screenshot' else 'Recording'}_{base}_"
                           f"{time.strftime('%Y%m%d-%H%M%S')}.{ext}")


@dataclass
class Recording:
    serial: str
    device_name: str
    remote: str
    dest: Path
    proc: subprocess.Popen
    started: float
    stopping: bool = False

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started


class ScreenRecorder(QObject):
    started = Signal(str)                 # serial
    finished = Signal(str, str, str)      # serial, local path ("" on failure), error message

    def __init__(self, adb_getter, parent: QObject | None = None):
        super().__init__(parent)
        self._adb = adb_getter            # callable → Adb (path may change)
        self._active: dict[str, Recording] = {}
        self._lock = threading.Lock()

    def is_recording(self, serial: str) -> bool:
        r = self._active.get(serial)
        return r is not None and r.proc.poll() is None

    def active(self) -> list[Recording]:
        return [r for r in list(self._active.values()) if r.proc.poll() is None]

    def start(self, serial: str, device_name: str, dest_dir: Path, bitrate_mbps: int = 8,
              time_limit: int = MAX_SECONDS) -> Recording:
        serial = validate_serial(serial)
        if self.is_recording(serial):
            raise AdbError("This device is already being recorded.")
        dest_dir = Path(dest_dir).expanduser().resolve()
        if not dest_dir.is_dir():
            raise AdbError(f"{dest_dir} is not a folder.")
        adb: Adb = self._adb()
        remote = f"{REMOTE_DIR}/.termora_rec_{int(time.time() * 1000)}.mp4"
        limit = max(1, min(int(time_limit), MAX_SECONDS))
        rate = max(1, min(int(bitrate_mbps), 40)) * 1_000_000
        proc = adb.popen(["shell", f"screenrecord --bit-rate {rate} --time-limit {limit} {sh_quote(remote)}"], serial)
        try:
            from app.terminal.jobs import session_job
            session_job().assign(proc.pid)
        except Exception:  # noqa: BLE001
            pass
        rec = Recording(serial, device_name, remote, dest_dir / media_name(device_name, "recording", "mp4"), proc,
                        time.monotonic())
        with self._lock:
            self._active[serial] = rec
        self.started.emit(serial)
        threading.Thread(target=self._watch, args=(rec, adb), daemon=True, name="screenrecord").start()
        return rec

    def stop(self, serial: str) -> None:
        """Ask ``screenrecord`` to finish (SIGINT finalises the MP4). Runs in a background thread."""
        rec = self._active.get(serial)
        if rec is None or rec.stopping:
            return
        rec.stopping = True

        def work() -> None:
            adb: Adb = self._adb()
            # SIGINT only *our* screenrecord: match its /proc cmdline against the unique file name. ("pkill -f
            # <path>" also matched the shell running the pkill — it killed itself, sometimes first; found on
            # a real device.)
            token = rec.remote.rsplit("/", 1)[-1]
            script = (f"for p in $(pidof screenrecord); do "
                      f"grep -q {sh_quote(token)} /proc/$p/cmdline 2>/dev/null && kill -INT $p; done; true")
            try:
                adb.run(["shell", script], serial, timeout=15)
            except Exception as e:  # noqa: BLE001 - the watcher reports the final state
                log.info("screenrecord stop request failed: %s", e)
            try:
                rec.proc.wait(8)
                return
            except subprocess.TimeoutExpired:
                pass
            # screenrecord did not react to SIGINT (seen once on a real device; not reproducible):
            # kill it on the device, then end the local adb client, so the watcher always finishes.
            log.warning("screenrecord on %s ignored SIGINT; killing it", serial)
            try:
                adb.run(["shell", script.replace("kill -INT", "kill -9")], serial, timeout=15)
            except Exception:  # noqa: BLE001
                pass
            try:
                rec.proc.wait(3)
            except subprocess.TimeoutExpired:
                process.terminate(rec.proc)

        threading.Thread(target=work, daemon=True, name="screenrecord-stop").start()

    def stop_all(self) -> None:
        for s in list(self._active):
            self.stop(s)
        deadline = time.monotonic() + 12
        for r in list(self._active.values()):
            try:
                r.proc.wait(max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.terminate(r.proc)

    def _watch(self, rec: Recording, adb: Adb) -> None:
        err = ""
        try:
            err = rec.proc.stderr.read() if rec.proc.stderr else ""
            out = rec.proc.stdout.read() if rec.proc.stdout else ""
            err = (err + out).strip()
        except (OSError, ValueError):
            pass
        rec.proc.wait()
        time.sleep(0.5)                    # let the device close the file
        path, message = "", ""
        try:
            r = adb.run(["pull", rec.remote, str(rec.dest)], rec.serial, timeout=120)
            if r.returncode != 0 or not rec.dest.is_file() or rec.dest.stat().st_size == 0:
                message = _explain(err or r.stderr or r.stdout)
                if rec.dest.exists() and rec.dest.stat().st_size == 0:
                    rec.dest.unlink()
            else:
                path = str(rec.dest)
        except Exception as e:  # noqa: BLE001
            message = getattr(e, "user_message", "") or str(e)
        finally:
            try:
                adb.run(["shell", f"rm -f {sh_quote(rec.remote)}"], rec.serial, timeout=20)   # temp file on device
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                if self._active.get(rec.serial) is rec:
                    del self._active[rec.serial]
        self.finished.emit(rec.serial, path, message)


def _explain(text: str) -> str:
    low = (text or "").lower()
    if "not found" in low and "screenrecord" in low:
        return "This device has no screenrecord tool (some TV / Wear OS builds). Use the scrcpy screen instead."
    if "device" in low and ("not found" in low or "offline" in low):
        return "The device disconnected during the recording."
    if "unable to" in low or "error" in low:
        return (text.strip().splitlines() or ["Recording failed"])[-1]
    return "The recording could not be saved (the device may not support screen recording)."


def capture_screenshot(devices_service, serial: str, device_name: str, dest_dir: Path) -> Path:
    """Save a PNG screenshot to ``dest_dir`` (blocking)."""
    dest_dir = Path(dest_dir).expanduser().resolve()
    if not dest_dir.is_dir():
        raise AdbError(f"{dest_dir} is not a folder.")
    return devices_service.screenshot(serial, dest_dir / media_name(device_name, "screenshot", "png"))
