"""The ADB runner: validated arguments, device selection, error classification.

Security rules:
* every ``adb`` call is an argument list (``app.core.process``), never a host shell;
* serials, hosts, ports, package names and remote paths are validated before use;
* text that reaches the *device* shell (``adb shell <cmd>``) only ever contains values passed
  through :func:`sh_quote`, so a file name such as ``a'; rm -rf /sdcard; '`` stays a file name.
"""
from __future__ import annotations

import re
import subprocess
import threading
from typing import Sequence

from app.core import process
from app.core.errors import AppError, ValidationError
from app.security.validation import validate_host

DEFAULT_TIMEOUT = 30.0

_SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-\[\]%@]{0,200}$")
_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+$")
_PAIR_CODE_RE = re.compile(r"^\d{6}$")


class AdbError(AppError):
    """An ADB operation failed. ``kind`` classifies it for the UI."""
    NOT_FOUND = "adb_missing"
    DEVICE_GONE = "device_gone"
    UNAUTHORIZED = "unauthorized"
    OFFLINE = "offline"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    SERVER = "server"
    FAILED = "failed"

    def __init__(self, message: str, kind: str = FAILED, *, detail: str = ""):
        super().__init__(message, detail=detail)
        self.kind = kind


# ------------------------------------------------------------------------------------------ validation
def validate_serial(serial: str) -> str:
    serial = (serial or "").strip()
    if not _SERIAL_RE.match(serial):
        raise ValidationError(f"'{serial}' is not a valid device serial.")
    return serial


def validate_port(port: int | str) -> int:
    try:
        p = int(str(port).strip())
    except ValueError:
        raise ValidationError("Port must be a number.") from None
    if not 1 <= p <= 65535:
        raise ValidationError("Port must be between 1 and 65535.")
    return p


def address(host: str, port: int | str) -> str:
    """Validated ``host:port`` for ``adb pair``/``connect`` (IPv6 hosts are bracketed)."""
    h = validate_host(host)
    p = validate_port(port)
    return f"[{h}]:{p}" if ":" in h else f"{h}:{p}"


def split_address(text: str, default_port: int | None = None) -> tuple[str, int]:
    """``"192.168.1.5:37123"`` → ``("192.168.1.5", 37123)`` (validated)."""
    text = (text or "").strip()
    m = re.match(r"^\[([0-9A-Fa-f:.%a-z]+)\](?::(\d+))?$", text) or re.match(r"^([^:\s]+)(?::(\d+))?$", text)
    if not m:
        raise ValidationError("Enter an address such as 192.168.1.20:37099.")
    host, port = m.group(1), m.group(2)
    if port is None:
        if default_port is None:
            raise ValidationError("Include the port, e.g. 192.168.1.20:37099.")
        port = default_port
    return validate_host(host), validate_port(port)


def is_local_network(host: str) -> bool | None:
    """True for private / link-local / loopback IPs, False for public IPs, None for host names."""
    import ipaddress
    try:
        ip = ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        return None
    return ip.is_private or ip.is_link_local or ip.is_loopback


def validate_pair_code(code: str) -> str:
    code = (code or "").strip().replace(" ", "")
    if not _PAIR_CODE_RE.match(code):
        raise ValidationError("The pairing code is the 6-digit number shown on the phone.")
    return code


def validate_package(name: str) -> str:
    name = (name or "").strip()
    if not _PACKAGE_RE.match(name) or len(name) > 255:
        raise ValidationError(f"'{name}' is not a valid Android package name.")
    return name


def validate_remote_path(path: str) -> str:
    """Absolute, normalised device path (``/sdcard/a/../b`` → ``/sdcard/b``), no NUL/CR/LF.

    Normalising first matters: safety checks such as "never delete /system" must see the real
    target, not ``/sdcard/../system``.
    """
    import posixpath
    path = (path or "").strip()
    if not path.startswith("/"):
        raise ValidationError("Device paths must be absolute (start with /).")
    if any(c in path for c in "\x00\n\r"):
        raise ValidationError("Device path contains invalid characters.")
    if len(path) > 4096:
        raise ValidationError("Device path is too long.")
    norm = posixpath.normpath(path)
    return "/" + norm.lstrip("/") if norm != "/" else "/"


# Android allows almost any byte in a file name; Windows does not. A name such as "..\\..\\x" or
# "a:b" would otherwise make a download land outside the chosen folder or fail strangely.
_WIN_INVALID = set('<>:"/\\|?*') | {chr(c) for c in range(32)}
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_local_name(name: str) -> str:
    """A device file name made safe as a single Windows path component."""
    cleaned = "".join("_" if c in _WIN_INVALID else c for c in name).strip().rstrip(".")
    if cleaned in ("", ".", ".."):
        cleaned = "_"
    if cleaned.split(".")[0].upper() in _WIN_RESERVED:
        cleaned = "_" + cleaned
    return cleaned[:240]


def unsafe_for_windows(name: str) -> bool:
    return safe_local_name(name) != name


