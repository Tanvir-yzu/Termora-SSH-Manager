"""Dual-pane file manager: this PC (left) ⇄ Android device (right), with a transfer queue.

* Drag files between the panes (or from Windows Explorer onto the device pane) to transfer them.
* Upload → / ← Download buttons act on the selection of the respective pane (batch).
* Name conflicts are resolved per batch: Replace, Keep both (``name (1).ext``) or Skip.
* The queue runs a limited number of transfers per device; it can be **paused** (no new transfer
  starts — running ones finish; ADB cannot pause a single transfer), jobs can be cancelled
  (partial files are removed) and failed ones retried.
* The PC pane lists folders with ``os.scandir`` in a worker thread (no file-system watcher).
"""
from __future__ import annotations

import json
import os
import string
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QMimeData, QSignalBlocker, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLineEdit,
    QMenu,
    QProgressBar,
    QRadioButton,
    QSplitter,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.android.adb import AdbError
from app.android.files import HOME, unique_name
from app.android.models import AndroidDevice, RemoteEntry
from app.android.transfers import (
    ACTIVE,
    CANCELLED,
    DONE,
    FAILED,
    QUEUED,
    RUNNING,
    TransferJob,
    TransferQueue,
)
from app.core import file_open
from app.ui.components import icons
from app.ui.components.android.media_preview import (
    PHOTOS,
    VIDEOS,
    MediaPreview,
    is_media,
)
from app.ui.components.widgets import (
    EmptyState,
    IconLabel,
    SearchEdit,
    Spinner,
    button,
    confirm,
    error_text,
    fmt_bytes,
    label,
    tool_button,
)
from app.ui.themes import theme
from app.workers.tasks import TaskHandle, run_task

MIME_DEVICE = "application/x-termora-device-paths"


def default_download_dir(settings) -> Path:
    custom = settings.get("adb_download_dir")
    if custom and Path(custom).is_dir():
        return Path(custom)
    d = Path.home() / "Downloads" / "Termora Devices"
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class LocalEntry:
    name: str
    path: str
    is_dir: bool
    size: int | None
    modified: str


def list_local(folder: str) -> list[LocalEntry]:
    """Folder contents (or the drive list for "" on Windows), folders first."""
    if not folder:
        drives = [f"{c}:\\" for c in string.ascii_uppercase if os.path.exists(f"{c}:\\")] if sys.platform == "win32" \
            else ["/"]
        return [LocalEntry(d, d, True, None, "") for d in drives]
    out = []
    with os.scandir(folder) as it:
        for e in it:
            try:
                is_dir = e.is_dir()
                st = e.stat()
            except OSError:
                continue
            out.append(LocalEntry(e.name, e.path, is_dir, None if is_dir else st.st_size,
                                  time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))))
    out.sort(key=lambda x: (not x.is_dir, x.name.lower()))
    return out


# ============================================================================================== panes
class _Tree(QTreeWidget):
    dropped = Signal(object)          # QMimeData

    def __init__(self, accept_urls: bool, accept_device: bool, mime_for):
        super().__init__()
        self._accept_urls, self._accept_device, self._mime_for = accept_urls, accept_device, mime_for
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setRootIsDecorated(False)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setSortingEnabled(False)

    def _ok(self, md: QMimeData) -> bool:
        if md.hasFormat(MIME_DEVICE):
            return self._accept_device
        return md.hasUrls() and self._accept_urls

    def mimeData(self, items) -> QMimeData:  # noqa: N802 - Qt override
        return self._mime_for(items)

    def mimeTypes(self) -> list[str]:  # noqa: N802
        return [MIME_DEVICE, "text/uri-list"]

    def supportedDropActions(self):  # noqa: N802
        return Qt.CopyAction

    def dragEnterEvent(self, e) -> None:
        if self._ok(e.mimeData()) and e.source() is not self:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e) -> None:
        if self._ok(e.mimeData()) and e.source() is not self:
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e) -> None:
        if self._ok(e.mimeData()) and e.source() is not self:
            e.acceptProposedAction()
            self.dropped.emit(e.mimeData())
        else:
            e.ignore()


