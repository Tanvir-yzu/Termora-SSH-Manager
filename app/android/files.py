"""Device file operations over ADB: list, push / pull with progress and cancel, mkdir, delete.

Android limits what ADB's ``shell`` user may read: shared storage (``/sdcard``) is accessible,
app-private folders (``/data/data/...``) are not on non-rooted phones. Errors from the device are
reported as they are (e.g. "Permission denied"); nothing tries to work around them.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

from app.android import parsers
from app.android.adb import (PROTECTED_REMOTE, Adb, AdbError, classify, remote_join, safe_local_name, sh_quote,
                             unsafe_for_windows, validate_local_path, validate_remote_path)
from app.android.models import RemoteEntry
from app.core import process

log = logging.getLogger(__name__)

HOME = "/sdcard"
PROGRESS_INTERVAL = 0.5

Progress = Callable[[dict], None]


class DeviceFileService:
    def __init__(self, adb: Adb):
        self.adb = adb

    # -- browsing -------------------------------------------------------------------------------------------
    def list(self, serial: str, folder: str) -> list[RemoteEntry]:
        folder = validate_remote_path(folder)
        # Trailing slash: list the *contents* of a symlinked folder such as /sdcard.
        target = folder if folder.endswith("/") else folder + "/"
        r = self.adb.run(["shell", f"ls -la {sh_quote(target)}"], serial, timeout=30)
        if r.timed_out:
            raise AdbError("The device did not respond in time.", AdbError.TIMEOUT)
        out = r.stdout
        if r.returncode != 0 and not out.strip():
            text = (r.stderr or r.stdout).strip()
            if "Permission denied" in text:
                raise AdbError(f"Android does not allow access to {folder}.", AdbError.FAILED, detail=text)
            if "No such file" in text:
                raise AdbError(f"{folder} does not exist on the device.", AdbError.FAILED, detail=text)
            raise classify(r.stderr, r.stdout)
        return parsers.parse_ls(out, folder.rstrip("/") or "/")

    def size(self, serial: str, path: str) -> int | None:
        """Bytes used by a file or folder (``du -sk`` for folders), or None."""
        path = validate_remote_path(path)
        r = self.adb.run(["shell", f"if [ -d {sh_quote(path)} ]; then du -sk {sh_quote(path)}; "
                                   f"else stat -c %s {sh_quote(path)}; fi"], serial, timeout=30)
        first = (r.stdout.strip().split() or [""])[0]
        if not first.isdigit():
            return None
        is_dir_output = "\t" in r.stdout or len(r.stdout.strip().split()) > 1
        return int(first) * 1024 if is_dir_output else int(first)

    def exists(self, serial: str, path: str) -> bool:
        path = validate_remote_path(path)
        r = self.adb.run(["shell", f"[ -e {sh_quote(path)} ] && echo yes || echo no"], serial, timeout=20)
        return r.stdout.strip().endswith("yes")

    def mkdir(self, serial: str, folder: str, name: str) -> str:
        path = remote_join(validate_remote_path(folder), name.strip())
        self.adb.shell(serial, f"mkdir {sh_quote(path)}", timeout=20)
        return path

    def rename(self, serial: str, path: str, new_name: str) -> str:
        path = validate_remote_path(path)
        if path in PROTECTED_REMOTE:
            raise AdbError(f"Refusing to rename {path}.")
        parent = path.rsplit("/", 1)[0] or "/"
        target = remote_join(parent, new_name.strip())
        r = self.adb.run(["shell", f"[ -e {sh_quote(target)} ] && echo __EXISTS__ || "
                                   f"mv {sh_quote(path)} {sh_quote(target)} && echo __OK__"], serial, timeout=30)
        if "__EXISTS__" in r.stdout:
            raise AdbError(f"{new_name} already exists.")
        if "__OK__" not in r.stdout:
            text = (r.stderr or r.stdout).strip()
            raise AdbError(f"Could not rename: {text or 'permission denied'}", detail=text)
        return target

    def delete(self, serial: str, path: str) -> None:
        path = validate_remote_path(path)          # normalised: "/sdcard/../system" → "/system"
        if path in PROTECTED_REMOTE:
            raise AdbError(f"Refusing to delete {path}: it is a top-level system or storage folder.")
        r = self.adb.run(["shell", f"rm -rf {sh_quote(path)} && echo __OK__"], serial, timeout=120)
        if "__OK__" not in r.stdout:
            text = (r.stderr or r.stdout).strip()
            raise AdbError(f"Could not delete {path}: {text or 'permission denied'}", detail=text)

    # -- transfers ------------------------------------------------------------------------------------------
    def unique_remote_name(self, serial: str, folder: str, name: str) -> str:
        """``name (1).ext`` style name that does not exist in ``folder`` on the device."""
        existing = {e.name for e in self.list(serial, folder)}
        return unique_name(name, existing)

    def push(self, serial: str, local: str, remote_folder: str, *, progress: Progress | None = None,
             cancel_event: threading.Event | None = None, remote_name: str | None = None) -> str:
        src = Path(validate_local_path(local))
        remote = remote_join(validate_remote_path(remote_folder), remote_name or src.name)
        total = _local_size(src)
        existed = self.exists(serial, remote)

        def current() -> int | None:
            return self.size(serial, remote)
        self._transfer(["push", str(src), remote], serial, total, current, progress, cancel_event,
                       cleanup=None if existed else (lambda: self._quiet_rm(serial, remote)))
        return remote

    def pull(self, serial: str, remote: str, local_folder: str, *, progress: Progress | None = None,
             cancel_event: threading.Event | None = None, dest_name: str | None = None) -> str:
        remote = validate_remote_path(remote)
        dest_dir = Path(local_folder).expanduser().resolve()
        if not dest_dir.is_dir():
            raise AdbError(f"{local_folder} is not a folder.")
        name = remote.rstrip("/").rsplit("/", 1)[-1]
        # The local name is chosen here, never taken from the device as-is (path traversal on Windows).
        dest = dest_dir / safe_local_name(dest_name or name)
        if dest.parent != dest_dir:
            raise AdbError("Invalid destination name.")
        is_dir = self.is_dir(serial, remote)
        if is_dir:
            bad = self.unsafe_descendant(serial, remote)
            if bad:
                raise AdbError(f"The folder contains a name Windows cannot store safely ({bad}). "
                               "Download the files individually.")
        total = self.size(serial, remote)
        existed = dest.exists()

        def current() -> int | None:
            return _local_size(dest) if dest.exists() else 0
        # Pull to an explicit target path: adb then uses *our* name for the top-level item. Exception:
        # replacing an existing local folder of the same (safe) name — adb would nest it, so merge into
        # the parent instead.
        target = str(dest_dir) if (is_dir and dest.is_dir() and dest.name == name) else str(dest)
        self._transfer(["pull", remote, target], serial, total, current, progress, cancel_event,
                       cleanup=None if existed else (lambda: _remove_local(dest)))
        return str(dest)

    def is_dir(self, serial: str, path: str) -> bool:
        path = validate_remote_path(path)
        r = self.adb.run(["shell", f"[ -d {sh_quote(path)} ] && echo yes || echo no"], serial, timeout=20)
        return r.stdout.strip().endswith("yes")

    def unsafe_descendant(self, serial: str, folder: str) -> str:
        """First name below ``folder`` that is not a valid Windows file name ("" if none)."""
        folder = validate_remote_path(folder)
        r = self.adb.run(["shell", f"find {sh_quote(folder)} -mindepth 1 2>/dev/null"], serial, timeout=60)
        for line in r.stdout.splitlines():
            name = line.rstrip("\r").rsplit("/", 1)[-1]
            if name and unsafe_for_windows(name):
                return name
        return ""

    def _quiet_rm(self, serial: str, remote: str) -> None:
        try:
            self.adb.run(["shell", f"rm -rf {sh_quote(remote)}"], serial, timeout=20)
        except Exception:  # noqa: BLE001 - best effort clean-up of a partial upload
            pass

    def _transfer(self, args: list[str], serial: str, total: int | None, current: Callable[[], int | None],
                  progress: Progress | None, cancel_event: threading.Event | None,
                  cleanup: Callable[[], None] | None) -> None:
        proc = self.adb.popen(args, serial)
        try:
            from app.terminal.jobs import session_job
            session_job().assign(proc.pid)
        except Exception:  # noqa: BLE001 - the job only guards against orphans
            pass
        started = time.monotonic()
        last_report = 0.0
        stderr_chunks: list[str] = []
        reader = threading.Thread(target=lambda: stderr_chunks.append(proc.stderr.read() if proc.stderr else ""),
                                  daemon=True)
        reader.start()
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                process.terminate(proc)
                reader.join(2)
                if cleanup:
                    cleanup()
                raise AdbError("Transfer cancelled", AdbError.CANCELLED)
            time.sleep(0.1)
            now = time.monotonic()
            if progress and now - last_report >= PROGRESS_INTERVAL:
                last_report = now
                try:
                    done = current()
                except Exception:  # noqa: BLE001 - progress is informative only
                    done = None
                progress({"done": done, "total": total, "elapsed": now - started})
        stdout = proc.stdout.read() if proc.stdout else ""
        reader.join(5)
        stderr = "".join(stderr_chunks)
        if proc.returncode != 0:
            if cleanup:
                cleanup()
            text = (stderr + stdout).strip()
            if "Permission denied" in text or "Read-only file system" in text:
                raise AdbError("Android refused the transfer (permission denied or read-only location).",
                               detail=text)
            if "No space left" in text:
                raise AdbError("There is not enough free space.", detail=text)
            raise classify(stderr, stdout)
        if progress:
            progress({"done": total, "total": total, "elapsed": time.monotonic() - started})


def unique_name(name: str, existing: set[str]) -> str:
    """``report.pdf`` → ``report (1).pdf`` … the first name not in ``existing``."""
    if name not in existing:
        return name
    stem, dot, ext = name.rpartition(".") if "." in name.strip(".") else (name, "", "")
    if not stem:
        stem, dot, ext = name, "", ""
    n = 1
    while True:
        cand = f"{stem} ({n}){dot}{ext}"
        if cand not in existing:
            return cand
        n += 1


def unique_local_name(folder: Path, name: str) -> str:
    try:
        existing = {p.name for p in folder.iterdir()}
    except OSError:
        existing = set()
    return unique_name(safe_local_name(name), existing)


def _local_size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    total = 0
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total


def _remove_local(p: Path) -> None:
    import shutil
    try:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink()
    except OSError:
        pass
