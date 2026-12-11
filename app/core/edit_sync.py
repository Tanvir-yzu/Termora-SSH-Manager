"""Edit a server file locally and save it back automatically.

When a remote file is opened from the SFTP page, Termora downloads a temporary copy and opens it with
the Windows app for its type. :class:`EditSync` then watches that copy; every time it is saved, the
SFTP page uploads it back to the same remote path.

Watching uses ``QFileSystemWatcher`` for quick reaction plus a light poll as a fallback, because many
editors save by writing a new file and renaming it over the old one (the watcher then loses the
path). Changes are debounced so a file that is still being written is never uploaded half-way.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal


def local_stamp(path: str) -> tuple[int, int] | None:
    """(mtime_ns, size) of a local file, or None if it is gone."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


@dataclass
class EditedFile:
    server_id: int
    server_name: str
    remote_path: str
    local_path: str
    synced: tuple[int, int] | None          # local stamp of the copy that matches the server
    remote_stamp: tuple[int, str] | None     # (size, mtime) on the server when we last synced
    uploads: int = 0
    busy: bool = False                       # a conflict check or upload is in progress
    dirty_again: bool = False                # saved again while busy
    skipped: tuple[int, int] | None = field(default=None)   # local stamp the user chose not to upload

    @property
    def name(self) -> str:
        return Path(self.local_path).name

    def needs_upload(self) -> bool:
        now = local_stamp(self.local_path)
        return now is not None and now != self.synced and now != self.skipped


class EditSync(QObject):
    """Watches the local copies of opened remote files and reports saves."""

    changed = Signal(object)        # EditedFile with unsynced local changes
    files_changed = Signal()        # the watch list changed

    DEBOUNCE_MS = 800
    POLL_MS = 2000

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._files: dict[str, EditedFile] = {}
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._schedule)
        self._watcher.directoryChanged.connect(self._schedule)
        self._debounce = QTimer(self, singleShot=True, interval=self.DEBOUNCE_MS)
        self._debounce.timeout.connect(self.check)
        self._poll = QTimer(self, interval=self.POLL_MS)
        self._poll.timeout.connect(self.check)

    # -- watch list ---------------------------------------------------------------------------------------
    @staticmethod
    def _key(path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    def files(self) -> list[EditedFile]:
        return list(self._files.values())

    def get(self, local_path: str) -> EditedFile | None:
        return self._files.get(self._key(local_path))

    def watch(self, server_id: int, server_name: str, remote_path: str, local_path: str,
              remote_stamp: tuple[int, str] | None) -> EditedFile:
        f = EditedFile(server_id, server_name, remote_path, local_path, local_stamp(local_path), remote_stamp)
        self._files[self._key(local_path)] = f
        self._rewatch()
        if not self._poll.isActive():
            self._poll.start()
        self.files_changed.emit()
        return f

    def unwatch(self, local_path: str) -> EditedFile | None:
        f = self._files.pop(self._key(local_path), None)
        self._rewatch()
        if not self._files:
            self._poll.stop()
        if f:
            self.files_changed.emit()
        return f

    def clear(self) -> None:
        self._files.clear()
        self._rewatch()
        self._poll.stop()
        self._debounce.stop()
        self.files_changed.emit()

    def _rewatch(self) -> None:
        wanted: set[str] = set()
        for f in self._files.values():
            # Watching the file itself holds it open on Windows, which blocks an editor's atomic
            # save (write a temp file + os.replace over the original). The directory watch plus the
            # poll timer still catch those saves.
            if sys.platform != "win32":
                wanted.add(f.local_path)
            wanted.add(str(Path(f.local_path).parent))
        current = set(self._watcher.files()) | set(self._watcher.directories())
        gone = current - wanted
        if gone:
            self._watcher.removePaths(list(gone))
        new = [p for p in wanted - current if os.path.exists(p)]
        if new:
            self._watcher.addPaths(new)

    # -- change detection ---------------------------------------------------------------------------------
    def _schedule(self, *_args) -> None:
        self._debounce.start()          # restart: wait until writes settle

    def mark_synced(self, f: EditedFile, stamp: tuple[int, int] | None) -> None:
        f.synced = stamp
        f.skipped = None

    def check(self) -> None:
        """Emit ``changed`` for every watched file whose local copy differs from the synced one."""
        self._rewatch()                 # an atomic save replaces the file: watch the new one
        for f in list(self._files.values()):
            if f.busy:
                if f.needs_upload():
                    f.dirty_again = True
                continue
            if f.needs_upload():
                self.changed.emit(f)
