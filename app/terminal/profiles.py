"""Terminal profiles: what a terminal pane runs.

* ``cmd``        – Windows Command Prompt
* ``powershell`` – Windows PowerShell 5.1 (always present on Windows 10/11)
* ``pwsh``       – PowerShell 7+, only offered when installed
* ``ssh``        – a saved server, through native OpenSSH (built by ``SSHCommandBuilder``)

Local shells get a *clean* copy of the user's environment: the variables this application sets for
its own SSH password helper (``SSH_ASKPASS*``, ``OSM_*``) are removed, so local and remote sessions
are isolated and a local shell can never read a saved server password through them.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path

LOCAL_KINDS = ("cmd", "powershell", "pwsh")
_PRIVATE_ENV_PREFIXES = ("OSM_", "SSH_ASKPASS", "PYINSTALLER_", "_MEIPASS", "_PYI_")
_PRIVATE_ENV = {"DISPLAY", "PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"}


@dataclass(frozen=True)
class TerminalProfile:
    kind: str                     # cmd | powershell | pwsh | ssh
    server_id: int | None = None
    title: str = ""
    cwd: str = ""                 # local shells: starting folder ("" = the user's home)

    @property
    def is_local(self) -> bool:
        return self.kind in LOCAL_KINDS

    @property
    def history_scope(self) -> str | int:
        """Key for command history: the server id, or ``local:<kind>`` for local shells."""
        return self.server_id if self.kind == "ssh" and self.server_id else f"local:{self.kind}"


LOCAL_TITLES = {"cmd": "CMD", "powershell": "PowerShell", "pwsh": "PowerShell 7"}


def _system32() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"


def local_executable(kind: str) -> str | None:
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
    return [exe]


def local_environment(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key.upper().startswith(_PRIVATE_ENV_PREFIXES) or key.upper() in _PRIVATE_ENV:
            env.pop(key)
    env.setdefault("TERM_PROGRAM", "Termora")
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
