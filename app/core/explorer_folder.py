"""Which folder is the active File Explorer window showing?

Used when Termora is started through its shortcut — e.g. by clicking the "Termora.lnk" suggestion
under Explorer's address bar — because a shortcut always starts in Termora's own folder. If the
window in front is a File Explorer window, its folder is where the user wants the terminal.

Windows 11 Explorer tabs share one top-level window; the active tab is the one whose name is shown
in the window title. Only real file-system folders are returned (not "This PC", libraries, …).
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)

EXPLORER_CLASSES = {"CabinetWClass", "ExploreWClass"}


def _foreground_explorer_hwnd() -> tuple[int, str] | None:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = wintypes.HWND
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    if cls.value not in EXPLORER_CLASSES:
        return None
    title = ctypes.create_unicode_buffer(1024)
    user32.GetWindowTextW(hwnd, title, 1024)
    return int(hwnd), title.value


def _explorer_tabs() -> list[tuple[int, str, str]]:
    """(hwnd, display name, path) of every open Explorer tab, via the Shell.Application COM object."""
    from PySide6.QtAxContainer import QAxObject
    out: list[tuple[int, str, str]] = []
    shell = QAxObject("Shell.Application")
    wins = shell.querySubObject("Windows()")
    if wins is None:
        return out
    for i in range(int(wins.property("Count") or 0)):
        w = wins.querySubObject("Item(QVariant)", i)
        if w is None:
            continue
        try:
            hwnd = int(w.property("HWND") or 0)
            name = str(w.property("LocationName") or "")
            doc = w.querySubObject("Document")
            folder = doc.querySubObject("Folder") if doc is not None else None
            item = folder.querySubObject("Self") if folder is not None else None
            path = str(item.property("Path") or "") if item is not None else ""
        except Exception:  # noqa: BLE001 - a window closing while we look
            continue
        out.append((hwnd, name, path))
    return out


def pick_active_tab(hwnd: int, title: str, tabs: list[tuple[int, str, str]]) -> str | None:
    """The path of the active tab of window ``hwnd`` (pure function, unit-tested)."""
    mine = [(name, path) for h, name, path in tabs if h == hwnd and path]
    if len(mine) == 1:
        return mine[0][1]
    # Window title looks like "DBMS_2025 - File Explorer" (or localized); match the active tab's name.
    head = title.rsplit(" - ", 1)[0].strip() if " - " in title else title.strip()
    matches = [path for name, path in mine if name and (head == name or head.startswith(name + " "))]
    return matches[0] if len(matches) == 1 else None


def foreground_explorer_folder() -> str | None:
    """Folder of the File Explorer window in front, or None."""
    if sys.platform != "win32":
        return None
    try:
        fg = _foreground_explorer_hwnd()
        if fg is None:
            return None
        path = pick_active_tab(fg[0], fg[1], _explorer_tabs())
    except Exception as e:  # noqa: BLE001 - never block startup on this convenience
        log.debug("Explorer folder lookup failed: %s", e)
        return None
    return path if path and Path(path).is_dir() else None