class _Pane(QFrame):
    """Shared chrome: title, navigation bar, tree, loading / error states."""

    def __init__(self, title: str, icon: str):
        super().__init__()
        self.setObjectName("AndroidFilePane")
        self.setMinimumWidth(330)
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 14, 14, 12)
        v.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(6)
        badge = QFrame()
        badge.setObjectName("FileOrigin")
        badge.setProperty("device", icon == "smartphone")
        badge.setFixedSize(34, 34)
        badge_layout = QHBoxLayout(badge)
        badge_layout.setContentsMargins(0, 0, 0, 0)
        badge_layout.addWidget(IconLabel(icon, "success" if icon == "smartphone" else "accent", 18))
        head.addWidget(badge)
        t = label(title)
        t.setObjectName("PaneTitle")
        head.addWidget(t)
        self.search = SearchEdit("Filter files")
        self.search.setAccessibleName(f"Filter {title} by name")
        self.search.setToolTip("Filter the current folder by name")
        self.search.setMaximumWidth(195)
        self.search.setMinimumWidth(84)
        head.addStretch()
        head.addWidget(self.search, 10)
        self.head = head
        v.addLayout(head)
        nav = QHBoxLayout()
        nav.setSpacing(3)
        self.btn_up = tool_button("arrow-up", "Up one level", self.go_up)
        self.btn_home = tool_button("home", "Home", self.go_home)
        self.btn_refresh = tool_button("refresh", "Refresh", self.refresh)
        self.path = QLineEdit()
        self.path.setAccessibleName(f"{title} folder path")
        self.path.setToolTip("Enter a folder path and press Enter")
        self.path.returnPressed.connect(lambda: self.navigate(self.path.text().strip()))
        for w in (self.btn_up, self.btn_home, self.btn_refresh):
            nav.addWidget(w)
        nav.addWidget(self.path, 1)
        v.addLayout(nav)
        self.stack = QStackedWidget()
        self.tree = self._make_tree()
        self.tree.setObjectName("AndroidFileList")
        self.tree.setAccessibleName(f"{title} files")
        self.tree.setTextElideMode(Qt.ElideMiddle)
        self.tree.setIconSize(QSize(18, 18))
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels(["Name", "Size", "Modified"])
        hh = self.tree.header()
        hh.setStretchLastSection(False)
        self.tree.headerItem().setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.tree.itemActivated.connect(self._activated)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        loading = QWidget()
        ll = QVBoxLayout(loading)
        ll.setAlignment(Qt.AlignCenter)
        self.spinner = Spinner(22)
        ll.addWidget(self.spinner, 0, Qt.AlignHCenter)
        ll.addWidget(label("Loading…", "muted"), 0, Qt.AlignHCenter)
        self.error = EmptyState("alert", "Cannot open this folder", "",
                                button("Go back", "arrow-left", None, on_click=self.go_up))
        self.stack.addWidget(self.tree)
        self.stack.addWidget(loading)
        self.stack.addWidget(self.error)
        v.addWidget(self.stack, 1)
        self.footer = QHBoxLayout()
        self.status = label("", "muted", wrap=True)
        self.status.setTextFormat(Qt.PlainText)
        self.footer.addWidget(self.status, 1)
        self.btn_preview = tool_button("eye", "Preview photo or video", self._preview_selected)
        self.btn_preview.setAccessibleName("Preview photo or video")
        self.btn_preview.hide()
        self.footer.addWidget(self.btn_preview)
        v.addLayout(self.footer)
        self.folder = ""
        self._listing: TaskHandle | None = None
        self._matches = 0
        self._folders = 0
        self.search.textChanged.connect(self._filter)
        self.tree.itemSelectionChanged.connect(self._update_status)

    # subclasses
    def _make_tree(self) -> _Tree: ...
    def navigate(self, folder: str) -> None: ...
    def go_up(self) -> None: ...
    def go_home(self) -> None: ...
    def _activated(self, item) -> None: ...
    def _menu(self, pos) -> None: ...

    def refresh(self) -> None:
        self.navigate(self.folder)

    def _loading(self, on: bool) -> None:
        self.search.setEnabled(not on)
        if on:
            self.tree.clearSelection()
            self._update_buttons()
            self.status.clear()
            self.spinner.start()
            self.stack.setCurrentIndex(1)
        else:
            self.spinner.stop()
            self.stack.setCurrentIndex(0)
            self.path.setToolTip(self.path.text())
            self._filter()

    def _show_error(self, text: str) -> None:
        self.spinner.stop()
        self.stack.setCurrentIndex(2)
        self.status.setText(text)

    def _filter(self) -> None:
        query = self.search.text().strip().casefold()
        self._matches = 0
        with QSignalBlocker(self.tree):
            for index in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(index)
                visible = query in item.data(0, Qt.UserRole).name.casefold()
                if not visible:
                    item.setSelected(False)
                item.setHidden(not visible)
                self._matches += int(visible)
        self._update_status()
        self._update_buttons()

    def _update_buttons(self) -> None:
        """Device panes also update their rename and delete actions after filtering."""

    def _update_status(self) -> None:
        selected = self.selected_items()
        self.btn_preview.setVisible(len(selected) == 1 and not selected[0].is_dir and is_media(selected[0].name))
        if selected:
            suffix = ""
            if all(not entry.is_dir and entry.size is not None for entry in selected):
                suffix = f" · {fmt_bytes(sum(entry.size for entry in selected))}"
            self.status.setText(f"{len(selected)} selected{suffix}")
        elif self.search.text().strip():
            self.status.setText(f"{self._matches} of {len(self.entries)} items" if self._matches else "No matches")
        else:
            files = len(self.entries) - self._folders
            parts = [f"{n} {name}" + ("s" if n != 1 else "")
                     for n, name in ((self._folders, "folder"), (files, "file")) if n]
            self.status.setText(" · ".join(parts) or "Empty folder")

    def _file_icon(self, entry: LocalEntry | RemoteEntry) -> QIcon:
        p = theme.current()
        if entry.is_dir:
            return icons.icon("folder", p.accent, 18) if self.folder else icons.icon("disk", p.muted, 18)
        suffix = Path(entry.name).suffix.lower()
        if suffix in PHOTOS:
            return icons.icon("image", p.purple, 18)
        if suffix in VIDEOS or suffix in {".mp3", ".wav"}:
            return icons.icon("play", p.cyan, 18)
        if suffix in {".zip", ".rar", ".7z", ".apk", ".tar", ".gz"}:
            return icons.icon("package", p.warning, 18)
        return icons.icon("file", p.muted, 18)

    def _fill(self) -> None:
        self.tree.clear()
        self._folders = sum(entry.is_dir for entry in self.entries)
        for entry in self.entries:
            name, tip = entry.name, entry.path
            if isinstance(entry, RemoteEntry):
                if entry.is_link and entry.link_target:
                    name += f"  →  {entry.link_target}"
                tip += f"\n{entry.permissions}"
            if not entry.is_dir and is_media(entry.name):
                tip += "\nDouble-click to download and preview" if isinstance(entry, RemoteEntry) else "\nDouble-click to preview"
            it = QTreeWidgetItem([name, "" if entry.is_dir else fmt_bytes(entry.size), entry.modified.split(" ")[0]])
            it.setIcon(0, self._file_icon(entry))
            it.setData(0, Qt.UserRole, entry)
            it.setToolTip(0, tip)
            it.setToolTip(2, entry.modified)
            it.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            self.tree.addTopLevelItem(it)

    def selected_items(self) -> list:
        return [it.data(0, Qt.UserRole) for it in self.tree.selectedItems()]

    def _preview_selected(self) -> None:
        items = self.tree.selectedItems()
        if len(items) == 1:
            self._activated(items[0])


