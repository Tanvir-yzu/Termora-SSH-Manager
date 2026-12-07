"""Quick access folders, as in File Explorer's navigation pane.

Windows keeps the list (pinned and frequent folders) in the shell folder
``shell:::{3936E9E4-D92C-4EEE-A85A-BC16D5EA0819}``; it is read through the Shell.Application COM
object, so Termora shows exactly what Explorer shows. If that is not available, the standard
folders (Desktop, Downloads, Documents, Pictures, Music, Videos) are used.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)

FREQUENT_FOLDERS = "shell:::{3936E9E4-D92C-4EEE-A85A-BC16D5EA0819}"


def standard_folders() -> list[tuple[str, str]]:
    from PySide6.QtCore import QStandardPaths as SP
    out = []
    for name, loc in (("Desktop", SP.DesktopLocation), ("Downloads", SP.DownloadLocation),
                      ("Documents", SP.DocumentsLocation), ("Pictures", SP.PicturesLocation),
                      ("Music", SP.MusicLocation), ("Videos", SP.MoviesLocation)):
        path = SP.writableLocation(loc)
        if path and Path(path).is_dir():
            out.append((name, str(Path(path))))
    return out


def windows_quick_access() -> list[tuple[str, str]]:
    """(name, path) of Explorer's Quick access folders; [] if they cannot be read."""
    if sys.platform != "win32":
        return []
    try:
        from PySide6.QtAxContainer import QAxObject
        shell = QAxObject("Shell.Application")
        ns = shell.querySubObject("NameSpace(QVariant)", FREQUENT_FOLDERS)
        items = ns.querySubObject("Items()") if ns is not None else None
        if items is None:
            return []
        out = []
        for i in range(int(items.property("Count") or 0)):
            it = items.querySubObject("Item(QVariant)", i)
            if it is None:
                continue
            path = str(it.property("Path") or "")
            name = str(it.property("Name") or "") or Path(path).name
            if path and Path(path).is_dir():          # real folders only (not zip files or libraries)
                out.append((name, path))
        return out
    except Exception as e:  # noqa: BLE001 - optional convenience
        log.debug("Quick access could not be read: %s", e)
        return []


def quick_access(extra_pins: list[str] | None = None) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """(Explorer's Quick access or the standard folders, Termora's own pins not already listed)."""
    base = windows_quick_access() or standard_folders()
    seen = {str(Path(p)).lower() for _n, p in base}
    pins = []
    for p in extra_pins or []:
        if Path(p).is_dir() and str(Path(p)).lower() not in seen:
            pins.append((Path(p).name or p, str(Path(p))))
            seen.add(str(Path(p)).lower())
    return base, pins
