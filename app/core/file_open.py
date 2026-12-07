"""Open files with their default Windows application (like double-clicking in File Explorer).

Programs and scripts are treated carefully:
* a *local* one is only started after the user confirms (the caller asks);
* a file *downloaded from a server* is never started automatically — Explorer is opened with the
  file selected instead, so the user decides.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# Extensions Windows would execute (or that run code) when "opened".
EXECUTABLE_EXTENSIONS = {
    ".exe", ".com", ".scr", ".pif", ".msi", ".msp", ".msix", ".appx", ".bat", ".cmd", ".ps1", ".psm1", ".vbs",
    ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".cpl", ".lnk", ".url", ".reg", ".jar", ".py", ".pyw",
    ".application", ".gadget", ".inf", ".chm", ".scf", ".dll",
}


def is_executable(path: str | Path) -> bool:
    return Path(path).suffix.lower() in EXECUTABLE_EXTENSIONS


def open_with_default_app(path: str | Path) -> bool:
    """Open ``path`` with the app Windows associates with its type. Returns False if it failed."""
    p = Path(path)
    if not p.exists():
        return False
    if sys.platform == "win32":
        try:
            os.startfile(str(p))   # noqa: S606 - ShellExecute "open", exactly like Explorer
            return True
        except OSError:
            return False
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    return QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))


def open_with_dialog(path: str | Path) -> None:
    """Windows' own "Open with…" chooser."""
    subprocess.Popen(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", str(Path(path))],
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def show_in_explorer(path: str | Path) -> None:
    """Open File Explorer with ``path`` selected (or the folder itself)."""
    p = Path(path)
    if p.is_dir():
        subprocess.Popen(["explorer.exe", str(p)])
    else:
        subprocess.Popen(["explorer.exe", f"/select,{p}"])
