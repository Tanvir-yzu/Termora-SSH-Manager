"""Search a local folder and all its subfolders by name (the SFTP page's "Enter = include subfolders")."""
from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable

MAX_RESULTS = 2000
MAX_SECONDS = 60
_SKIP_DIRS = {"$recycle.bin", "system volume information", "$windows.~bt", "$windows.~ws", "windowsapps"}
_HIDDEN = 0x2 | 0x4                      # FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM


@dataclass
class Hit:
    path: str
    name: str
    is_dir: bool
    size: int
    mtime: float


def _visible(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)():
            return False
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return False
    if sys.platform != "win32" and entry.name.startswith("."):    # Linux/macOS: dotfiles are hidden
        return False
    return not (attrs & _HIDDEN) and not entry.name.startswith("$")


def search(root: str, term: str, cancel_event: threading.Event | None = None,
           on_batch: Callable[[list[Hit]], None] | None = None,
           max_results: int = MAX_RESULTS, max_seconds: float = MAX_SECONDS) -> tuple[list[Hit], bool]:
    """Breadth-first name search. Returns (hits, truncated). Hidden/system items and links are skipped."""
    needle = term.strip().lower()
    hits: list[Hit] = []
    if not needle or not os.path.isdir(root):
        return hits, False
    start = time.monotonic()
    batch: list[Hit] = []
    last_emit = start
    queue = [root]
    truncated = False
    while queue:
        if cancel_event is not None and cancel_event.is_set():
            break
        if time.monotonic() - start > max_seconds:
            truncated = True
            break
        folder = queue.pop(0)
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in entries:
            if not _visible(e):
                continue
            try:
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir and e.name.lower() not in _SKIP_DIRS:
                queue.append(e.path)
            if needle in e.name.lower():
                try:
                    st = e.stat(follow_symlinks=False)
                    size, mtime = (0 if is_dir else st.st_size), st.st_mtime
                except OSError:
                    size, mtime = 0, 0.0
                h = Hit(e.path, e.name, is_dir, size, mtime)
                hits.append(h)
                batch.append(h)
                if len(hits) >= max_results:
                    truncated = True
                    queue.clear()
                    break
        now = time.monotonic()
        if on_batch and batch and (now - last_emit > 0.25 or not queue):
            on_batch(batch)
            batch = []
            last_emit = now
    if on_batch and batch:
        on_batch(batch)
    return hits, truncated
