"""Explorer-style "Large icons" view, grouped by date modified.

Groups follow File Explorer: Today, Yesterday, Earlier this week, Last week, Earlier this month,
Last month, Earlier this year, A long time ago (newest first). Pictures get real thumbnails, loaded
on a worker thread; everything else uses the Windows shell icon. Hidden/system files are skipped,
like Explorer's default.
"""
from __future__ import annotations

import math
import os
import stat
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QFileInfo, QFileSystemWatcher, QMimeData, QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QIcon, QImage, QImageReader, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFileIconProvider, QFrame, QListView, QListWidget,
                               QListWidgetItem, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget)

GROUP_ORDER = ["Today", "Yesterday", "Earlier this week", "Last week", "Earlier this month", "Last month",
               "Earlier this year", "A long time ago"]
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".ico", ".tif", ".tiff"}
ICON_SIZE = 72
GRID = QSize(112, 128)
MAX_THUMBNAILS = 400
MAX_THUMB_BYTES = 40 * 1024 * 1024
PATH_ROLE = Qt.UserRole + 11


@dataclass
class Entry:
    name: str
    path: str
    is_dir: bool
    size: int
    mtime: float


def date_group(mtime: float, today: date | None = None) -> str:
    """Explorer's "Date modified" group for a timestamp."""
    today = today or date.today()
    d = datetime.fromtimestamp(mtime).date()
    if d >= today:
        return "Today"
    if d == today - timedelta(days=1):
        return "Yesterday"
    week_start = today - timedelta(days=today.weekday())          # Monday
    if d >= week_start:
        return "Earlier this week"
    if d >= week_start - timedelta(days=7):
        return "Last week"
    month_start = today.replace(day=1)
    if d >= month_start:
        return "Earlier this month"
    prev_month_start = (month_start - timedelta(days=1)).replace(day=1)
    if d >= prev_month_start:
        return "Last month"
    if d.year == today.year:
        return "Earlier this year"
    return "A long time ago"


