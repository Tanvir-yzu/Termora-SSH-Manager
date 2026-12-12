"""SFTP operations using the native OpenSSH ``sftp.exe`` in batch mode.

Every operation writes a private batch file (created with ``mkstemp`` in the
app runtime directory, removed afterwards) and runs ``sftp -b``. Paths are
quoted with :func:`sftp_quote`, which escapes quotes, backslashes and glob
metacharacters so that untrusted file names can never inject extra sftp
commands or expand to other files.

Transfers run under a ConPTY so sftp's progress meter is available; they can
be cancelled by terminating the process.
"""
from __future__ import annotations

import logging
import os
import posixpath
import re
import stat as stat_mod
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from app.core import process
from app.core.errors import SSHError, ValidationError
from app.models.models import RemoteEntry, Server
from app.services.ssh_command import SSHCommandBuilder
from app.services.ssh_service import classify_error
from app.security.validation import validate_permissions, validate_remote_path
from config import IS_WINDOWS, runtime_dir


def safe_local_name(name: str) -> str:
    """A remote file name made safe for Windows: no path separators or reserved characters."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return cleaned or "file"


def unsafe_local_name(name: str, windows: bool | None = None) -> bool:
    """True when a remote name would not be stored as exactly one plain local file name."""
    if name in ("", ".", "..") or "/" in name or "\x00" in name:
        return True
    windows = IS_WINDOWS if windows is None else windows
    return windows and safe_local_name(name) != name


def download_target(local_dir: str, name: str, path_cls: type = Path):
    """``local_dir / safe_local_name(name)``, or None when the result would leave ``local_dir``."""
    base = path_cls(local_dir)
    if hasattr(base, "resolve"):
        base = base.resolve()
    dest = base / safe_local_name(name)
    return dest if dest.parent == base else None


log = logging.getLogger(__name__)


_MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
_PROGRESS_RE = re.compile(r"(\d{1,3})%")


def sftp_quote(path: str, *, glob_escape: bool = True) -> str:
    """Quote a path for an sftp batch command line.

    sftp's argument parser escapes glob metacharacters that appear *inside
    quotes*, so a quoted path is always matched literally (verified against
    Windows sftp.exe: ``ls "/a*"`` does not glob). Windows sftp.exe rewrites
    backslashes to '/', so backslash escapes cannot be used at all; instead the
    quote style is chosen so the opposite quote character may appear literally.
    ``glob_escape`` is kept for call-site documentation; quoting alone is sufficient.
    """
    validate_remote_path(path)
    if "\\" in path:
        raise ValidationError("Paths containing backslashes cannot be handled by sftp on Windows.")
    quote = '"'
    if '"' in path:
        if "'" in path:
            raise ValidationError("Paths containing both single and double quotes are not supported.")
        quote = "'"
    return quote + path + quote


def local_arg(path: str | Path) -> str:
    """Local Windows paths: forward slashes, quoted; Windows forbids '"' in names."""
    p = str(Path(path).resolve()).replace("\\", "/")
    return sftp_quote(p, glob_escape=True)


def remote_join(directory: str, name: str) -> str:
    return posixpath.join(directory or "/", name)


def _parse_date(month: str, day: str, time_or_year: str, now: datetime | None = None) -> str:
    now = now or datetime.now()
    mon = _MONTHS.get(month[:3].title())
    if not mon:
        return f"{month} {day} {time_or_year}"
    try:
        d = int(day)
        if ":" in time_or_year:
            hh, mm = (int(x) for x in time_or_year.split(":", 1))
            dt = datetime(now.year, mon, d, hh, mm)
            if dt > now.replace(second=59) and (dt - now).days > 1:
                dt = dt.replace(year=now.year - 1)
            return dt.strftime("%Y-%m-%d %H:%M")
        return datetime(int(time_or_year), mon, d).strftime("%Y-%m-%d")
    except ValueError:
        return f"{month} {day} {time_or_year}"


def parse_ls(output: str, directory: str, now: datetime | None = None) -> list[RemoteEntry]:
    """Parse ``ls -la`` output (server longnames, as produced by OpenSSH sftp-server)."""
    entries: list[RemoteEntry] = []
    for line in output.splitlines():
        if not line.strip() or line.startswith("sftp>"):
            continue
        parts = line.split(None, 8)
        if len(parts) < 9 or len(parts[0]) < 10 or parts[0][0] not in "-dlcbps":
            continue
        perms, _nlink, owner, group, size, mon, day, tm, name = parts
        if mon.isdigit() and not day.isdigit():  # "07 Dec" ordering used by some servers
            mon, day = day, mon
        if "/" in name.rstrip("/"):
            name = posixpath.basename(name.rstrip("/"))
        if perms.startswith("l") and " -> " in name:
            name = name.split(" -> ", 1)[0]
        if name in (".", ".."):
            continue
        try:
            size_i = int(size)
        except ValueError:
            size_i = 0
        entries.append(RemoteEntry(
            name=name, path=remote_join(directory, name), is_dir=perms.startswith("d"),
            size=size_i, permissions=perms, modified=_parse_date(mon, day, tm, now),
            owner=owner, group=group, is_link=perms.startswith("l")))
    entries.sort(key=lambda e: (not e.is_dir, e.name.lower()))
    return entries


@dataclass
class TransferJob:
    direction: str  # "upload" | "download"
    local_path: str
    remote_path: str
    is_dir: bool = False
    size: int = 0
    id: int = 0
    server_id: int | None = None
    open_after: bool = False  # download for viewing: open with the default app when done
    edit_sync: bool = False   # upload of a saved, opened remote file (edit and save back)
    status: str = "queued"  # queued, running, done, failed, cancelled
    percent: int = 0
    current_file: str = ""
    message: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event)
    started: float = 0.0

    @property
    def name(self) -> str:
        return Path(self.local_path).name if self.direction == "upload" else posixpath.basename(self.remote_path)


class SFTPService:
    def __init__(self, builder: SSHCommandBuilder):
        self.builder = builder

    # -- batch execution ----------------------------------------------------------
    def _write_batch(self, commands: list[str]) -> str:
        fd, path = tempfile.mkstemp(prefix="sftp_", suffix=".batch", dir=runtime_dir())
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(commands) + "\n")
        return path

    def run_batch(self, server: Server, commands: list[str], timeout: float = 60,
                  cancel_event: threading.Event | None = None) -> process.ProcessResult:
        batch = self._write_batch(commands)
        try:
            inv = self.builder.sftp_batch(server, batch)
            r = process.run(inv.args, timeout=timeout + server.connect_timeout,
                            env=process.build_env(inv.env), cancel_event=cancel_event)
        finally:
            try:
                os.remove(batch)
            except OSError:
                pass
        if r.cancelled:
            raise SSHError("Operation cancelled.", SSHError.CANCELLED)
        if not r.ok:
            raise _sftp_error(r)
        return r

    # -- browsing -------------------------------------------------------------------
    def home(self, server: Server) -> str:
        r = self.run_batch(server, ["pwd"])
        m = re.search(r"Remote working directory:\s*(.+)", r.stdout)
        return m.group(1).strip() if m else "/"

    def list_dir(self, server: Server, path: str) -> list[RemoteEntry]:
        # Server-supplied longnames: Windows sftp.exe masks permission bits in "ls -n" mode.
        r = self.run_batch(server, [f"ls -la {sftp_quote(path)}"])
        return parse_ls(r.stdout, path)

    def remote_stamp(self, server: Server, path: str) -> tuple[int, str] | None:
        """(size, modified) of a remote file from a listing of its folder, or None if it is missing.

        Used to notice that a file opened for editing was changed on the server meanwhile."""
        parent = posixpath.dirname(path.rstrip("/")) or "/"
        name = posixpath.basename(path.rstrip("/"))
        for e in self.list_dir(server, parent):
            if e.name == name and not e.is_dir:
                return e.size, e.modified
        return None

    def mkdir(self, server: Server, path: str) -> None:
        self.run_batch(server, [f"mkdir {sftp_quote(path, glob_escape=False)}"])

    def rename(self, server: Server, old: str, new: str) -> None:
        self.run_batch(server, [f"rename {sftp_quote(old, glob_escape=False)} {sftp_quote(new, glob_escape=False)}"])

    def chmod(self, server: Server, path: str, mode: str) -> None:
        mode = validate_permissions(mode)
        self.run_batch(server, [f"chmod {mode} {sftp_quote(path)}"])

    # Constant command; the path arrives on stdin, so file names can never be interpreted by a shell.
    # tr strips the CR that Windows text-mode pipes add; $(...) strips the trailing newline.
    STAT_MODE_COMMAND = r"""sh -c 'p=$(tr -d "\r"); stat -c %a -- "$p"'"""

    def exact_mode(self, ssh, server: Server, path: str) -> int:
        """Exact permission bits via ``stat`` (Windows sftp.exe masks group/other bits in listings)."""
        validate_remote_path(path)
        r = ssh.run(server, self.STAT_MODE_COMMAND, timeout=server.connect_timeout + 20, input_text=path + "\n")
        value = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        if not re.fullmatch(r"[0-7]{3,4}", value):
            raise SSHError("Could not read the current permissions (stat unavailable).", SSHError.REMOTE)
        return int(value, 8) & 0o7777

    def remove(self, server: Server, entry: RemoteEntry, cancel_event: threading.Event | None = None) -> None:
        if entry.path.rstrip("/") in ("", "/"):
            raise ValidationError("Refusing to delete the root directory.")
        if not entry.is_dir:
            self.run_batch(server, [f"rm {sftp_quote(entry.path)}"])
            return
        commands: list[str] = []
        self._collect_delete(server, entry.path, commands, cancel_event, depth=0)
        self.run_batch(server, commands, timeout=300, cancel_event=cancel_event)

    def _collect_delete(self, server: Server, path: str, commands: list[str],
                        cancel_event: threading.Event | None, depth: int) -> None:
        if depth > 32:
            raise ValidationError("Directory tree is too deep to delete safely.")
        if cancel_event is not None and cancel_event.is_set():
            raise SSHError("Operation cancelled.", SSHError.CANCELLED)
        for child in self.list_dir(server, path):
            if child.is_dir and not child.is_link:
                self._collect_delete(server, child.path, commands, cancel_event, depth + 1)
            else:
                commands.append(f"rm {sftp_quote(child.path)}")
        commands.append(f"rmdir {sftp_quote(path, glob_escape=False)}")

    def unsafe_descendant(self, server: Server, folder: str, cancel_event: threading.Event | None = None,
                          depth: int = 0) -> str:
        """First name below ``folder`` that would not stay a plain file name locally ("" if none)."""
        if depth > 32:
            return "(folder tree too deep)"
        if cancel_event is not None and cancel_event.is_set():
            raise SSHError("Operation cancelled.", SSHError.CANCELLED)
        for child in self.list_dir(server, folder):
            if unsafe_local_name(child.name):
                return child.name
            if child.is_dir and not child.is_link:
                bad = self.unsafe_descendant(server, child.path, cancel_event, depth + 1)
                if bad:
                    return bad
        return ""

    # -- transfers --------------------------------------------------------------------
    def transfer_commands(self, job: TransferJob) -> list[str]:
        """Build the batch for a transfer.

        Directory transfers target the *parent* directory: when the destination
        is an existing directory, ``put -r``/``get -r`` copy the source into it,
        so the result is always ``<parent>/<source name>``.
        """
        if job.direction == "upload":
            src = Path(job.local_path)
            if not src.exists():
                raise ValidationError(f"Local file not found: {src}")
            if src.is_dir():
                if posixpath.basename(job.remote_path.rstrip("/")) != src.name:
                    raise ValidationError("Directory uploads must keep the folder name.")
                parent = posixpath.dirname(job.remote_path.rstrip("/")) or "/"
                return ["progress", f"put -r {local_arg(src)} {sftp_quote(parent)}"]
            return ["progress", f"put {local_arg(src)} {sftp_quote(job.remote_path)}"]
        dst = Path(job.local_path)
        if job.is_dir:
            if dst.name != posixpath.basename(job.remote_path.rstrip("/")):
                raise ValidationError("Directory downloads must keep the folder name.")
            dst.parent.mkdir(parents=True, exist_ok=True)
            return ["progress", f"get -r {sftp_quote(job.remote_path)} {local_arg(dst.parent)}"]
        return ["progress", f"get {sftp_quote(job.remote_path)} {local_arg(dst)}"]

    def run_transfer(self, server: Server, job: TransferJob,
                     on_progress: Callable[[TransferJob], None] | None = None) -> None:
        """Execute a transfer under a ConPTY to obtain progress. Blocks until done."""
        from app.terminal.ptyproc import PtyProcess  # imported lazily

        if job.direction == "download" and job.is_dir:
            # get -r writes every remote name below the folder as a local path: "C:evil.dll" or "a:b"
            # would escape the folder or create an NTFS alternate data stream on Windows.
            try:
                bad = self.unsafe_descendant(server, job.remote_path, job.cancel_event)
            except Exception as e:  # noqa: BLE001 - can't verify the names -> don't download
                job.status, job.message = "failed", getattr(e, "user_message", str(e))
                return
            if bad:
                job.status = "failed"
                job.message = (f"The folder contains a name this PC cannot store safely ({bad[:80]}). "
                               "Download the files individually.")
                return
        batch = self._write_batch(self.transfer_commands(job))
        job.status, job.started = "running", time.monotonic()
        proc = None
        output = ""
        try:
            inv = self.builder.sftp_batch(server, batch)
            proc = PtyProcess.spawn(inv.args, dimensions=(24, 250), env=process.build_env(inv.env))
            reader_done = threading.Event()
            chunks: list[str] = []

            def reader() -> None:
                while True:
                    try:
                        data = proc.read(4096)
                    except EOFError:
                        break
                    except Exception:
                        break
                    if data:
                        chunks.append(data)
                reader_done.set()

            threading.Thread(target=reader, daemon=True, name="sftp-transfer-reader").start()
            last_emit = 0.0
            while not reader_done.wait(0.15):
                if job.cancel_event.is_set():
                    proc.terminate(force=True)
                    break
                if chunks:
                    output += "".join(chunks)
                    chunks.clear()
                    self._update_progress(job, output)
                    if on_progress and time.monotonic() - last_emit > 0.2:
                        last_emit = time.monotonic()
                        on_progress(job)
            reader_done.wait(5)
            output += "".join(chunks)
            if job.cancel_event.is_set():
                job.status, job.message = "cancelled", "Cancelled by user"
                self._cleanup_partial(job)
                return
            deadline = time.monotonic() + 5
            while proc.isalive() and time.monotonic() < deadline:
                time.sleep(0.05)
            code = proc.exitstatus
            if code == 0:
                job.status, job.percent, job.message = "done", 100, "Completed"
            else:
                err = classify_error(_strip_ansi(output), code if code is not None else 1)
                job.status, job.message = "failed", _first_error_line(output) or err.user_message
        except Exception as e:  # noqa: BLE001 - reported to the user via job.message
            job.status, job.message = "failed", getattr(e, "user_message", str(e))
        finally:
            if proc is not None and proc.isalive():
                try:
                    proc.terminate(force=True)
                except Exception:
                    pass
            try:
                os.remove(batch)
            except OSError:
                pass
            if on_progress:
                on_progress(job)

    @staticmethod
    def _update_progress(job: TransferJob, output: str) -> None:
        tail = _strip_ansi(output[-2000:])
        segs = [s for s in re.split(r"[\r\n]+", tail) if _PROGRESS_RE.search(s)]
        if segs:
            last = segs[-1]
            m = _PROGRESS_RE.findall(last)
            if m:
                job.percent = min(100, int(m[-1]))
            job.current_file = last.split()[0] if last.split() else ""

    @staticmethod
    def _cleanup_partial(job: TransferJob) -> None:
        if job.direction == "download" and not job.is_dir:
            try:
                p = Path(job.local_path)
                if p.is_file():
                    p.unlink()
            except OSError:
                pass


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[=>]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _first_error_line(output: str) -> str:
    for line in _strip_ansi(output).splitlines():
        s = line.strip()
        if not s or s.startswith("sftp>") or _PROGRESS_RE.search(s):
            continue
        if any(w in s.lower() for w in ("error", "denied", "no such", "couldn't", "failed", "not found", "cannot")):
            return s
    return ""


def _sftp_error(r: process.ProcessResult) -> SSHError:
    text = r.stderr.strip()
    base = classify_error(text, r.returncode, r.timed_out)
    if base.kind in (SSHError.REMOTE, SSHError.UNKNOWN):
        line = _first_error_line(text) or (text.splitlines()[-1] if text else "")
        if line:
            return SSHError(line, SSHError.REMOTE, detail=text)
    return base


def is_dir_mode(mode: int) -> bool:
    return stat_mod.S_ISDIR(mode)