class LocalPane(_Pane):
    open_requested = Signal(str)
    download_drop = Signal(list)       # device entries dropped here (dicts)

    def __init__(self, start: str):
        super().__init__("This PC", "monitor")
        self.entries: list[LocalEntry] = []
        self.tree.dropped.connect(self._dropped)
        self.navigate(start)

    def _make_tree(self) -> _Tree:
        return _Tree(accept_urls=False, accept_device=True, mime_for=self._mime)

    def _mime(self, items) -> QMimeData:
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(it.data(0, Qt.UserRole).path) for it in items
                    if it.data(0, Qt.UserRole) and self.folder])
        return md

    def _dropped(self, md: QMimeData) -> None:
        if md.hasFormat(MIME_DEVICE):
            self.download_drop.emit(json.loads(bytes(md.data(MIME_DEVICE)).decode("utf-8")))

    def navigate(self, folder: str) -> None:
        folder = folder.strip().strip('"')
        if folder and not Path(folder).is_dir():
            self.status.setText(f"{folder} is not a folder")
            self.path.setText(self.folder)
            return
        if folder != self.folder:
            self.search.clear()
        if self._listing:
            self._listing.cancel()
        self._loading(True)

        def done(entries: list[LocalEntry]) -> None:
            self._listing = None
            self.folder = folder
            self.path.setText(folder or "This PC")
            self.entries = entries
            self._fill()
            self._loading(False)
            if not folder:
                self.status.setText("Drives")

        def failed(e: BaseException) -> None:
            self._listing = None
            self._show_error(f"{folder}: {e}")

        self._listing = run_task(list_local, folder, on_done=done, on_error=failed, context=self)

    def go_up(self) -> None:
        if not self.folder:
            return
        parent = str(Path(self.folder).parent)
        self.navigate("" if parent == self.folder else parent)

    def go_home(self) -> None:
        self.navigate(str(Path.home()))

    def _activated(self, item) -> None:
        e: LocalEntry = item.data(0, Qt.UserRole)
        if e.is_dir:
            self.navigate(e.path)
        else:
            self.open_requested.emit(e.path)

    def _menu(self, pos) -> None:
        m = QMenu(self)
        sel = self.selected_items()
        if len(sel) == 1 and not sel[0].is_dir:
            m.addAction("Preview" if is_media(sel[0].path) else "Open", lambda: self.open_requested.emit(sel[0].path))
        m.addAction(icons.icon("folder", theme.current().muted, 16), "Open in Explorer",
                    lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder or str(Path.home()))))
        m.addAction(icons.icon("refresh", theme.current().muted, 16), "Refresh", self.refresh)
        m.exec(self.tree.viewport().mapToGlobal(pos))