def validate_local_path(path: str) -> str:
    """Absolute, existing local path. adb would read a relative path or one starting with ``-``
    differently than intended, so only fully resolved paths are passed to it."""
    from pathlib import Path
    if not path or "\x00" in path:
        raise ValidationError("Invalid local path.")
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise ValidationError(f"{path} does not exist.")
    return str(p)


PROTECTED_REMOTE = {"/", "/sdcard", "/storage", "/storage/emulated", "/storage/emulated/0", "/storage/self",
                    "/storage/self/primary", "/data", "/data/local", "/data/local/tmp", "/system", "/vendor",
                    "/product", "/apex", "/proc", "/sys", "/dev", "/mnt", "/sdcard/Android",
                    "/storage/emulated/0/Android"}


def sh_quote(value: str) -> str:
    """Quote one word for the device's POSIX ``sh`` (single quotes, ``'`` → ``'\\''``)."""
    if any(c in value for c in "\x00\n\r"):
        raise ValidationError("Value contains invalid characters.")
    return "'" + value.replace("'", "'\\''") + "'"


def remote_join(folder: str, name: str) -> str:
    if "/" in name or name in ("", ".", "..") or any(c in name for c in "\x00\n\r"):
        raise ValidationError(f"'{name}' is not a valid file name.")
    return (folder.rstrip("/") or "") + "/" + name


# ------------------------------------------------------------------------------------------ errors
def classify(stderr: str, stdout: str = "") -> AdbError:
    text = (stderr or stdout or "").strip()
    low = text.lower()
    if "unauthorized" in low:
        return AdbError("The device is not authorized. Unlock it and accept the “Allow USB debugging?” prompt.",
                        AdbError.UNAUTHORIZED, detail=text)
    if re.search(r"device '[^']*' not found|no devices/emulators found|device not found|device offline \(transport",
                 low) or "no such device" in low:
        return AdbError("The device is no longer connected.", AdbError.DEVICE_GONE, detail=text)
    if "device offline" in low or low.endswith("offline"):
        return AdbError("The device is offline. Reconnect it.", AdbError.OFFLINE, detail=text)
    if "cannot connect to daemon" in low or "failed to start daemon" in low or "daemon not running" in low and \
            "started successfully" not in low:
        return AdbError("The ADB server could not be started. Another program may be using port 5037, "
                        "or a different ADB version is running.", AdbError.SERVER, detail=text)
    last = text.splitlines()[-1] if text else "ADB command failed"
    return AdbError(last.removeprefix("adb: ").removeprefix("error: "), AdbError.FAILED, detail=text)


# ------------------------------------------------------------------------------------------ runner
class Adb:
    """Runs ``adb``. ``command`` is the executable (a list, so tests can use ``[python, fake_adb.py]``)."""

    def __init__(self, command: Sequence[str] | str | None):
        if isinstance(command, str):
            command = [command]
        self.command: list[str] = list(command or [])

    @property
    def available(self) -> bool:
        return bool(self.command)

    @property
    def path(self) -> str:
        return self.command[-1] if self.command else ""

    def argv(self, args: Sequence[str], serial: str | None = None) -> list[str]:
        if not self.command:
            raise AdbError("ADB (Android Platform Tools) was not found. Open Settings → Remote Devices "
                           "to install it or choose adb.exe.", AdbError.NOT_FOUND)
        prefix = ["-s", validate_serial(serial)] if serial else []
        return [*self.command, *prefix, *[str(a) for a in args]]

    def run(self, args: Sequence[str], serial: str | None = None, *, timeout: float = DEFAULT_TIMEOUT,
            input_text: str | None = None, cancel_event: threading.Event | None = None) -> process.ProcessResult:
        argv = self.argv(args, serial)
        try:
            return process.run(argv, timeout=timeout, input_text=input_text, cancel_event=cancel_event)
        except FileNotFoundError:
            raise AdbError(f"adb could not be started ({self.path}).", AdbError.NOT_FOUND) from None
        except OSError as e:
            raise AdbError(f"adb could not be started: {e}", AdbError.NOT_FOUND) from e

    def check(self, args: Sequence[str], serial: str | None = None, **kw) -> str:
        """Run and return stdout; raise a classified :class:`AdbError` on failure."""
        r = self.run(args, serial, **kw)
        if r.cancelled:
            raise AdbError("Cancelled", AdbError.CANCELLED)
        if r.timed_out:
            raise AdbError("The device did not respond in time.", AdbError.TIMEOUT, detail=r.stderr)
        if r.returncode != 0:
            raise classify(r.stderr, r.stdout)
        return r.stdout

    def shell(self, serial: str, command: str, **kw) -> str:
        """Run one command line in the device shell. Callers build ``command`` with :func:`sh_quote`."""
        return self.check(["shell", command], serial, **kw)

    def popen(self, args: Sequence[str], serial: str | None = None, **kw) -> subprocess.Popen:
        """Start a long-running adb process (logcat, push/pull) with piped text output."""
        argv = self.argv(args, serial)
        try:
            return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    creationflags=process.CREATE_NO_WINDOW, **kw)
        except OSError as e:
            raise AdbError(f"adb could not be started: {e}", AdbError.NOT_FOUND) from e
