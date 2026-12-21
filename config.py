"""Application-wide constants and filesystem locations.

Data directory resolution order:
1. ``OSM_DATA_DIR`` environment variable (used by tests / advanced users)
2. Portable mode: a file named ``portable.flag`` next to the executable
   (or next to ``main.py`` when running from source) -> ``<app>/data``
3. Linux: ``$XDG_DATA_HOME/termora`` (normally ``~/.local/share/termora``)
4. Windows: ``%LOCALAPPDATA%\\Termora`` (data from the former ``%LOCALAPPDATA%\\OpenSSHManager`` folder is
   copied there automatically on first start; the old folder is left untouched as a backup)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "Termora"
APP_FULL_NAME = "Termora SSH Manager"
APP_WINDOW_TITLE = "Termora — Server Management"
APP_TAGLINE = "Your Servers. One Terminal."
APP_ID = "Termora"
IS_WINDOWS = sys.platform == "win32"
APP_EXE = "Termora.exe" if IS_WINDOWS else "Termora"
ASKPASS_EXE = "termora-askpass.exe" if IS_WINDOWS else "termora-askpass"
APP_VERSION = "1.1.4"
APP_ORG = "Termora"
APP_DESCRIPTION = ("Termora SSH Manager — SSH terminals, SFTP, keys, monitoring, local CMD/PowerShell and an AI "
                   "assistant for Windows, built on native OpenSSH.")

# Former product name. Its data folder is migrated on first start (see data_dir()).
LEGACY_APP_ID = "OpenSSHManager"

# Windows Credential Manager service names. These are internal identifiers and deliberately keep
# their original value: renaming them would orphan every saved server password and AI key.
KEYRING_SERVICE = "OpenSSHManager"

IS_FROZEN = bool(getattr(sys, "frozen", False))


def app_base_dir() -> Path:
    """Directory containing the executable (frozen) or the project root (source)."""
    if IS_FROZEN:
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    """Directory holding bundled read-only resources."""
    if IS_FROZEN:
        return Path(getattr(sys, "_MEIPASS", app_base_dir())) / "resources"
    return app_base_dir() / "resources"


def is_portable() -> bool:
    return (app_base_dir() / "portable.flag").exists()


def _private_dir(path: Path) -> Path:
    """Create ``path`` readable only by the current user (0700) on Linux/macOS, and tighten an existing one.
    (On Windows the per-user profile folders already carry user-only ACLs.)"""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not IS_WINDOWS:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def data_dir() -> Path:
    override = os.environ.get("OSM_DATA_DIR")
    if override:
        path = Path(override)
    elif is_portable():
        path = app_base_dir() / "data"
    elif not IS_WINDOWS:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        path = Path(base) / APP_ID.lower()
    else:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = _migrate_legacy_dir(Path(base) / LEGACY_APP_ID, Path(base) / APP_ID)
    return _private_dir(path)


def _migrate_legacy_dir(old: Path, new: Path) -> Path:
    """Copy the pre-rename data folder once and return the folder to use.

    The old folder stays untouched as a backup. If copying fails, the old folder keeps being used,
    so no data can be lost by the rename."""
    if new.exists() or not old.is_dir():
        return new
    import shutil
    try:
        shutil.copytree(old, new, ignore=shutil.ignore_patterns("runtime"))
    except OSError:
        shutil.rmtree(new, ignore_errors=True)
        return old
    try:
        (old / "MOVED_TO_TERMORA.txt").write_text(
            f"Termora now keeps its data in:\n{new}\n\nThis folder is the old copy and can be deleted.\n",
            encoding="utf-8")
    except OSError:
        pass
    return new


DB_NAME = "termora.db"
LEGACY_DB_NAME = "openssh_manager.db"


def database_path() -> Path:
    d = data_dir()
    new, old = d / DB_NAME, d / LEGACY_DB_NAME
    if not new.exists() and old.exists():
        for suffix in ("", "-wal", "-shm"):
            src = d / (LEGACY_DB_NAME + suffix)
            if src.exists():
                src.rename(d / (DB_NAME + suffix))
    return new


def log_dir() -> Path:
    return _private_dir(data_dir() / "logs")


def backup_dir() -> Path:
    return _private_dir(data_dir() / "backups")


def runtime_dir() -> Path:
    """Holds generated helper files (askpass wrapper, temp batch files)."""
    return _private_dir(data_dir() / "runtime")


def default_ssh_dir() -> Path:
    return Path.home() / ".ssh"