class DevicePane(_Pane):
    upload_drop = Signal(list)          # local paths dropped here

    def __init__(self, fm: "FileManager"):
        super().__init__("Android", "smartphone")
        self.fm = fm
        self.ctx = fm.ctx
        self.entries: list[RemoteEntry] = []
        self.serial = ""
        self.btn_mkdir = tool_button("folder-plus", "New folder", self.new_folder)
        self.btn_rename = tool_button("rename", "Rename", self.rename)
        self.btn_delete = tool_button("trash", "Delete the selection", self.delete, role="danger")
        for b in (self.btn_mkdir, self.btn_rename, self.btn_delete):
            self.head.addWidget(b)
        self.tree.dropped.connect(self._dropped)
        self.tree.itemSelectionChanged.connect(self._update_buttons)
        self._update_buttons()

    def _make_tree(self) -> _Tree:
        return _Tree(accept_urls=True, accept_device=False, mime_for=self._mime)

    def _mime(self, items) -> QMimeData:
        md = QMimeData()
        payload = [{"path": e.path, "name": e.name, "is_dir": e.is_dir, "size": e.size}
                   for e in (it.data(0, Qt.UserRole) for it in items) if e]
        md.setData(MIME_DEVICE, json.dumps(payload).encode("utf-8"))
        return md

    def _dropped(self, md: QMimeData) -> None:
        paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
        if paths:
            self.upload_drop.emit(paths)

    def set_device(self, dev: AndroidDevice | None) -> None:
        ready = bool(dev and dev.ready)
        serial = dev.serial if ready else ""
        changed = serial != self.serial
        self.serial = serial
        self.setEnabled(ready)
        if changed:
            if self._listing:
                self._listing.cancel()
                self._listing = None
            self.folder = ""
            self.path.clear()
            self.search.clear()
            self.tree.clear()
            self.entries = []
        if ready and changed:
            self.navigate(self.ctx.settings.get("adb_remote_start_dir") or HOME)
        elif not ready:
            self._loading(False)
            self.status.setText("The device is not connected.")
        self._update_buttons()

    def navigate(self, folder: str) -> None:
        if not self.serial:
            return
        folder = (folder or HOME).rstrip("/") or "/"
        if folder != self.folder:
            self.search.clear()
        if self._listing:
            self._listing.cancel()
        self._loading(True)
        serial = self.serial

        def done(entries: list[RemoteEntry]) -> None:
            self._listing = None
            self.folder = folder
            self.path.setText(folder)
            self.entries = entries
            self._fill()
            self._loading(False)

        def failed(e: BaseException) -> None:
            self._listing = None
            self.path.setText(folder)
            self.folder = folder
            self._show_error(error_text(e))
            if isinstance(e, AdbError) and e.kind == AdbError.DEVICE_GONE:
                self.fm.page.monitor.poll()

        self._listing = run_task(self.ctx.android.files.list, serial, folder, on_done=done, on_error=failed,
                                 context=self)

    def _update_buttons(self) -> None:
        n = len(self.tree.selectedItems())
        self.btn_delete.setEnabled(n > 0)
        self.btn_rename.setEnabled(n == 1)

    def go_up(self) -> None:
        if self.folder not in ("/", ""):
            self.navigate(self.folder.rsplit("/", 1)[0] or "/")

    def go_home(self) -> None:
        self.navigate(HOME)

    def _activated(self, item) -> None:
        e: RemoteEntry = item.data(0, Qt.UserRole)
        if e.is_dir:
            self.navigate(e.link_target.rstrip("/") if e.is_link and e.link_target.startswith("/") else e.path)
        else:
            self.fm.download_entries([e], preview=is_media(e.name))

    def _menu(self, pos) -> None:
        m = QMenu(self)
        muted = theme.current().muted
        sel = self.selected_items()
        if sel:
            if len(sel) == 1 and not sel[0].is_dir and is_media(sel[0].name):
                m.addAction(icons.icon("eye", muted, 16), "Download and preview",
                            lambda: self.fm.download_entries(sel, preview=True))
            m.addAction(icons.icon("download", muted, 16), "Download to the PC folder",
                        lambda: self.fm.download_entries(sel))
            m.addAction(icons.icon("copy", muted, 16), "Copy device path",
                        lambda: _clipboard("\n".join(e.path for e in sel)))
            if len(sel) == 1:
                m.addAction(icons.icon("rename", muted, 16), "Rename…", self.rename)
            m.addAction(icons.icon("trash", theme.current().danger, 16), "Delete…", self.delete)
            m.addSeparator()
        m.addAction(icons.icon("folder-plus", muted, 16), "New folder…", self.new_folder)
        m.addAction(icons.icon("refresh", muted, 16), "Refresh", self.refresh)
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def new_folder(self) -> None:
        name, ok = QInputDialog.getText(self, "New folder", f"Folder name in {self.folder}:")
        if ok and name.strip():
            run_task(self.ctx.android.files.mkdir, self.serial, self.folder, name.strip(),
                     on_done=lambda _p: self.refresh(), on_error=lambda e: self.fm.page.toast(error_text(e), "error"),
                     context=self)

    def rename(self) -> None:
        sel = self.selected_items()
        if len(sel) != 1:
            return
        e = sel[0]
        name, ok = QInputDialog.getText(self, "Rename", "New name:", text=e.name)
        if ok and name.strip() and name.strip() != e.name:
            run_task(self.ctx.android.files.rename, self.serial, e.path, name.strip(),
                     on_done=lambda _p: self.refresh(), on_error=lambda err: self.fm.page.toast(error_text(err), "error"),
                     context=self)

    def delete(self) -> None:
        sel = self.selected_items()
        if not sel:
            return
        what = f"<b>{sel[0].name}</b>" if len(sel) == 1 else f"{len(sel)} items"
        dev = self.fm.dev
        if not confirm(self, "Delete on device", f"Permanently delete {what} from {dev.name if dev else 'the device'}?"
                       " Deleted files cannot be recovered.", "Delete", danger=True):
            return
        serial, files = self.serial, self.ctx.android.files

        def work():
            errors = []
            for e in sel:
                try:
                    files.delete(serial, e.path)
                except Exception as ex:  # noqa: BLE001 - report all, continue the batch
                    errors.append(f"{e.name}: {error_text(ex)}")
            return errors

        def done(errors) -> None:
            ok = len(sel) - len(errors)
            self.ctx.log_activity("android", f"Deleted {ok} item(s) in {self.folder} on {dev.name if dev else serial}",
                                  "warning")
            if errors:
                self.fm.page.toast(f"Deleted {ok}, failed {len(errors)}: {errors[0]}", "error")
            else:
                self.fm.page.toast(f"Deleted {ok} item(s)", "success")
            self.refresh()

        run_task(work, on_done=done, context=self)


