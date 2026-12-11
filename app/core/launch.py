"""Command-line / "type termora in Explorer" launch handling.

Windows starts a program typed into File Explorer's address bar (or Win+R) with the *current
folder as its working directory*, exactly like ``cmd``. Termora uses that: started from a folder
other than its own install folder it opens a local terminal there. A normal start from the Start
menu shortcut (whose working directory is the install folder) just opens the app.

Explicit options::

    Termora.exe [--cmd | --powershell | --pwsh] [--dir <folder> | <folder>]
    Termora.exe --no-terminal          start without opening a terminal
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

SHELL_FLAGS = {"--cmd": "cmd", "--powershell": "powershell", "--pwsh": "pwsh"}
SHELLS = ("cmd", "powershell", "pwsh")
# Options used by the app itself (diagnostics / packaging checks): never treated as a launch request.
INTERNAL_FLAGS = ("--smoke-test", "--screenshot", "--self-test-pty", "--self-test-keyring", "--self-test-plugins",
                  "--askpass")


@dataclass(frozen=True)
class LaunchRequest:
    shell: str | None      # None = the shell chosen in Settings
    directory: str         # existing absolute folder ("" = the shell's default)


def is_internal(argv: list[str]) -> bool:
    return any(a in INTERNAL_FLAGS for a in argv)


def _is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def parse_launch(args: list[str], cwd: str, app_dir: str | Path, windows_dir: str | Path | None = None
                 ) -> LaunchRequest | None:
    """Decide whether this start should open a terminal, which shell, and where."""
    if is_internal(args) or "--no-terminal" in args:
        return None
    shell: str | None = None
    directory = ""
    explicit = False
    i = 0
    while i < len(args):
        a = args[i]
        if a in SHELL_FLAGS:
            shell, explicit = SHELL_FLAGS[a], True
        elif a == "--dir" and i + 1 < len(args):
            directory, explicit = args[i + 1], True
            i += 1
        elif a.startswith("--dir="):
            directory, explicit = a.split("=", 1)[1], True
        elif not a.startswith("-") and not directory:
            directory, explicit = a, True
        i += 1
    if directory:
        p = Path(os.path.expandvars(directory.strip().strip('"'))).expanduser()
        if not p.is_absolute():
            p = Path(cwd) / p
        directory = str(p.resolve()) if p.is_dir() else ""
    if explicit:
        return LaunchRequest(shell, directory or (cwd if cwd and Path(cwd).is_dir() else ""))
    # Implicit: started from a folder (Explorer address bar, Win+R, a console), not from the shortcut.
    if not cwd or not Path(cwd).is_dir():
        return None
    here = Path(cwd)
    windows = Path(windows_dir or os.environ.get("SystemRoot", r"C:\Windows"))
    if _is_under(here, Path(app_dir)) or _is_under(here, windows):
        return None
    return LaunchRequest(None, str(here.resolve()))