def scan(directory: str) -> list[Entry]:
    """Visible entries of ``directory`` (hidden and system files skipped)."""
    out: list[Entry] = []
    try:
        it = os.scandir(directory)
    except OSError:
        return out
    with it:
        for de in it:
            try:
                st = de.stat()
            except OSError:
                continue
            attrs = getattr(st, "st_file_attributes", 0)
            if attrs & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM):
                continue
            is_dir = de.is_dir()
            out.append(Entry(de.name, de.path, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
    return out


def group_entries(entries: list[Entry], today: date | None = None) -> list[tuple[str, list[Entry]]]:
    groups: dict[str, list[Entry]] = {}
    for e in entries:
        groups.setdefault(date_group(e.mtime, today), []).append(e)
    return [(g, sorted(groups[g], key=lambda e: e.mtime, reverse=True)) for g in GROUP_ORDER if g in groups]


def load_thumbnail(path: str, size: int = 128) -> QImage | None:
    try:
        if os.path.getsize(path) > MAX_THUMB_BYTES:
            return None
    except OSError:
        return None
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    s = reader.size()
    if s.isValid() and (s.width() > size or s.height() > size):
        reader.setScaledSize(s.scaled(size, size, Qt.KeepAspectRatio))
    img = reader.read()
    return None if img.isNull() else img


def _fmt_size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
        n /= 1024
    return ""


class _Grid(QListWidget):
    """One group's tiles. It never scrolls itself; the outer scroll area does."""

    pressed_plain = Signal(object)

    def __init__(self, remote_mime: str, view: "GroupedIconView"):
        super().__init__()
        self._remote_mime = remote_mime
        self._view = view
        self.setObjectName("IconGrid")
        self.setViewMode(QListView.IconMode)
        self.setResizeMode(QListView.Adjust)
        self.setMovement(QListView.Static)
        self.setFlow(QListView.LeftToRight)
        self.setWrapping(True)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.ElideRight)
        self.setUniformItemSizes(True)
        self.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.setGridSize(GRID)
        self.setSpacing(4)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setContextMenuPolicy(Qt.CustomContextMenu)

    def fit(self, width: int) -> None:
        per_row = max(1, (width - 8) // GRID.width())
        rows = math.ceil(self.count() / per_row) if self.count() else 0
        self.setFixedHeight(rows * GRID.height() + 10)

    def wheelEvent(self, e) -> None:            # let the outer area scroll
        e.ignore()

    def mousePressEvent(self, e) -> None:
        if not (e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)):
            self.pressed_plain.emit(self)
        super().mousePressEvent(e)

    # drag local files out (to the remote pane = upload)
    def mimeTypes(self) -> list[str]:
        return ["text/uri-list"]

    def mimeData(self, items) -> QMimeData:
        md = QMimeData()
        md.setUrls([QUrl.fromLocalFile(i.data(PATH_ROLE)) for i in items if i.data(PATH_ROLE)])
        return md

    # drop remote entries in (= download)
    def dragEnterEvent(self, e) -> None:
        e.acceptProposedAction() if e.mimeData().hasFormat(self._remote_mime) else e.ignore()

    def dragMoveEvent(self, e) -> None:
        e.acceptProposedAction() if e.mimeData().hasFormat(self._remote_mime) else e.ignore()

    def dropEvent(self, e) -> None:
        if not e.mimeData().hasFormat(self._remote_mime):
            e.ignore()
            return
        it = self.itemAt(e.position().toPoint())
        target = it.data(PATH_ROLE) if it is not None and Path(it.data(PATH_ROLE)).is_dir() else ""
        self._view.handle_remote_drop(bytes(e.mimeData().data(self._remote_mime)), target)
        e.acceptProposedAction()


class GroupedIconView(QScrollArea):
    activated = Signal(str)                 # path double-clicked
    context_requested = Signal(QPoint)      # global position
    remote_dropped = Signal(list, str)      # remote entries, local target folder ("" = current folder)
    selection_changed = Signal()

    def __init__(self, remote_mime: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("IconView")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._remote_mime = remote_mime
        self._icons = QFileIconProvider()
        self._body = QWidget()
        self._body.setObjectName("ScrollContent")
        self._lay = QVBoxLayout(self._body)
        self._lay.setContentsMargins(6, 4, 6, 12)
        self._lay.setSpacing(2)
        self._lay.addStretch(1)
        self.setWidget(self._body)
        self._grids: list[_Grid] = []
        self._items: dict[str, QListWidgetItem] = {}
        self.directory = ""
        self.filter_text = ""                   # case-insensitive "name contains" filter
        self._thumb_task = None
        self._collapsed: set[str] = set()
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(lambda _d: self._reload_timer.start())
        self._reload_timer = QTimer(self, singleShot=True, interval=400, timeout=self.reload)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda p: self._context(self.viewport().mapToGlobal(p), None))

    # -- loading ----------------------------------------------------------------------------------
    def load(self, directory: str, drives: list[dict] | None = None) -> None:
        if self._watcher.directories():
            self._watcher.removePaths(self._watcher.directories())
        self.directory = directory
        if directory:
            self._watcher.addPath(directory)
            entries = scan(directory)
            if self.filter_text:
                entries = [e for e in entries if self.filter_text in e.name.lower()]
            groups = [(g, [(e, None) for e in items]) for g, items in group_entries(entries)]
        else:   # This PC: drives
            groups = [("Devices and drives", [(Entry(d["text"], d["root"], True, 0, 0), d) for d in (drives or [])])]
        self._rebuild(groups)
        self.verticalScrollBar().setValue(0)

    def set_filter(self, text: str) -> None:
        text = text.strip().lower()
        if text != self.filter_text:
            self.filter_text = text
            self.reload()

    def visible_paths(self) -> list[str]:
        return list(self._items)

    def reload(self) -> None:
        if self.directory:
            keep = set(self.selected_paths())
            pos = self.verticalScrollBar().value()
            self.load(self.directory)
            for p in keep:
                if p in self._items:
                    self._items[p].setSelected(True)
            self.verticalScrollBar().setValue(pos)

    def _rebuild(self, groups) -> None:
        if self._thumb_task is not None:
            self._thumb_task.cancel()
            self._thumb_task = None
        while self._lay.count() > 1:
            w = self._lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._grids.clear()
        self._items.clear()
        images: list[str] = []
        for title, entries in groups:
            header = QToolButton()
            header.setObjectName("IconGroupHeader")
            header.setCheckable(True)
            header.setChecked(title not in self._collapsed)
            header.setText(f"  {title}")
            header.setArrowType(Qt.DownArrow if header.isChecked() else Qt.RightArrow)
            header.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            header.setCursor(Qt.PointingHandCursor)
            header.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)   # full-width divider
            grid = _Grid(self._remote_mime, self)
            grid.itemDoubleClicked.connect(lambda it: self.activated.emit(it.data(PATH_ROLE)))
            grid.customContextMenuRequested.connect(lambda p, g=grid: self._context(g.viewport().mapToGlobal(p), g))
            grid.pressed_plain.connect(self._clear_others)
            grid.itemSelectionChanged.connect(self.selection_changed.emit)
            header.toggled.connect(lambda on, g=grid, h=header, t=title: self._toggle(on, g, h, t))
            for e, drive in entries:
                icon = self._icons.icon(QFileInfo(e.path))
                it = QListWidgetItem(icon, e.name)
                it.setData(PATH_ROLE, e.path)
                it.setSizeHint(GRID)
                if drive is not None:
                    free = drive.get("free")
                    it.setToolTip(f"{e.name}\n{free / 1024 ** 3:,.0f} GB free" if free else e.name)
                else:
                    modified = datetime.fromtimestamp(e.mtime).strftime("%Y-%m-%d %H:%M")
                    it.setToolTip(f"{e.name}\nModified: {modified}" + ("" if e.is_dir else f"\nSize: {_fmt_size(e.size)}"))
                    if not e.is_dir and Path(e.name).suffix.lower() in IMAGE_EXTENSIONS:
                        images.append(e.path)
                grid.addItem(it)
                self._items[e.path] = it
            grid.setVisible(header.isChecked())
            self._lay.insertWidget(self._lay.count() - 1, header)
            self._lay.insertWidget(self._lay.count() - 1, grid)
            self._grids.append(grid)
        self._fit()
        if images:
            self._load_thumbnails(images[:MAX_THUMBNAILS])

    def _load_thumbnails(self, paths: list[str]) -> None:
        from app.workers.tasks import run_task

        def work(cancel_event, progress):
            for p in paths:
                if cancel_event.is_set():
                    return
                img = load_thumbnail(p)
                if img is not None:
                    progress((p, img))

        def apply(item):
            path, img = item
            it = self._items.get(path)
            if it is not None:
                it.setIcon(QIcon(QPixmap.fromImage(img)))

        self._thumb_task = run_task(work, on_progress=apply, context=self)

    # -- layout / selection -------------------------------------------------------------------------
    def _toggle(self, on: bool, grid: _Grid, header: QToolButton, title: str) -> None:
        grid.setVisible(on)
        header.setArrowType(Qt.DownArrow if on else Qt.RightArrow)
        (self._collapsed.discard if on else self._collapsed.add)(title)

    def _fit(self) -> None:
        w = self.viewport().width() - 12
        for g in self._grids:
            g.fit(w)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def _clear_others(self, keep: _Grid) -> None:
        for g in self._grids:
            if g is not keep:
                g.clearSelection()

    def select_all(self, on: bool = True) -> None:
        for g in self._grids:
            if on:
                g.selectAll()
            else:
                g.clearSelection()

    def invert_selection(self) -> None:
        for g in self._grids:
            for i in range(g.count()):
                it = g.item(i)
                if not it.isHidden():
                    it.setSelected(not it.isSelected())

    def selected_paths(self) -> list[str]:
        return [it.data(PATH_ROLE) for g in self._grids for it in g.selectedItems()]

    def _context(self, global_pos: QPoint, grid: _Grid | None) -> None:
        if grid is not None:
            it = grid.itemAt(grid.viewport().mapFromGlobal(global_pos))
            if it is not None and not it.isSelected():
                self._clear_others(grid)
                grid.clearSelection()
                it.setSelected(True)
            elif it is None:
                for g in self._grids:
                    g.clearSelection()
        self.context_requested.emit(global_pos)

    def handle_remote_drop(self, raw: bytes, target: str) -> None:
        import json
        try:
            entries = json.loads(raw.decode())
        except ValueError:
            return
        if isinstance(entries, list):
            self.remote_dropped.emit(entries, target)