# ============================================================================================== conflicts
class ConflictDialog(QDialog):
    REPLACE, KEEP_BOTH, SKIP = "replace", "keep", "skip"

    def __init__(self, names: list[str], where: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Files already exist")
        self.setMinimumWidth(460)
        v = QVBoxLayout(self)
        v.setContentsMargins(20, 18, 20, 16)
        v.setSpacing(10)
        v.addWidget(label(f"{len(names)} item(s) already exist in {where}", "h2"))
        shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
        v.addWidget(label(shown, "muted", wrap=True))
        self.group = QButtonGroup(self)
        self.options = {}
        for key, text in ((self.KEEP_BOTH, "Keep both — new copies get a number, e.g. “photo (1).jpg”"),
                          (self.REPLACE, "Replace the existing items"),
                          (self.SKIP, "Skip these items")):
            rb = QRadioButton(text)
            self.group.addButton(rb)
            self.options[key] = rb
            v.addWidget(rb)
        self.options[self.KEEP_BOTH].setChecked(True)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Cancel", on_click=self.reject))
        row.addWidget(button("Continue", "check", "primary", on_click=self.accept))
        v.addLayout(row)

    def choice(self) -> str:
        return next(k for k, rb in self.options.items() if rb.isChecked())


# ============================================================================================== queue view
class QueueView(QFrame):
    """The transfer queue (shared by the file manager and the Transfers page)."""

    def __init__(self, ctx, queue: TransferQueue, compact: bool = True):
        super().__init__()
        self.ctx = ctx
        self.queue = queue
        self.compact = compact
        self.setObjectName("AndroidQueue" if compact else "GlassCard")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(IconLabel("rows", "accent", 17))
        head.addWidget(label("Transfer queue", "h2"))
        self.summary = label("", "muted")
        head.addWidget(self.summary)
        head.addStretch(1)
        self.btn_pause = QCheckBox("Pause queue")
        self.btn_pause.setChecked(queue.paused)
        self.btn_pause.setToolTip("Running transfers finish; queued ones wait until you resume. "
                                  "ADB cannot pause a single transfer mid-file.")
        self.btn_pause.toggled.connect(self._pause)
        head.addWidget(self.btn_pause)
        self.job_controls = QWidget()
        controls = QHBoxLayout(self.job_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(2)
        controls.addWidget(button("Cancel", "x", "ghost", "Cancel selected transfers or all active transfers",
                                  self.cancel))
        controls.addWidget(button("Retry", "refresh", "ghost", "Retry failed or cancelled transfers", self.retry))
        controls.addWidget(button("Clear finished", "eraser", "ghost", on_click=self.clear))
        head.addWidget(self.job_controls)
        head.addWidget(button("History", "history", "ghost", on_click=self.show_history))
        head.addWidget(button("Downloads", "folder", "ghost", "Open the downloads folder", lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(default_download_dir(ctx.settings))))))
        v.addLayout(head)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "Direction", "Device", "Progress", "Status"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        hh = self.tree.header()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.Fixed)
        self.tree.setColumnWidth(2, 150)
        self.tree.setColumnWidth(3, 160 if compact else 220)
        v.addWidget(self.tree)
        self.empty = label("Drag files between panes or select files and use the transfer buttons." if compact else
                           "No transfers yet. Open a device’s Files tab to start a transfer.", "muted", wrap=True)
        v.addWidget(self.empty)
        self.items: dict[int, tuple[QTreeWidgetItem, QProgressBar]] = {}
        self.queue.changed.connect(self.update_job)
        for job in self.queue.jobs:              # jobs added before this view existed
            self.update_job(job)
        self._refresh_summary()

    def show_history(self) -> None:
        from app.ui.components.android.files_history import show_transfer_history
        show_transfer_history(self, self.ctx)

    def _pause(self, on: bool) -> None:
        self.queue.set_paused(on)
        self._refresh_summary()

    def update_job(self, job: TransferJob) -> None:
        entry = self.items.get(job.id)
        if entry is None:
            it = QTreeWidgetItem([job.name, "↑ Upload" if job.direction == "upload" else "↓ Download",
                                  job.device_name, "", ""])
            it.setData(0, Qt.UserRole, job)
            it.setToolTip(2, job.device_name)
            self.tree.addTopLevelItem(it)
            bar = QProgressBar()
            bar.setFixedHeight(8)
            bar.setTextVisible(False)
            track = QWidget()
            track_layout = QVBoxLayout(track)
            track_layout.setContentsMargins(6, 0, 6, 0)
            track_layout.addWidget(bar)
            self.tree.setItemWidget(it, 3, track)
            entry = (it, bar)
            self.items[job.id] = entry
        it, bar = entry
        frac = job.fraction
        if job.status == RUNNING and frac is None:
            bar.setRange(0, 0)
        else:
            bar.setRange(0, 1000)
            bar.setValue(int((1.0 if job.status == DONE else (frac or 0)) * 1000))
        text = {QUEUED: "Waiting" + (" (queue paused)" if self.queue.paused else ""), DONE: "Done",
                CANCELLED: job.message or "Cancelled", FAILED: job.message or "Failed"}.get(job.status, "")
        if job.status == RUNNING:
            speed = fmt_bytes(job.done / job.elapsed, "/s") if job.done and job.elapsed > 0.5 else ""
            text = (f"{fmt_bytes(job.done)} of {fmt_bytes(job.total)}" if job.total else "Transferring…") + \
                (f" · {speed}" if speed else "")
        it.setText(4, text)
        it.setToolTip(4, text)
        it.setToolTip(0, f"{job.source} → {job.target_folder}")
        color = {FAILED: theme.current().danger, CANCELLED: theme.current().warning,
                 DONE: theme.current().success}.get(job.status)
        if color:
            from PySide6.QtGui import QBrush, QColor
            it.setForeground(4, QBrush(QColor(color)))
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        active = self.queue.active_count()
        self.job_controls.setVisible(bool(self.items))
        self.empty.setVisible(not self.items)
        self.tree.setVisible(bool(self.items))
        if self.compact and self.items:
            header = self.tree.header().sizeHint().height()
            row = max(self.tree.sizeHintForRow(0), self.tree.fontMetrics().height() + 12)
            self.tree.setFixedHeight(header + min(4, len(self.items)) * row + 6)
        state = " · paused" if self.queue.paused else ""
        self.summary.setText(f"{active} active{state}" if active or self.queue.paused else
                             f"{len(self.items)} total" if self.items else "Empty")

    def _selected_jobs(self) -> list[TransferJob]:
        return [it.data(0, Qt.UserRole) for it in self.tree.selectedItems()]

    def cancel(self) -> None:
        jobs = self._selected_jobs() or [j for j in self.queue.jobs if j.status in ACTIVE]
        for j in jobs:
            self.queue.cancel(j)

    def retry(self) -> None:
        for j in self._selected_jobs() or [j for j in self.queue.jobs if j.status in (FAILED, CANCELLED)]:
            self.queue.retry(j)

    def clear(self) -> None:
        for job_id, (it, _bar) in list(self.items.items()):
            job = it.data(0, Qt.UserRole)
            if job.status not in ACTIVE:
                self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(it))
                del self.items[job_id]
        self.queue.clear_finished()
        self._refresh_summary()


