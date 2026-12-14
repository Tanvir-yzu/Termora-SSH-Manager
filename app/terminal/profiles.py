"""Terminal profiles: what a terminal pane runs.

* ``cmd``        – Windows Command Prompt
* ``powershell`` – Windows PowerShell 5.1 (always present on Windows 10/11)
* ``pwsh``       – PowerShell 7+, only offered when installed
* ``ssh``        – a saved server, through native OpenSSH (built by ``SSHCommandBuilder``)
* ``adb``        – an Android device shell (``adb -s <serial> shell``); commands run on the phone
* ``bash`` ``zsh`` ``fish`` ``nu`` – other installed shells (Windows: Git Bash for ``bash``), offered
  only when found and, on Linux, only when they differ from the login shell already shown as ``cmd``
* ``termora``    – Termora Shell, the built-in Rust shell (``termora-shell``), when it is bundled/built

On Linux the ``cmd`` kind is the user's login shell (``$SHELL``, usually bash), so every "new terminal"
action works unchanged; ``powershell`` does not exist there and ``pwsh`` is offered when installed.

Local shells get a *clean* copy of the user's environment: the variables this application sets for
its own SSH password helper (``SSH_ASKPASS*``, ``OSM_*``) are removed, so local and remote sessions
are isolated and a local shell can never read a saved server password through them.
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

LOCAL_KINDS = ("cmd", "powershell", "pwsh", "bash", "zsh", "fish", "nu", "termora")
EXTRA_SHELLS = ("bash", "zsh", "fish", "nu")
ADB_KIND = "adb"
_PRIVATE_ENV_PREFIXES = ("OSM_", "SSH_ASKPASS", "PYINSTALLER_", "_MEIPASS", "_PYI_")
_PRIVATE_ENV = {"PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"}
if sys.platform == "win32":
    _PRIVATE_ENV.add("DISPLAY")   # on Linux a local shell needs it to start windowed programs


@dataclass(frozen=True)
class TerminalProfile:
    kind: str                     # cmd | powershell | pwsh | ssh | adb
    server_id: int | None = None
    title: str = ""
    cwd: str = ""                 # local shells: starting folder ("" = the user's home)
    serial: str = ""              # adb: the Android device serial

    @property
    def is_local(self) -> bool:
        return self.kind in LOCAL_KINDS

    @property
    def history_scope(self) -> str | int:
        """Key for command history: the server id, or ``local:<kind>`` for local shells."""
        if self.kind == ADB_KIND:
            return f"adb:{self.serial}"
        return self.server_id if self.kind == "ssh" and self.server_id else f"local:{self.kind}"


IS_WINDOWS = sys.platform == "win32"


def _posix_shell() -> str | None:
    for cand in (os.environ.get("SHELL", ""), "/bin/bash", "/bin/sh"):
        if cand and Path(cand).is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def _shell_title() -> str:
    if IS_WINDOWS:
        return "CMD"
    name = Path(_posix_shell() or "sh").name
    return {"bash": "Bash", "zsh": "Zsh", "fish": "Fish", "sh": "Shell"}.get(name, name.capitalize() or "Terminal")


LOCAL_TITLES = {"cmd": _shell_title(), "powershell": "PowerShell", "pwsh": "PowerShell 7", "bash": "Bash",
                "zsh": "Zsh", "fish": "Fish", "nu": "Nushell", "termora": "Termora Shell"}
TERMORA_SHELL_ENV = "TERMORA_SHELL_BIN"      # override the termora-shell executable (development)


def termora_shell_executable() -> str | None:
    """The bundled ``termora-shell`` next to the application, or a development build in rust_engine/."""
    name = "termora-shell.exe" if IS_WINDOWS else "termora-shell"
    override = os.environ.get(TERMORA_SHELL_ENV)
    if override:
        return override if Path(override).is_file() else None
    import config

    base = config.app_base_dir()
    bundle = Path(getattr(sys, "_MEIPASS", base))      # PyInstaller 6 puts binaries in _internal\
    for cand in (bundle / name, base / name, base / "rust_engine" / "target" / "release" / name,
                 base / "rust_engine" / "target" / "debug" / name):
        if cand.is_file():
            return str(cand)
    return None


def _git_bash() -> str | None:
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", ""),
                 str(Path(os.environ.get("LOCALAPPDATA", "")) / "Programs")):
        if base:
            exe = Path(base, "Git", "bin", "bash.exe")
            if exe.is_file():
                return str(exe)
    return None


def _extra_shell(kind: str) -> str | None:
    if IS_WINDOWS:
        if kind == "bash":
            return _git_bash()          # System32\bash.exe is the WSL launcher, not a local shell
        found = shutil.which(f"{kind}.exe")
        return found
    found = shutil.which(kind)
    login = _posix_shell()
    if found and login and Path(found).resolve() == Path(login).resolve():
        return None                     # already offered as the default "cmd" entry
    return found


def _system32() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def local_executable(kind: str) -> str | None:
    if kind == "termora":
        return termora_shell_executable()
    if kind in EXTRA_SHELLS:
        return _extra_shell(kind)
    if not IS_WINDOWS:
        if kind == "cmd":
            return _posix_shell()
        if kind == "pwsh":
            return shutil.which("pwsh")
        if kind == "powershell":
            return None
        raise ValueError(f"not a local terminal kind: {kind}")
    if kind == "cmd":
        exe = os.environ.get("ComSpec") or str(_system32() / "cmd.exe")
        return exe if Path(exe).is_file() else None
    if kind == "powershell":
        exe = _system32() / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        return str(exe) if exe.is_file() else shutil.which("powershell.exe")
    if kind == "pwsh":
        found = shutil.which("pwsh.exe")
        if found:
            return found
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"),):
            for exe in sorted(Path(base, "PowerShell").glob("*/pwsh.exe"), reverse=True):
                return str(exe)
        return None
    raise ValueError(f"not a local terminal kind: {kind}")


def available_local_profiles() -> list[TerminalProfile]:
    return [TerminalProfile(k, title=LOCAL_TITLES[k]) for k in LOCAL_KINDS if local_executable(k)]


def local_command(kind: str) -> list[str]:
    exe = local_executable(kind)
    if not exe:
        raise FileNotFoundError(f"{LOCAL_TITLES.get(kind, kind)} is not installed on this computer.")
    if kind in ("powershell", "pwsh"):
        return [exe, "-NoLogo"]
    if kind == "termora":
        return [exe]
    if kind == "bash":
        return [exe, "--login", "-i"]
    if kind in ("zsh", "fish", "nu"):
        return [exe, "-l"]
    if not IS_WINDOWS:
        return [exe, "-l"]      # a login shell reads ~/.profile, like a desktop terminal does
    return [exe]


def local_environment(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key.upper().startswith(_PRIVATE_ENV_PREFIXES) or key.upper() in _PRIVATE_ENV:
            env.pop(key)
    env.setdefault("TERM_PROGRAM", "Termora")
    if "TERMORA_SHELL_HISTORY" not in env:
        import contextlib

        import config

        with contextlib.suppress(OSError):           # no data dir: Termora Shell keeps history in memory
            env["TERMORA_SHELL_HISTORY"] = str(config.data_dir() / "termora_shell_history")
    if not IS_WINDOWS:
        env["TERM"] = "xterm-256color"
    return env


def local_start_dir() -> str:
    home = Path.home()
    return str(home) if home.is_dir() else os.getcwd()


def format_exit_code(code) -> str:
    """Windows NTSTATUS codes read better in hex (0xC000013A instead of 3221225786)."""
    if code is None:
        return "unknown"
    try:
        c = int(code)
    except (TypeError, ValueError):
        return str(code)
    if c < 0:
        c &= 0xFFFFFFFF
    return f"0x{c:08X}" if c > 0xFFFF else str(c)
