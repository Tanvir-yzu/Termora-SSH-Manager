"""Locating ``adb.exe`` (Android SDK Platform Tools) and ``scrcpy.exe``.

Search order: the path chosen in Settings, PATH, then the usual install locations of the Android SDK,
winget, Scoop, Chocolatey and Termora's own tools folder (where ``setup_remote_devices.ps1`` installs).
scrcpy ships its own ``adb.exe`` next to ``scrcpy.exe``, so a scrcpy install also provides ADB.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from app.core import process

IS_WINDOWS = sys.platform == "win32"
_EXE = ".exe" if IS_WINDOWS else ""


def tools_dir() -> Path:
    """Termora's private tools folder (``%LOCALAPPDATA%\\Termora\\tools``)."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "Termora" / "tools"


def _env_path(name: str) -> Path | None:
    v = os.environ.get(name)
    return Path(v) if v else None


def _glob_newest(base: Path, pattern: str) -> list[Path]:
    try:
        return sorted(base.glob(pattern), reverse=True)
    except OSError:
        return []


def adb_candidates() -> list[Path]:
    local = _env_path("LOCALAPPDATA") or Path.home()
    out: list[Path] = []
    for sdk in (_env_path("ANDROID_HOME"), _env_path("ANDROID_SDK_ROOT"), local / "Android" / "Sdk"):
        if sdk:
            out.append(sdk / "platform-tools" / f"adb{_EXE}")
    out += [tools_dir() / "platform-tools" / f"adb{_EXE}",
            local / "Microsoft" / "WinGet" / "Links" / f"adb{_EXE}"]
    winget = local / "Microsoft" / "WinGet" / "Packages"
    out += _glob_newest(winget, f"Google.PlatformTools*/platform-tools/adb{_EXE}")
    out += _glob_newest(winget, f"Genymobile.scrcpy*/*/adb{_EXE}")
    out += [Path.home() / "scoop" / "shims" / f"adb{_EXE}",
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "chocolatey" / "bin" / f"adb{_EXE}",
            Path(r"C:\platform-tools") / f"adb{_EXE}"]
    out += _glob_newest(tools_dir(), f"scrcpy*/adb{_EXE}")
    if not IS_WINDOWS:
        out += [Path("/usr/bin/adb"), Path("/usr/local/bin/adb"), Path.home() / "Android/Sdk/platform-tools/adb"]
    return out


def scrcpy_candidates() -> list[Path]:
    local = _env_path("LOCALAPPDATA") or Path.home()
    out = [local / "Microsoft" / "WinGet" / "Links" / f"scrcpy{_EXE}"]
    out += _glob_newest(local / "Microsoft" / "WinGet" / "Packages", f"Genymobile.scrcpy*/*/scrcpy{_EXE}")
    out += _glob_newest(tools_dir(), f"scrcpy*/scrcpy{_EXE}")
    out += [Path.home() / "scoop" / "shims" / f"scrcpy{_EXE}",
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "chocolatey" / "bin" / f"scrcpy{_EXE}",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "scrcpy" / f"scrcpy{_EXE}"]
    if not IS_WINDOWS:
        out += [Path("/usr/bin/scrcpy"), Path("/usr/local/bin/scrcpy"), Path("/snap/bin/scrcpy")]
    return out


def _first_file(paths: list[Path]) -> str | None:
    for p in paths:
        try:
            if p.is_file():
                return str(p)
        except OSError:
            continue
    return None


def validate_executable(path: str, name: str) -> str:
    """A user-chosen path must be an existing file called ``adb``/``scrcpy`` (``.exe`` on Windows)."""
    from app.core.errors import ValidationError
    p = Path(path.strip().strip('"'))
    if not p.is_file():
        raise ValidationError(f"{p} does not exist.")
    stem = p.stem.lower()
    if stem != name or (IS_WINDOWS and p.suffix.lower() != ".exe"):
        raise ValidationError(f"Choose {name}{_EXE or ''} (got {p.name}).")
    return str(p)


def find_adb(custom: str = "") -> str | None:
    if custom:
        return custom if Path(custom).is_file() else None
    return shutil.which("adb") or _first_file(adb_candidates())


def find_scrcpy(custom: str = "") -> str | None:
    if custom:
        return custom if Path(custom).is_file() else None
    return shutil.which("scrcpy") or _first_file(scrcpy_candidates())


@dataclass
class ToolStatus:
    name: str
    path: str | None
    version: str = ""
    error: str = ""

    @property
    def available(self) -> bool:
        return bool(self.path) and not self.error


def adb_version(path: str) -> str:
    r = process.run([path, "version"], timeout=15)
    m = re.search(r"Version ([\w.\-]+)", r.stdout) or re.search(r"version ([\d.]+)", r.stdout)
    return m.group(1) if m else ""


def scrcpy_version(path: str) -> str:
    r = process.run([path, "--version"], timeout=15)
    m = re.search(r"scrcpy ([\w.\-]+)", r.stdout + r.stderr)
    return m.group(1) if m else ""


def check_tools(adb_custom: str = "", scrcpy_custom: str = "") -> tuple[ToolStatus, ToolStatus]:
    """Detect both tools and read their versions (runs processes: call from a worker thread)."""
    out = []
    for name, finder, ver in (("adb", find_adb, adb_version), ("scrcpy", find_scrcpy, scrcpy_version)):
        custom = adb_custom if name == "adb" else scrcpy_custom
        path = finder(custom)
        st = ToolStatus(name, path)
        if custom and not path:
            st.error = f"The configured path does not exist: {custom}"
        elif path:
            try:
                st.version = ver(path)
            except OSError as e:
                st.error = f"Could not run {path}: {e}"
        out.append(st)
    return out[0], out[1]