# ============================================================================================== manager
class FileManager(QWidget):
    def __init__(self, page, parent: QWidget | None = None):
        super().__init__(parent)
        self.page = page
        self.ctx = page.ctx
        self.dev: AndroidDevice | None = None
        self.queue: TransferQueue = page.transfer_queue
        self._preview_jobs: set[int] = set()
        self.queue.finished.connect(self._job_finished)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 12, 0, 0)
        v.setSpacing(12)
        split = QSplitter(Qt.Horizontal)
        split.setObjectName("AndroidFileSplit")
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)
        self.local = LocalPane(str(default_download_dir(self.ctx.settings)))
        self.local.open_requested.connect(self._open_local)
        self.remote = DevicePane(self)
        self.remote.btn_preview.setToolTip("Download and preview on this PC")
        self.btn_upload = button("Upload to phone", "arrow-right", "primary", "Copy the PC selection to the device folder",
                                 self.upload_selection)
        self.btn_download = button("Download to PC", "arrow-left", None, "Copy the device selection to the PC folder",
                                   lambda: self.download_entries(self.remote.selected_items()))
        self.btn_upload.setLayoutDirection(Qt.RightToLeft)
        self.btn_download.setObjectName("DownloadToPC")
        self.local.footer.addWidget(self.btn_upload)
        self.remote.footer.insertWidget(0, self.btn_download)
        self.remote.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        split.addWidget(self.local)
        split.addWidget(self.remote)
        split.setSizes([500, 500])
        v.addWidget(split, 1)
        self.queue_view = QueueView(self.ctx, self.queue)
        v.addWidget(self.queue_view)
        self.remote.upload_drop.connect(self.upload_paths)
        self.local.download_drop.connect(self._download_dropped)

    # -- compatibility helpers -------------------------------------------------------------------------------
    @property
    def tree(self) -> QTreeWidget:
        return self.remote.tree

    @property
    def entries(self) -> list[RemoteEntry]:
        return self.remote.entries

    def active_count(self) -> int:
        return self.queue.active_count()

    def refresh_theme(self) -> None:
        for pane in (self.local, self.remote):
            for index in range(pane.tree.topLevelItemCount()):
                item = pane.tree.topLevelItem(index)
                item.setIcon(0, pane._file_icon(item.data(0, Qt.UserRole)))

    # -- device ----------------------------------------------------------------------------------------------
    def set_device(self, dev: AndroidDevice | None) -> None:
        was = self.dev
        self.dev = dev
        self.remote.set_device(dev)
        ready = bool(dev and dev.ready)
        self.btn_upload.setEnabled(ready)
        self.btn_download.setEnabled(ready)
        if was and was.ready and not ready:
            self.queue.device_gone(was.serial)

    # -- transfers -------------------------------------------------------------------------------------------
    def upload_selection(self) -> None:
        sel = [e.path for e in self.local.selected_items() if self.local.folder]
        if not sel:
            self.page.toast("Select files or folders in the PC pane first.", "info")
            return
        self.upload_paths(sel)

    def upload_paths(self, paths: list[str]) -> None:
        if not paths or not (self.dev and self.dev.ready):
            return
        folder = self.remote.folder or HOME
        existing = {e.name for e in self.remote.entries}
        plan = self._resolve([(p, Path(p).name) for p in paths], existing, folder)
        if plan is None:
            return
        for src, name in plan:
            self.queue.add(TransferJob("upload", self.dev.serial, self.dev.name, src, folder,
                                       None if name == Path(src).name else name))

    def _download_dropped(self, items: list[dict]) -> None:
        entries = [RemoteEntry(name=i["name"], path=i["path"], is_dir=bool(i["is_dir"]), size=i.get("size"))
                   for i in items]
        self.download_entries(entries)

    def _open_local(self, path: str) -> None:
        if is_media(path):
            MediaPreview(Path(path), self).show()
            return
        if file_open.is_executable(path) and not confirm(
                self, "Run this program?", "Opening this program or script will run it on your PC.",
                "Run", danger=True, detail=path):
            return
        if not file_open.open_with_default_app(path):
            self.page.toast(f"Could not open {Path(path).name} in the default app.", "warning")

    def download_entries(self, entries: list[RemoteEntry], *, preview: bool = False) -> None:
        if not entries or not (self.dev and self.dev.ready):
            return
        folder = self.local.folder or str(default_download_dir(self.ctx.settings))
        from app.android.adb import safe_local_name
        try:
            existing = {p.name for p in Path(folder).iterdir()}
        except OSError:
            existing = set()
        plan = self._resolve([(e.path, safe_local_name(e.name)) for e in entries], existing, folder)
        if plan is None:
            return
        for src, name in plan:
            base = safe_local_name(src.rstrip("/").rsplit("/", 1)[-1])
            job = TransferJob("download", self.dev.serial, self.dev.name, src, folder,
                              None if name == base else name)
            if preview and is_media(name):
                self._preview_jobs.add(job.id)
                self.page.toast("Downloading to this PC. The preview will open when the transfer finishes.", "info")
            self.queue.add(job)

    def _resolve(self, items: list[tuple[str, str]], existing: set[str], where: str) -> list[tuple[str, str]] | None:
        """Apply the conflict choice. Returns [(source, target name)] or None if cancelled."""
        clashes = [name for _src, name in items if name in existing]
        choice = ConflictDialog.REPLACE
        if clashes and self.ctx.settings.get("adb_confirm_overwrite"):
            dlg = ConflictDialog(clashes, where, self)
            if dlg.exec() != QDialog.Accepted:
                return None
            choice = dlg.choice()
        taken = set(existing)
        out = []
        for src, name in items:
            if name in existing:
                if choice == ConflictDialog.SKIP:
                    continue
                if choice == ConflictDialog.KEEP_BOTH:
                    name = unique_name(name, taken)
            taken.add(name)
            out.append((src, name))
        return out

    def _job_finished(self, job: TransferJob) -> None:
        if job.id in self._preview_jobs:
            self._preview_jobs.discard(job.id)
            if job.status == DONE and is_media(job.result) and Path(job.result).is_file():
                self._open_local(job.result)
        if job.status == DONE:
            if job.direction == "upload" and self.dev and job.serial == self.dev.serial \
                    and job.target_folder.rstrip("/") == (self.remote.folder or "").rstrip("/"):
                self.remote.refresh()
            elif job.direction == "download" and Path(job.target_folder) == Path(self.local.folder or "."):
                self.local.refresh()

    def show_history(self) -> None:
        self.queue_view.show_history()

    def shutdown(self) -> None:
        pass                      # the queue belongs to the Remote Devices page (shut down there)


def _clipboard(text: str) -> None:
    from PySide6.QtWidgets import QApplication
    QApplication.clipboard().setText(text)
