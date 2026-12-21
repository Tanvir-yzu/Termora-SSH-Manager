"""Dual-pane SFTP file manager (local Windows <-> remote via OpenSSH sftp.exe)."""
from __future__ import annotations

import json
import logging
import os
import posixpath
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QDir,
    QFileInfo,
    QItemSelection,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QActionGroup,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileIconProvider,
    QFileSystemModel,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTableView,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from app.core.errors import ValidationError
from app.models.models import RemoteEntry, Server
from app.services.sftp_service import (
    TransferJob,
    download_target,
    remote_join,
    safe_local_name,
    unsafe_local_name,
)
from app.ui.components import icons
from app.ui.components.dashboard_widgets import Chip
from app.ui.components.explorer import BreadcrumbBar, CommandBar, FolderTabs
from app.ui.components.sftp_widgets import ConnectionArt, FileColumns
from app.ui.components.widgets import (
    Card,
    ShortLabel,
    Spinner,
    StatusDot,
    button,
    confirm,
    error_text,
    fmt_bytes,
    label,
    set_icon,
    show_error,
    tool_button,
)
from app.ui.dialogs.misc_dialogs import ChmodDialog, ask_text
from app.ui.flows import ensure_host_trusted
from app.ui.pages.base import Page
from app.ui.themes import theme
from app.workers.tasks import run_task

log = logging.getLogger(__name__)
REMOTE_MIME = "application/x-openssh-manager-remote"
# Windows clipboard flag Explorer uses to tell "cut" (2 = move) from "copy" (1)
DROP_EFFECT = 'application/x-qt-windows-mime;value="Preferred DropEffect"'


def unique_name(folder: Path, name: str, copy: bool = False) -> Path:
    """A free name in ``folder``: "a - Copy.txt" / "a (2).txt" like Explorer. Never an existing path."""
    p = Path(name)
    stem, suffix = (p.stem, p.suffix) if not (folder / name).is_dir() else (name, "")
    base = f"{stem} - Copy" if copy else stem
    candidate = folder / f"{base}{suffix}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{base} ({n}){suffix}"
        n += 1
    return candidate


def _same(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def _valid_name(name: str) -> None:
    if not name or name in (".", "..") or "/" in name or "\\" in name or any(ord(c) < 32 for c in name):
        raise ValidationError("Enter a valid name (no slashes or control characters).")


# =============================================================================== remote model
THIS_PC = "This PC"


# safe_local_name now lives in sftp_service (shared with the folder-download check); re-exported here.
_DRIVE_TYPES = {2: "USB Drive", 3: "Local Disk", 4: "Network Drive", 5: "CD Drive", 6: "RAM Disk"}


def _drive_type(root: str) -> str:
    try:
        import ctypes
        return _DRIVE_TYPES.get(ctypes.windll.kernel32.GetDriveTypeW(root.replace("/", "\\")), "Drive")
    except Exception:  # noqa: BLE001 - non-Windows or no access
        return "Drive"


def list_drives() -> list[dict]:
    """Mounted drives like Explorer shows them: 'Local Disk (C:)', 'Program (D:)'."""
    from PySide6.QtCore import QStorageInfo
    out = []
    for v in QStorageInfo.mountedVolumes():
        root = v.rootPath()
        if not root or not v.isValid():
            continue
        letter = root.rstrip("/\\")
        label = v.name() or _drive_type(root)
        text = f"{label} ({letter})" if len(letter) == 2 and letter.endswith(":") else (label or root)
        out.append({"root": root, "text": text, "ready": v.isReady(),
                    "free": v.bytesAvailable() if v.isReady() else None,
                    "total": v.bytesTotal() if v.isReady() else None})
    return sorted(out, key=lambda d: d["root"].upper())


def _gb(n: int | None) -> str:
    return f"{n / 1024 ** 3:,.0f} GB" if n else "?"


class QuickAccessList(QListWidget):
    """Explorer-style navigation: Quick access folders, Termora pins and drives."""

    navigate = Signal(str)
    unpin_requested = Signal(str)

    PATH_ROLE = Qt.UserRole + 1
    KIND_ROLE = Qt.UserRole + 2

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QFileIconProvider
        self.setObjectName("QuickAccess")
        self._icons = QFileIconProvider()
        self.setUniformItemSizes(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.ElideRight)
        self.itemClicked.connect(self._clicked)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def _section(self, title: str) -> None:
        it = QListWidgetItem(title.upper())
        it.setFlags(Qt.NoItemFlags)
        it.setData(self.KIND_ROLE, "section")
        font = it.font()
        font.setPointSizeF(max(7.5, font.pointSizeF() - 1.5))
        font.setBold(True)
        it.setFont(font)
        self.addItem(it)

    def _entry(self, text: str, path: str, kind: str) -> None:
        from PySide6.QtCore import QFileInfo
        it = QListWidgetItem(self._icons.icon(QFileInfo(path)), text)
        it.setData(self.PATH_ROLE, path)
        it.setData(self.KIND_ROLE, kind)
        it.setToolTip(path)
        self.addItem(it)

    def fill(self, quick: list[tuple[str, str]], pins: list[tuple[str, str]], drives: list[dict]) -> None:
        self.clear()
        self._section("Quick access")
        for name, path in quick:
            self._entry(name, path, "quick")
        if pins:
            self._section("Pinned in Termora")
            for name, path in pins:
                self._entry(f"📌 {name}", path, "pin")
        self._section("This PC")
        for d in drives:
            self._entry(d["text"], d["root"], "drive")

    def select_path(self, path: str) -> None:
        """Highlight the entry for the current folder (exact match only)."""
        norm = str(Path(path)).lower().rstrip("\\/") if path else ""
        self.blockSignals(True)
        self.clearSelection()
        for i in range(self.count()):
            p = self.item(i).data(self.PATH_ROLE)
            if p and str(Path(p)).lower().rstrip("\\/") == norm:
                self.setCurrentRow(i)
                break
        self.blockSignals(False)

    def _clicked(self, it: QListWidgetItem) -> None:
        path = it.data(self.PATH_ROLE)
        if path:
            self.navigate.emit(path)

    def _menu(self, pos) -> None:
        it = self.itemAt(pos)
        if it is None or not it.data(self.PATH_ROLE):
            return
        path = it.data(self.PATH_ROLE)
        m = QMenu(self)
        m.addAction("Open", lambda: self.navigate.emit(path))
        from app.core import file_open
        m.addAction("Show in Explorer", lambda: file_open.show_in_explorer(path))
        if it.data(self.KIND_ROLE) == "pin":
            m.addSeparator()
            m.addAction("Unpin from Termora", lambda: self.unpin_requested.emit(path))
        m.exec(self.viewport().mapToGlobal(pos))


class RemoteModel(QAbstractTableModel):
    HEAD = ("Name", "Size", "Modified", "Permissions", "Owner")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries: list[RemoteEntry] = []

    def set_entries(self, entries: list[RemoteEntry]) -> None:
        self.beginResetModel()
        self.entries = entries
        self.endResetModel()

    def rowCount(self, parent=None) -> int:
        return 0 if parent is not None and parent.isValid() else len(self.entries)

    def columnCount(self, parent=None) -> int:
        return len(self.HEAD)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.HEAD[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        e = self.entries[index.row()]
        c = index.column()
        if role == Qt.DisplayRole:
            return [e.name, "" if e.is_dir else fmt_bytes(e.size), e.modified, e.permissions,
                    f"{e.owner}:{e.group}"][c]
        if role == Qt.DecorationRole and c == 0:
            if e.is_dir:
                return icons.icon("folder", theme.current().accent, 16)
            return icons.icon("link" if e.is_link else "file", theme.current().muted, 16)
        if role == Qt.UserRole:  # sort key
            return [(not e.is_dir, e.name.lower()), (not e.is_dir, e.size), (not e.is_dir, e.modified),
                    e.permissions, e.owner][c]
        if role == Qt.ToolTipRole and c == 0:
            return e.path
        return None

    def flags(self, index):
        f = super().flags(index)
        if index.isValid():
            f |= Qt.ItemIsDragEnabled
        return f | Qt.ItemIsDropEnabled

    def mimeTypes(self):
        return [REMOTE_MIME]

    def mimeData(self, indexes):
        rows = sorted({i.row() for i in indexes})
        payload = [{"name": self.entries[r].name, "path": self.entries[r].path, "is_dir": self.entries[r].is_dir,
                    "size": self.entries[r].size} for r in rows]
        md = QMimeData()
        md.setData(REMOTE_MIME, json.dumps(payload).encode())
        return md

    def supportedDragActions(self):
        return Qt.CopyAction

    def supportedDropActions(self):
        return Qt.CopyAction


class _SortProxy(QSortFilterProxyModel):
    def lessThan(self, a, b):
        return self.sourceModel().data(a, Qt.UserRole) < self.sourceModel().data(b, Qt.UserRole)

    def filterAcceptsRow(self, row, parent):
        name = self.sourceModel().entries[row].name
        if self.filter_text and self.filter_text not in name.lower():
            return False
        return self.show_hidden or not name.startswith(".")

    show_hidden = False
    filter_text = ""


class RemoteView(QTableView):
    files_dropped = Signal(list, str)  # local paths, target remote dir (or "" for current)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        if not e.mimeData().hasUrls():
            e.ignore()
            return
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        target = ""
        idx = self.indexAt(e.position().toPoint())
        if idx.isValid():
            src = self.model().mapToSource(idx)
            entry = self.model().sourceModel().entries[src.row()]
            if entry.is_dir:
                target = entry.path
        if paths:
            self.files_dropped.emit(paths, target)
        e.acceptProposedAction()


class LocalView(QTreeView):
    remote_dropped = Signal(list, str)  # remote entries (dicts), local target dir

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.CopyAction)

    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat(REMOTE_MIME):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        if e.mimeData().hasFormat(REMOTE_MIME):
            e.acceptProposedAction()
        else:
            e.ignore()

    def dropEvent(self, e):
        if not e.mimeData().hasFormat(REMOTE_MIME):
            e.ignore()
            return
        entries = json.loads(bytes(e.mimeData().data(REMOTE_MIME)).decode())
        target = ""
        idx = self.indexAt(e.position().toPoint())
        if idx.isValid() and self.model().isDir(idx):
            target = self.model().filePath(idx)
        self.remote_dropped.emit(entries, target)
        e.acceptProposedAction()


# =============================================================================== transfer row
class TransferRow(QFrame):
    def __init__(self, job: TransferJob, on_cancel):
        super().__init__()
        self.job = job
        self.setObjectName("TransferJob")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 8, 7)
        lay.setSpacing(10)
        upload = job.direction == "upload"
        glyph = Chip(job.direction, "accent" if upload else "cyan", 34, 17)
        glyph.setToolTip("Upload" if upload else "Download")
        lay.addWidget(glyph)
        col = QVBoxLayout()
        col.setSpacing(4)
        self.title = ShortLabel(job.name, "h3")
        self.sub = ShortLabel("Queued")
        self.sub.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top = QHBoxLayout()
        top.setSpacing(14)
        top.addWidget(self.title, 3)
        top.addWidget(self.sub, 2)
        if job.size:
            top.addWidget(label(fmt_bytes(job.size), "muted"))
        col.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        col.addWidget(self.bar)
        lay.addLayout(col, 1)
        self.cancel = tool_button("x", "Cancel transfer", lambda: on_cancel(job))
        lay.addWidget(self.cancel)

    def refresh(self) -> None:
        j = self.job
        self.bar.setValue(j.percent)
        if j.status == "running":
            cur = f" · {j.current_file}" if j.current_file and j.current_file != j.name else ""
            self.sub.setText(f"{'Uploading' if j.direction == 'upload' else 'Downloading'}{cur} · {j.percent}%")
        elif j.status == "done":
            self.sub.setText("Completed")
            self.bar.setProperty("level", "ok")
            self.bar.style().polish(self.bar)
        elif j.status in ("failed", "cancelled"):
            self.sub.setText("Cancelled" if j.status == "cancelled" else f"Failed: {j.message}")
            self.sub.setToolTip(j.message)
            self.bar.setProperty("level", "crit")
            self.bar.style().polish(self.bar)
        self.cancel.setVisible(j.status in ("queued", "running"))


# =============================================================================== page
class SftpPage(Page):
    key = "sftp"
    title = "SFTP File Manager"
    MAX_PARALLEL = 2

    def __init__(self, shell):
        super().__init__(shell)
        self.root.setContentsMargins(22, 18, 22, 16)
        self.root.setSpacing(14)
        self.server: Server | None = None
        self.remote_path = ""
        self.remote_home = "/"
        self.jobs: list[TransferJob] = []
        self.rows: dict[int, TransferRow] = {}
        self._job_seq = 0
        self._running = 0
        self._list_handle = None
        self._connecting = False
        from app.core.edit_sync import EditSync
        self.edits = EditSync(self)                     # opened remote files, uploaded back on save
        self.edits.changed.connect(self._edit_saved)
        self.edits.files_changed.connect(self._sync_edits_button)
        self._edit_jobs: dict[int, tuple] = {}
        self._clip: dict | None = None                  # what Cut/Copy put on the clipboard (local paths or remote entries)
        self._remote_cache: dict[str, list[RemoteEntry]] = {}   # folders listed this session (breadcrumb menus)
        self._folder_icons = QFileIconProvider()
        self._build()
        QGuiApplication.clipboard().dataChanged.connect(self._update_commands)
        self.ctx.bus.servers_changed.connect(self._fill_servers)
        self.ctx.bus.open_sftp.connect(self.open_server)
        self._fill_servers()
        self._set_connected(False)

    # ------------------------------------------------------------------- build
    def _build(self) -> None:
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(Chip("folder", "accent", 44, 23))
        title = label("SFTP File Manager")
        title.setObjectName("PageTitle")
        header.addWidget(title)
        self.remote_dot = StatusDot("disconnected", 9)
        header.addWidget(self.remote_dot)
        self.connection_state = label("Disconnected", "muted")
        header.addWidget(self.connection_state)
        header.addStretch(1)
        self.server_combo = QComboBox()
        self.server_combo.setObjectName("SftpServer")
        self.server_combo.setAccessibleName("SFTP server")
        self.server_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.server_combo.setMinimumWidth(210)
        self.server_combo.setMaximumWidth(358)
        self.server_combo.currentIndexChanged.connect(self._sync_target)
        header.addWidget(self.server_combo, 3)
        self.btn_connect = button("Connect", "plug", "primary", on_click=self._toggle_connect)
        self.btn_add = button("Add server", "plus", "primary",
                              on_click=lambda: self.shell.pages["servers"].add_server())
        header.addWidget(self.btn_connect)
        header.addWidget(self.btn_add)
        self.root.addLayout(header)
        split = QSplitter(Qt.Horizontal)
        split.setHandleWidth(12)
        split.setChildrenCollapsible(False)
        self.local_pane = self._build_local()
        split.addWidget(self.local_pane)
        self.remote_pane = self._build_remote()
        split.addWidget(self.remote_pane)
        split.setSizes([1, 1])
        self.main_split = split
        self.set_remote_visible(bool(self.ctx.settings.get("sftp_remote_visible", True)), save=False)
        self.vsplit = QSplitter(Qt.Vertical)
        self.vsplit.setHandleWidth(12)
        self.vsplit.setChildrenCollapsible(False)
        self.vsplit.addWidget(split)
        self.queue = self._build_transfers()
        self.vsplit.addWidget(self.queue)
        self.vsplit.setStretchFactor(0, 1)
        self.vsplit.setStretchFactor(1, 0)
        self.root.addWidget(self.vsplit, 1)
        self._update_summary()

    # -- Explorer-style pane chrome ----------------------------------------------------------------------
    def _pane_frame(self, icon_name: str, title: str):
        """Shared folder tabs, navigation and file area."""
        pane = QFrame()
        pane.setObjectName("ExplorerPane")
        pane.setMinimumWidth(374)
        v = QVBoxLayout(pane)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        tabrow = QHBoxLayout()
        tabrow.setContentsMargins(12, 11, 10, 9)
        tabrow.setSpacing(6)
        tag = Chip(icon_name, "accent" if icon_name == "monitor" else "cyan", 32, 17)
        tag.setToolTip(title)
        tabrow.addWidget(tag, 0, Qt.AlignVCenter)
        name = label(title)
        name.setObjectName("PaneTitle")
        tabrow.addWidget(name, 0, Qt.AlignVCenter)
        v.addLayout(tabrow)
        chrome = QFrame()
        chrome.setObjectName("ExplorerChrome")
        cv = QVBoxLayout(chrome)
        cv.setContentsMargins(10, 7, 10, 6)
        cv.setSpacing(6)
        v.addWidget(chrome)
        body = QVBoxLayout()
        body.setContentsMargins(10, 8, 10, 10)
        body.setSpacing(8)
        v.addLayout(body, 1)
        return pane, tabrow, cv, body

    def _nav_row(self, actions, crumbs: BreadcrumbBar, search: QLineEdit) -> tuple[QHBoxLayout, list[QToolButton]]:
        row = QHBoxLayout()
        row.setSpacing(1)
        buttons = []
        for icon_name, tip, fn in actions:
            b = QToolButton()
            b.setObjectName("NavButton")
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            set_icon(b, icon_name, "muted", 16)
            b.clicked.connect(lambda _=False, f=fn: f())
            row.addWidget(b)
            buttons.append(b)
        row.addSpacing(2)
        row.addWidget(crumbs, 2)
        row.addSpacing(4)
        search.setMinimumWidth(98)
        search.setMaximumWidth(190)
        search.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        row.addWidget(search, 1)
        return row, buttons

    def _shortcuts(self, pane: QWidget, table: list[tuple[str, object]]) -> None:
        for keys, fn in table:
            for k in keys.split("|"):
                sc = QShortcut(QKeySequence(k), pane)
                sc.setContext(Qt.WidgetWithChildrenShortcut)
                sc.activated.connect(fn)

    def _build_local(self) -> QWidget:
        pane, tabrow, chrome, body = self._pane_frame("monitor", "Local")
        self.local_tabs = FolderTabs(self.local_cd, self._local_title, "folder", lambda: str(Path.home()))
        self.local_tabs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.local_tabs.changed.connect(self._local_tabs_changed)
        tabrow.addWidget(self.local_tabs, 1)
        self.btn_cmd = self._terminal_button()
        self.btn_cmd.setObjectName("FolderTerminal")
        tabrow.addWidget(self.btn_cmd, 0, Qt.AlignVCenter)
        self.btn_remote = tool_button("server", "Show or hide the Remote pane", self.toggle_remote)
        self.btn_remote.setCheckable(True)
        tabrow.addWidget(self.btn_remote, 0, Qt.AlignVCenter)
        # address row: Back / Forward / Up / Refresh, breadcrumb, search
        self.local_crumbs = BreadcrumbBar("monitor", self._local_children)
        self.local_crumbs.navigate.connect(self.local_cd)
        self.local_crumbs.submitted.connect(lambda text: self.local_cd(text or self.local_dir or THIS_PC))
        self.local_path = self.local_crumbs.edit          # the typed-path box (Ctrl+L)
        self.local_search = self._search_box("Search")
        self.local_search.setToolTip("Filter this folder as you type  ·  Enter searches all subfolders too")
        self.local_search.textChanged.connect(self._local_filter_changed)
        self.local_search.returnPressed.connect(self.deep_search)
        row, self.local_nav = self._nav_row([
            ("arrow-left", "Back (Alt+Left)", self.local_tabs.back),
            ("arrow-right", "Forward (Alt+Right)", self.local_tabs.forward),
            ("arrow-up", "Up to the parent folder (Alt+Up)", self.local_up),
            ("refresh", "Refresh (F5)", self.local_refresh)], self.local_crumbs, self.local_search)
        chrome.addLayout(row)
        # command bar
        cb = CommandBar()
        new_menu = QMenu(self)
        new_menu.addAction(icons.icon("folder-plus"), "Folder\tCtrl+Shift+N", self.local_mkdir)
        new_menu.addAction(icons.icon("file"), "Text document", self.local_new_file)
        self.lc_new = cb.add("plus", "Create a new item", text="New", menu=new_menu)
        cb.separator()
        self.lc_cut = cb.add("cut", "Cut (Ctrl+X)", lambda: self.clip_set("local", "cut"))
        self.lc_copy = cb.add("copy", "Copy (Ctrl+C)", lambda: self.clip_set("local", "copy"))
        self.lc_paste = cb.add("paste", "Paste (Ctrl+V)", self.local_paste)
        self.lc_rename = cb.add("rename", "Rename (F2)", self._local_rename_selected)
        self.lc_share = cb.add("share", "Share on my network (phone, tablet…)", self._local_share_selected)
        self.lc_delete = cb.add("trash", "Delete (Del): move to the Recycle Bin", self._local_delete_selected)
        cb.separator()
        self.local_sort_menu = QMenu(self)
        self.local_sort_menu.aboutToShow.connect(lambda: self._fill_sort_menu(
            self.local_sort_menu, self.local_view, self.local_view.header(),
            [(0, "Name"), (1, "Size"), (2, "Type"), (3, "Date modified")]))
        self.lc_sort = cb.add("sort", "Sort the items", text="Sort", menu=self.local_sort_menu)
        self.local_view_menu = QMenu(self)
        self.local_view_menu.aboutToShow.connect(self._fill_local_view_menu)
        self.btn_view = cb.add("list", "Layout and view options", text="View", menu=self.local_view_menu)
        self.local_more = QMenu(self)
        self.local_more.aboutToShow.connect(self._fill_local_more)
        cb.add("more", "See more", menu=self.local_more)
        cb.stretch()
        chrome.addWidget(cb)
        # files
        self.fs_model = QFileSystemModel(self)
        self.fs_model.setRootPath("")
        self.fs_model.setReadOnly(True)
        self._apply_local_hidden(bool(self.ctx.settings.get("sftp_local_show_hidden")))
        self.local_view = LocalView()
        self.local_view.setModel(self.fs_model)
        self.local_view.setRootIsDecorated(False)
        self.local_view.setItemsExpandable(False)
        self.local_view.setSortingEnabled(True)
        self.local_view.sortByColumn(0, Qt.AscendingOrder)
        self.local_view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.local_view.setUniformRowHeights(True)
        self.local_view.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.local_view.header().setStretchLastSection(False)
        self.local_view.setColumnWidth(1, 80)
        self.local_view.setColumnWidth(2, 100)
        self.local_view.setColumnWidth(3, 140)
        self.local_view.header().setMinimumSectionSize(60)
        self.local_columns = FileColumns(self.local_view, {1: 270, 2: 530, 3: 421})
        self.local_view.doubleClicked.connect(self._local_activate)
        self.local_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.local_view.customContextMenuRequested.connect(self._local_menu)
        self.local_view.remote_dropped.connect(self._download_dropped)
        self.local_view.selectionModel().selectionChanged.connect(self._update_commands)
        self.quick = QuickAccessList()
        self.quick.navigate.connect(self.local_cd)
        self.quick.unpin_requested.connect(self.unpin_folder)
        self.local_split = QSplitter(Qt.Horizontal)
        self.local_split.setChildrenCollapsible(False)
        from app.ui.components.icon_view import GroupedIconView
        self.icon_view = GroupedIconView(REMOTE_MIME)
        self.icon_view.activated.connect(self._activate_path)
        self.icon_view.context_requested.connect(self._show_local_menu)
        self.icon_view.remote_dropped.connect(self._download_dropped)
        self.icon_view.selection_changed.connect(self._update_commands)
        self.local_stack = QStackedWidget()
        self.local_stack.addWidget(self.local_view)
        self.local_stack.addWidget(self.icon_view)
        self.results = self._build_results()
        self.local_stack.addWidget(self.results)
        self._search_task = None
        self._filter_timer = QTimer(self, singleShot=True, interval=120, timeout=self._apply_local_filter)
        self.fs_model.directoryLoaded.connect(lambda _p: self._filter_timer.start())
        if self.ctx.settings.get("sftp_local_view") == "icons":
            self.local_stack.setCurrentWidget(self.icon_view)
        self.local_split.addWidget(self.quick)
        self.local_split.addWidget(self.local_stack)
        self.local_split.setStretchFactor(0, 0)
        self.local_split.setStretchFactor(1, 1)
        self.local_split.setSizes([150, 600])
        self.quick.setMinimumWidth(130)
        self.quick.setVisible(bool(self.ctx.settings.get("sftp_quick_access_visible")))
        body.addWidget(self.local_split, 1)
        footer = QHBoxLayout()
        self.btn_quick = tool_button("columns", "Show or hide Quick access", self.toggle_quick_access)
        self.btn_quick.setCheckable(True)
        self.btn_quick.setChecked(not self.quick.isHidden())
        footer.addWidget(self.btn_quick)
        self.local_count = label("", "muted")
        footer.addWidget(self.local_count, 1)
        self.btn_upload = button("Upload", "upload", "primary", "Upload selected items to the remote folder",
                                 self.upload_selected)
        self.btn_upload.setObjectName("FileTransfer")
        footer.addWidget(self.btn_upload)
        body.addLayout(footer)
        self._shortcuts(pane, [
            ("Ctrl+T", lambda: self.local_tabs.new_tab()), ("Ctrl+W", self.local_tabs.close_current),
            ("Ctrl+Tab", lambda: self.local_tabs.next_tab(1)), ("Ctrl+Shift+Tab", lambda: self.local_tabs.next_tab(-1)),
            ("Alt+Left|Backspace", self.local_tabs.back), ("Alt+Right", self.local_tabs.forward),
            ("Alt+Up", self.local_up), ("F5", self.local_refresh), ("F2", self._local_rename_selected),
            ("Del", self._local_delete_selected), ("Ctrl+X", lambda: self.clip_set("local", "cut")),
            ("Ctrl+C", lambda: self.clip_set("local", "copy")), ("Ctrl+V", self.local_paste),
            ("Ctrl+A", lambda: self.local_select("all")), ("Ctrl+Shift+N", self.local_mkdir),
            ("Ctrl+Shift+C", self._local_copy_path), ("Ctrl+L|Alt+D|F4", self.local_crumbs.start_edit),
            ("Ctrl+F|Ctrl+E", lambda: (self.local_search.setFocus(), self.local_search.selectAll()))])
        # tabs: restore the folders that were open last time
        saved = self.ctx.settings.get("sftp_local_tabs") or {}
        paths = [p for p in (saved.get("paths") or []) if isinstance(p, str) and (p == "" or Path(p).is_dir())]
        self.local_dir = str(Path.home())
        self.local_tabs.reset(paths or [str(Path.home())], int(saved.get("current") or 0) if paths else 0)
        self.local_cd(self.local_tabs.state.path if self.local_tabs.state.path is not None else self.local_dir)
        self.refresh_quick_access()
        self._sync_view_button()
        return pane

    # -- helpers: search box, terminal button --------------------------------------------------------
    def _search_box(self, placeholder: str) -> QLineEdit:
        box = QLineEdit()
        box.setObjectName("PaneSearch")
        box.setPlaceholderText(placeholder)
        box.setClearButtonEnabled(True)
        box.addAction(icons.icon("search", theme.current().muted, 16), QLineEdit.LeadingPosition)
        return box

    def _terminal_button(self) -> QToolButton:
        from app.terminal.profiles import LOCAL_TITLES, available_local_profiles

        def prof_title(kind: str) -> str:
            return LOCAL_TITLES.get(kind, kind)
        b = QToolButton()
        b.setText(" CMD")
        b.setProperty("variant", "ghost")
        b.setCursor(Qt.PointingHandCursor)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        set_icon(b, "terminal", "accent")
        import sys
        if sys.platform == "win32":
            b.setToolTip("Open Command Prompt in this folder (arrow: PowerShell)")
        else:
            b.setText(" Terminal")
            b.setToolTip("Open a terminal in this folder")
        b.setPopupMode(QToolButton.MenuButtonPopup)
        b.clicked.connect(lambda _=False: self.open_terminal_here("cmd"))
        menu = QMenu(b)
        names = {"cmd": "Command Prompt here" if sys.platform == "win32" else f"{prof_title('cmd')} here",
                 "powershell": "Windows PowerShell here", "pwsh": "PowerShell 7 here"}
        for prof in available_local_profiles():
            if prof.kind in names:
                menu.addAction(names[prof.kind], lambda k=prof.kind: self.open_terminal_here(k))
        b.setMenu(menu)
        return b

    def open_terminal_here(self, kind: str = "cmd") -> None:
        """Open a Termora terminal whose working folder is the folder shown on the Local side."""
        folder = self.local_dir or str(Path.home())
        sel = self._local_selected()
        if len(sel) == 1 and Path(sel[0]).is_dir() and self.results_mode():
            folder = sel[0]
        self.shell.pages["terminal"].open_local(kind, cwd=folder)

    # -- remote pane visibility ----------------------------------------------------------------------
    def set_remote_visible(self, on: bool, save: bool = True) -> None:
        self.remote_pane.setVisible(on)
        if hasattr(self, "btn_remote"):
            self.btn_remote.setChecked(on)
            self.btn_remote.setToolTip("Hide the Remote pane" if on else "Show the Remote pane")
        if save:
            self.ctx.settings.set("sftp_remote_visible", on)

    def toggle_remote(self) -> None:
        self.set_remote_visible(self.remote_pane.isHidden())

    # -- search -------------------------------------------------------------------------------------
    def _remote_filter_changed(self, text: str) -> None:
        self.remote_proxy.beginFilterChange()
        self.remote_proxy.filter_text = text.strip().lower()
        self.remote_proxy.endFilterChange()
        self._update_commands()

    def _local_filter_changed(self, _text: str) -> None:
        if self.results_mode() and not self.local_search.text().strip():
            self.close_search()
        self._filter_timer.start()

    def _apply_local_filter(self, term: str | None = None) -> None:
        term = (self.local_search.text() if term is None else term).strip().lower()
        root = self.local_view.rootIndex()
        matches = 0
        for r in range(self.fs_model.rowCount(root)):
            name = self.fs_model.fileName(self.fs_model.index(r, 0, root)).lower()
            self.local_view.setRowHidden(r, root, bool(term) and term not in name)
            matches += term in name
        self._local_matches = matches
        if self.icons_mode():
            self.icon_view.set_filter(term)
        self._update_commands()

    def results_mode(self) -> bool:
        return self.local_stack.currentWidget() is self.results

    def _build_results(self) -> QWidget:
        from PySide6.QtWidgets import QFileIconProvider, QTreeWidget
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        bar = QHBoxLayout()
        self.results_title = label("", "subtle")
        self.results_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        bar.addWidget(self.results_title, 1)
        self.results_stop = button("Stop", "stop", on_click=self._stop_search)
        bar.addWidget(self.results_stop)
        bar.addWidget(button("Back to folder", "arrow-up", on_click=self.close_search))
        lay.addLayout(bar)
        self.results_tree = QTreeWidget()
        self.results_tree.setObjectName("SearchResults")
        self.results_tree.setHeaderLabels(["Name", "In folder", "Size", "Date modified"])
        self.results_tree.setRootIsDecorated(False)
        self.results_tree.setUniformRowHeights(True)
        self.results_tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.results_tree.itemSelectionChanged.connect(self._update_commands)
        self.results_tree.setSortingEnabled(True)
        self.results_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.results_tree.header().setStretchLastSection(False)
        self.results_tree.setColumnWidth(1, 220)
        self.results_tree.setColumnWidth(2, 80)
        self.results_tree.setColumnWidth(3, 130)
        self.result_columns = FileColumns(self.results_tree, {1: 420, 2: 510, 3: 650})
        self.results_tree.itemDoubleClicked.connect(lambda it, _c: self._activate_path(it.data(0, Qt.UserRole)))
        self.results_tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.results_tree.customContextMenuRequested.connect(
            lambda p: self._show_local_menu(self.results_tree.viewport().mapToGlobal(p)))
        self._result_icons = QFileIconProvider()
        lay.addWidget(self.results_tree, 1)
        return w

    def deep_search(self) -> None:
        """Enter in the Local search box: search this folder and all subfolders in the background."""
        term = self.local_search.text().strip()
        if not term:
            return
        if not self.local_dir:
            self.toast("Open a drive or folder first, then search.", "warning")
            return
        self._stop_search()
        from app.core.file_search import search
        root = self.local_dir
        self.results_tree.clear()
        self.results_tree.setSortingEnabled(False)
        self.results_root = root
        self.local_stack.setCurrentWidget(self.results)
        self._update_commands()
        self.results_stop.show()
        self.results_title.setText(f"Searching for “{term}” in {root}…")

        def work(cancel_event, progress):
            return search(root, term, cancel_event, on_batch=progress)

        def done(res) -> None:
            hits, truncated = res
            self._search_task = None
            self.results_stop.hide()
            self.results_tree.setSortingEnabled(True)
            more = "  ·  stopped early, showing the first results" if truncated else ""
            self.results_title.setText(f"{len(hits)} result{'s' if len(hits) != 1 else ''} for “{term}” in {root}"
                                       f"{more}")

        def failed(e: BaseException) -> None:
            self._search_task = None
            self.results_stop.hide()
            self.results_title.setText(f"Search failed: {error_text(e)}")

        self._search_task = run_task(work, on_progress=self._add_results, on_done=done, on_error=failed, context=self)

    def _add_results(self, batch) -> None:
        from datetime import datetime

        from PySide6.QtCore import QFileInfo
        from PySide6.QtWidgets import QTreeWidgetItem
        root = Path(self.results_root)
        for h in batch:
            parent = Path(h.path).parent
            try:
                rel = str(parent.relative_to(root)) if parent != root else "."
            except ValueError:
                rel = str(parent)
            it = QTreeWidgetItem([h.name, rel, "" if h.is_dir else fmt_bytes(h.size),
                                  datetime.fromtimestamp(h.mtime).strftime("%Y-%m-%d %H:%M") if h.mtime else ""])
            it.setIcon(0, self._result_icons.icon(QFileInfo(h.path)))
            it.setData(0, Qt.UserRole, h.path)
            it.setToolTip(0, h.path)
            self.results_tree.addTopLevelItem(it)
        if self._search_task is not None:
            n = self.results_tree.topLevelItemCount()
            self.results_title.setText(f"Searching… {n} found so far")

        self._update_commands()

    def _stop_search(self) -> None:
        if self._search_task is not None:
            self._search_task.cancel()
            self._search_task = None
        self.results_stop.hide()

    def close_search(self) -> None:
        self._stop_search()
        self.local_stack.setCurrentWidget(self.icon_view if self.ctx.settings.get("sftp_local_view") == "icons"
                                          else self.local_view)
        self._update_commands()

    # -- view mode ---------------------------------------------------------------------------------------
    def icons_mode(self) -> bool:
        return self.local_stack.currentWidget() is self.icon_view

    def toggle_local_view(self) -> None:
        if self.results_mode():
            self._stop_search()
            icons = self.ctx.settings.get("sftp_local_view") != "icons"
        else:
            icons = not self.icons_mode()
        self.local_stack.setCurrentWidget(self.icon_view if icons else self.local_view)
        self.ctx.settings.set("sftp_local_view", "icons" if icons else "details")
        self._sync_view_button()
        if icons:
            self.icon_view.filter_text = self.local_search.text().strip().lower()
            self.icon_view.load(self.local_dir, list_drives())
        else:
            self._filter_timer.start()
        self._update_commands()

    def _sync_view_button(self) -> None:
        icons = self.icons_mode()
        set_icon(self.btn_view, "list" if icons else "grid", "muted")
        self.btn_view.setToolTip("View options and file layout")

    # -- Quick access sidebar -----------------------------------------------------------------------------
    def refresh_quick_access(self) -> None:
        from app.core.quick_access import quick_access
        quick, pins = quick_access(list(self.ctx.settings.get("sftp_pinned_folders") or []))
        self.quick.fill(quick, pins, list_drives())
        self.quick.select_path(self.local_dir)

    def toggle_quick_access(self) -> None:
        on = self.quick.isHidden()
        self.quick.setVisible(on)
        self.btn_quick.setChecked(on)
        self.ctx.settings.set("sftp_quick_access_visible", on)

    def pin_folder(self, path: str) -> None:
        pins = list(self.ctx.settings.get("sftp_pinned_folders") or [])
        if path not in pins:
            pins.append(path)
            self.ctx.settings.set("sftp_pinned_folders", pins)
        self.refresh_quick_access()
        self.toast(f"Pinned {Path(path).name or path} to Quick access", "success")

    def unpin_folder(self, path: str) -> None:
        pins = [p for p in (self.ctx.settings.get("sftp_pinned_folders") or []) if p != path]
        self.ctx.settings.set("sftp_pinned_folders", pins)
        self.refresh_quick_access()

    def _build_remote(self) -> QWidget:
        pane, tabrow, chrome, body = self._pane_frame("server", "Remote")
        self.remote_chrome = chrome.parentWidget()
        self.remote_tabs = FolderTabs(self.remote_cd, self._remote_title, "folder",
                                      lambda: self.remote_home if self.server else None)
        self.remote_tabs.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.remote_tabs.changed.connect(self._remote_tabs_changed)
        tabrow.addWidget(self.remote_tabs, 1)
        self.remote_spacer = QWidget()
        tabrow.addWidget(self.remote_spacer, 1)
        self.spinner = Spinner(16)
        tabrow.addWidget(self.spinner, 0, Qt.AlignVCenter)
        tabrow.addWidget(tool_button("x", "Hide the Remote pane (show it again with the server button on the Local side)",
                                     lambda: self.set_remote_visible(False)), 0, Qt.AlignVCenter)
        self.remote_crumbs = BreadcrumbBar("server", self._remote_children)
        self.remote_crumbs.navigate.connect(lambda p: self.remote_cd(p) if p else None)
        self.remote_crumbs.submitted.connect(lambda text: self.remote_cd(text or self.remote_path or "/"))
        self.remote_edit = self.remote_crumbs.edit
        self.remote_edit.setPlaceholderText("Not connected")
        self.remote_search = self._search_box("Filter")
        self.remote_search.setToolTip("Filter this remote folder as you type")
        self.remote_search.textChanged.connect(self._remote_filter_changed)
        row, self.remote_nav = self._nav_row([
            ("arrow-left", "Back (Alt+Left)", self.remote_tabs.back),
            ("arrow-right", "Forward (Alt+Right)", self.remote_tabs.forward),
            ("arrow-up", "Up to the parent folder (Alt+Up)", self.remote_up),
            ("refresh", "Refresh (F5)", self.remote_refresh)], self.remote_crumbs, self.remote_search)
        chrome.addLayout(row)
        cb = CommandBar()
        new_menu = QMenu(self)
        new_menu.addAction(icons.icon("folder-plus"), "Folder\tCtrl+Shift+N", self.remote_mkdir)
        self.rc_new = cb.add("plus", "Create a new item", text="New", menu=new_menu)
        cb.separator()
        self.rc_cut = cb.add("cut", "Cut (Ctrl+X): paste in another server folder to move", lambda: self.clip_set("remote", "cut"))
        self.rc_copy = cb.add("copy", "Copy (Ctrl+C): paste on the Local side to download",
                              lambda: self.clip_set("remote", "copy"))
        self.rc_paste = cb.add("paste", "Paste (Ctrl+V)", self.remote_paste)
        self.rc_rename = cb.add("rename", "Rename (F2)", lambda: self._remote_single(self.remote_rename))
        self.rc_chmod = cb.add("lock", "Permissions…", lambda: self._remote_single(self.remote_chmod))
        self.rc_delete = cb.add("trash", "Delete (Del)", self._remote_delete_selected)
        cb.separator()
        self.remote_sort_menu = QMenu(self)
        self.remote_sort_menu.aboutToShow.connect(lambda: self._fill_sort_menu(
            self.remote_sort_menu, self.remote_view, self.remote_view.horizontalHeader(),
            [(0, "Name"), (1, "Size"), (2, "Date modified"), (3, "Permissions"), (4, "Owner")]))
        self.rc_sort = cb.add("sort", "Sort the items", text="Sort", menu=self.remote_sort_menu)
        self.remote_view_menu = QMenu(self)
        self.remote_view_menu.aboutToShow.connect(self._fill_remote_view_menu)
        self.rc_view = cb.add("list", "View options", text="View", menu=self.remote_view_menu)
        self.remote_more = QMenu(self)
        self.remote_more.aboutToShow.connect(self._fill_remote_more)
        self.rc_more = cb.add("more", "See more", menu=self.remote_more)
        cb.stretch()
        chrome.addWidget(cb)
        self.remote_model = RemoteModel(self)
        self.remote_proxy = _SortProxy(self)
        self.remote_proxy.show_hidden = bool(self.ctx.settings.get("sftp_show_hidden"))
        self.remote_proxy.setSourceModel(self.remote_model)
        self.remote_view = RemoteView()
        self.remote_view.setModel(self.remote_proxy)
        self.remote_view.setSortingEnabled(True)
        self.remote_view.sortByColumn(0, Qt.AscendingOrder)
        self.remote_view.verticalHeader().hide()
        self.remote_view.verticalHeader().setDefaultSectionSize(36)
        self.remote_view.setShowGrid(False)
        self.remote_view.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.remote_view.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.remote_view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.remote_view.horizontalHeader()
        hh.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setMinimumSectionSize(75)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for c, wdt in ((1, 80), (2, 130), (3, 95), (4, 90)):
            hh.setSectionResizeMode(c, QHeaderView.Interactive)
            hh.resizeSection(c, wdt)
        self.remote_columns = FileColumns(self.remote_view, {1: 270, 2: 410, 3: 516, 4: 612})
        self.remote_view.doubleClicked.connect(self._remote_activate)
        self.remote_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.remote_view.customContextMenuRequested.connect(self._remote_menu)
        self.remote_view.files_dropped.connect(self._upload_dropped)
        self.remote_view.selectionModel().selectionChanged.connect(self._update_commands)
        body.addWidget(self.remote_view, 1)
        self.remote_footer = QWidget()
        footer = QHBoxLayout(self.remote_footer)
        footer.setContentsMargins(4, 0, 0, 0)
        self.remote_count = label("", "muted")
        footer.addWidget(self.remote_count, 1)
        self.rc_download = button("Download", "download", "primary", "Download selected items to the local folder",
                                  self.download_selected)
        self.rc_download.setObjectName("FileTransfer")
        footer.addWidget(self.rc_download)
        body.addWidget(self.remote_footer)
        self.remote_idle = QWidget()
        idle = QVBoxLayout(self.remote_idle)
        idle.setContentsMargins(12, 0, 12, 36)
        idle.setSpacing(10)
        idle.addStretch()
        idle.addWidget(ConnectionArt(), 0, Qt.AlignHCenter)
        self.idle_title = label("")
        self.idle_title.setObjectName("SftpIdleTitle")
        idle.addWidget(self.idle_title, 0, Qt.AlignHCenter)
        self.idle_caption = ShortLabel()
        self.idle_caption.setAlignment(Qt.AlignCenter)
        idle.addWidget(self.idle_caption)
        idle.addSpacing(4)
        idle.addWidget(button("Manage servers", "server", on_click=lambda: self.ctx.bus.navigate.emit("servers")),
                       0, Qt.AlignHCenter)
        idle.addStretch()
        body.addWidget(self.remote_idle, 1)
        self._shortcuts(pane, [
            ("Ctrl+T", lambda: self.server and self.remote_tabs.new_tab()), ("Ctrl+W", self.remote_tabs.close_current),
            ("Ctrl+Tab", lambda: self.remote_tabs.next_tab(1)), ("Ctrl+Shift+Tab", lambda: self.remote_tabs.next_tab(-1)),
            ("Alt+Left|Backspace", self.remote_tabs.back), ("Alt+Right", self.remote_tabs.forward),
            ("Alt+Up", self.remote_up), ("F5", self.remote_refresh), ("F2", lambda: self._remote_single(self.remote_rename)),
            ("Del", self._remote_delete_selected), ("Ctrl+X", lambda: self.clip_set("remote", "cut")),
            ("Ctrl+C", lambda: self.clip_set("remote", "copy")), ("Ctrl+V", self.remote_paste),
            ("Ctrl+A", lambda: self.remote_select("all")), ("Ctrl+Shift+N", lambda: self.server and self.remote_mkdir()),
            ("Ctrl+Shift+C", self._remote_copy_path), ("Ctrl+L|Alt+D|F4", lambda: self.server and self.remote_crumbs.start_edit()),
            ("Ctrl+F|Ctrl+E", lambda: (self.remote_search.setFocus(), self.remote_search.selectAll()))])
        self.remote_tabs.reset([None])
        self._sync_remote_crumbs()
        return pane

    def _build_transfers(self) -> QWidget:
        card = Card(margins=12, spacing=8)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(Chip("network", "accent", 34, 17))
        head.addWidget(label("Transfer queue", "h2"))
        self.transfer_summary = ShortLabel()
        head.addWidget(self.transfer_summary, 1)
        self.btn_edits = button("Editing", "edit", on_click=self._show_edits_menu)
        self.btn_edits.setToolTip("Files opened from a server: every time you save one, Termora uploads it back")
        self.btn_edits.hide()
        head.addWidget(self.btn_edits)
        self.clear_jobs = button("Clear finished", "eraser", on_click=self.clear_finished)
        head.addWidget(self.clear_jobs)
        self.queue_toggle = tool_button("chevrons-down", "Collapse queue", self._toggle_queue)
        head.addWidget(self.queue_toggle)
        card.lay.addLayout(head)
        self.transfer_area = QScrollArea()
        self.transfer_area.setWidgetResizable(True)
        inner = QWidget()
        inner.setObjectName("ScrollContent")
        self.transfer_list = QVBoxLayout(inner)
        self.transfer_list.setContentsMargins(0, 0, 0, 0)
        self.transfer_list.setSpacing(6)
        self.transfer_list.addStretch(1)
        self.transfer_area.setWidget(inner)
        card.lay.addWidget(self.transfer_area, 1)
        self._queue_height = 156
        return card

    def _toggle_queue(self):
        self._show_queue(self.transfer_area.isHidden())

    def _show_queue(self, expand):
        if expand == (not self.transfer_area.isHidden()):
            return
        if not expand and self.queue.isVisible():
            self._queue_height = max(130, self.queue.height())
        self.transfer_area.setVisible(expand)
        self.queue.setMaximumHeight(16777215 if expand else self.queue.sizeHint().height())
        self.queue_toggle.setToolTip("Collapse queue" if expand else "Expand queue")
        set_icon(self.queue_toggle, "chevrons-down" if expand else "chevrons-up")
        height = self._queue_height if expand else self.queue.maximumHeight()
        self.vsplit.setSizes([max(1, self.vsplit.height() - self.vsplit.handleWidth() - height), height])

    # ------------------------------------------------------------------- connection
    def _sync_target(self):
        available = self.server_combo.currentData() is not None
        self.btn_add.setVisible(not available)
        self.btn_connect.setVisible(available)
        self.server_combo.setVisible(available)
        self.server_combo.setToolTip(self.server_combo.currentText())
        self.idle_title.setText("Connect to a server" if available else "Add your first server")
        self.idle_caption.setText(self.server_combo.currentText() if available else "Save a server to browse its files over SFTP.")

    def _fill_servers(self) -> None:
        cur = self.server_combo.currentData()
        self.server_combo.clear()
        for s in self.ctx.servers.list():
            self.server_combo.addItem(f"{s.name}  ·  {s.target}", s.id)
        if cur is not None and self.server_combo.findData(cur) >= 0:
            self.server_combo.setCurrentIndex(self.server_combo.findData(cur))
        if self.server and not self.ctx.servers.get(self.server.id):
            self._disconnect()
        self._sync_target()
        for f in self.edits.files():
            if not self.ctx.servers.get(f.server_id):
                self.edits.unwatch(f.local_path)

    def open_server(self, server_id: int) -> None:
        self.ctx.bus.navigate.emit(self.key)
        self.set_remote_visible(True)
        i = self.server_combo.findData(server_id)
        if i < 0 or self._connecting:
            return
        self.server_combo.setCurrentIndex(i)
        if self.server and self.server.id == server_id:
            return
        self._disconnect()
        self._connect()

    def _toggle_connect(self) -> None:
        if self.server:
            self._disconnect()
        else:
            self._connect()

    def _connect(self) -> None:
        if self._connecting:
            return
        sid = self.server_combo.currentData()
        server = self.ctx.servers.get(sid) if sid is not None else None
        if not server:
            self.toast("Select a server to connect.", "warning")
            return
        self.set_remote_visible(True)
        self._connecting = True
        self.spinner.start()
        self.btn_connect.setEnabled(False)
        self.server_combo.setEnabled(False)
        self.remote_dot.set_state("connecting")
        self.connection_state.setText("Connecting…")
        self.idle_title.setText("Connecting…")

        def finish():
            self._connecting = False
            self.spinner.stop()
            self.btn_connect.setEnabled(True)
            self.server_combo.setEnabled(True)
            self._sync_target()

        def start() -> None:
            rid = self.ctx.history.start(server, "sftp")

            def done(home: str) -> None:
                finish()
                if not self.ctx.servers.get(server.id):
                    self.ctx.history.finish(rid, "failed", "Server removed")
                    self._set_connected(False)
                    return
                self.server = server
                self.remote_home = home
                self.ctx.history.finish(rid, "success", f"SFTP session opened at {home}")
                self.ctx.servers.touch_connected(server.id)
                self.ctx.log_activity("sftp", f"Opened SFTP session to {server.name}", server=server)
                self.ctx.bus.history_changed.emit()
                self._remote_cache.clear()
                self._set_connected(True)
                self.remote_tabs.reset([None])
                self.remote_cd(home)

            def failed(e: BaseException) -> None:
                finish()
                self.remote_dot.set_state("error")
                self.connection_state.setText("Connection failed")
                self.ctx.history.finish(rid, "failed", error_text(e))
                self.ctx.bus.history_changed.emit()
                show_error(self, f"SFTP connection to {server.name} failed", e)

            run_task(self.ctx.sftp.home, server, on_done=done, on_error=failed, context=self)

        def abort(_msg: str) -> None:
            finish()
            self._set_connected(False)

        ensure_host_trusted(self.ctx, server, self, start, abort)

    def _disconnect(self) -> None:
        if self._list_handle:
            self._list_handle.cancel()
        self.spinner.stop()
        self.server = None
        self.remote_path = ""
        self.remote_model.set_entries([])
        self._remote_cache.clear()
        if self._clip and self._clip["side"] == "remote":
            self._clip = None
        self.remote_tabs.reset([None])
        self._set_connected(False)
        self._sync_remote_crumbs()

    def _set_connected(self, on: bool) -> None:
        self.remote_dot.set_state("connected" if on else "disconnected")
        self.connection_state.setText("Connected" if on else "Disconnected")
        for w in (self.remote_chrome, self.remote_view, self.remote_tabs, self.remote_footer):
            w.setVisible(on)
        self.remote_idle.setVisible(not on)
        self.remote_spacer.setVisible(not on)
        self.remote_edit.setEnabled(on)
        if not on:
            self.remote_edit.clear()
        self._update_commands()
        self.btn_connect.setText("Disconnect" if on else "Connect")
        set_icon(self.btn_connect, "power" if on else "plug", "accent_text")
        self.server_combo.setEnabled(not on)

    # ------------------------------------------------------------------- local pane
    def local_cd(self, path: str) -> None:
        if hasattr(self, "local_search"):
            self._apply_local_filter("")             # unhide rows of the folder we leave
            if self.results_mode():
                self.close_search()
            if self.local_search.text():
                self.local_search.blockSignals(True)
                self.local_search.clear()
                self.local_search.blockSignals(False)
                self.icon_view.filter_text = ""
        if path in ("", THIS_PC) or path.strip().lower() == "this pc":
            self.local_dir = ""
            self.fs_model.setRootPath("")
            self.local_view.setRootIndex(QModelIndex())     # the drives, like Explorer's "This PC"
            if hasattr(self, "quick"):
                self.quick.select_path("")
            if hasattr(self, "icon_view") and self.icons_mode():
                self.icon_view.load("", list_drives())
            self._local_visited()
            return
        p = Path(path).expanduser()
        if not p.is_dir():
            self.toast(f"Folder not found: {path}", "error")
            self.local_tabs.cancel_pending()
            self._sync_local_crumbs()
            return
        self.local_dir = str(p.resolve())
        idx = self.fs_model.setRootPath(self.local_dir)
        self.local_view.setRootIndex(idx)
        if hasattr(self, "quick"):
            self.quick.select_path(self.local_dir)
        if hasattr(self, "icon_view") and self.icons_mode():
            self.icon_view.load(self.local_dir)
        self._local_visited()

    def _local_visited(self) -> None:
        self.local_view.clearSelection()
        self.local_tabs.visited(self.local_dir)
        self._sync_local_crumbs()
        self._update_commands()

    def local_refresh(self) -> None:
        if self.results_mode():
            self.deep_search()
            return
        if self.icons_mode():
            self.icon_view.load(self.local_dir, list_drives() if not self.local_dir else None)
        elif self.local_dir:
            self.fs_model.setRootPath("")             # QFileSystemModel watches folders; this forces a re-read
            self.local_view.setRootIndex(self.fs_model.setRootPath(self.local_dir))
        self._filter_timer.start()

    def _reveal(self, path: str) -> None:
        """Go to the folder that contains ``path`` and select it (from search results)."""
        self.local_cd(str(Path(path).parent))
        if self.icons_mode():
            it = self.icon_view._items.get(path)
            if it is not None:
                it.setSelected(True)
            return
        idx = self.fs_model.index(path)
        if idx.isValid():
            self.local_view.setCurrentIndex(idx)
            self.local_view.scrollTo(idx)

    def local_up(self) -> None:
        if not self.local_dir:
            return
        parent = Path(self.local_dir).parent
        if str(parent) != self.local_dir:
            self.local_cd(str(parent))
        else:                                   # at a drive root → show all drives
            self.local_cd(THIS_PC)

    def _local_activate(self, idx) -> None:
        self._activate_path(self.fs_model.filePath(idx))

    def _activate_path(self, path: str) -> None:
        if Path(path).is_dir():
            self.local_cd(path)
        else:
            self.open_local_file(path)

    def open_local_file(self, path: str) -> None:
        """Open with the default Windows app; programs and scripts only after confirmation."""
        from app.core import file_open
        if file_open.is_executable(path) and not confirm(
                self, "Run this program?", f"<b>{Path(path).name}</b> is a program or script. Opening it will run it.",
                "Run", danger=True, detail=path):
            return
        if not file_open.open_with_default_app(path):
            self.toast(f"Windows has no app to open {Path(path).name}. Try “Open with…”.", "warning")

    def _local_selected(self) -> list[str]:
        """Selected files/folders. Whole drives are never returned (no accidental drive uploads)."""
        if hasattr(self, "results") and self.results_mode():
            paths = [it.data(0, Qt.UserRole) for it in self.results_tree.selectedItems()]
        elif hasattr(self, "icon_view") and self.icons_mode():
            paths = self.icon_view.selected_paths()
        else:
            paths = [self.fs_model.filePath(i) for i in self.local_view.selectionModel().selectedRows(0)]
        return [p for p in paths if Path(p).parent != Path(p)]

    def _local_menu(self, pos) -> None:
        self._show_local_menu(self.local_view.viewport().mapToGlobal(pos))

    def _show_local_menu(self, global_pos) -> None:
        sel = self._local_selected()
        m = QMenu(self)
        from app.core import file_open
        if self.results_mode() and len(sel) == 1:
            m.addAction("Open file location", lambda: self._reveal(sel[0]))
            m.addSeparator()
        if len(sel) == 1 and Path(sel[0]).is_file():
            m.addAction("Open", lambda: self.open_local_file(sel[0]))
            m.addAction("Open with…", lambda: file_open.open_with_dialog(sel[0]))
            m.addAction("Show in Explorer", lambda: file_open.show_in_explorer(sel[0]))
            m.addSeparator()
        if len(sel) == 1 and Path(sel[0]).is_dir():
            m.addAction("Open in new tab", lambda: self.local_tabs.new_tab(sel[0]))
            m.addAction("Pin to Quick access", lambda: self.pin_folder(sel[0]))
            m.addSeparator()
        elif not sel and self.local_dir:
            m.addAction("Pin this folder to Quick access", lambda: self.pin_folder(self.local_dir))
            m.addSeparator()
        shareable = [p for p in sel if Path(p).exists() and Path(p).parent != Path(p)]
        if not sel and self.local_dir and Path(self.local_dir).parent != Path(self.local_dir):
            shareable = [self.local_dir]
        if shareable:
            text = ("Share this folder on my network (phone, tablet…)" if not sel
                    else "Share on my network (phone, tablet…)")
            m.addAction(text, lambda: self._share_on_lan(shareable))
        a = m.addAction("Upload to remote folder", self.upload_selected)
        a.setEnabled(bool(sel) and self.server is not None)
        m.addSeparator()
        for text, fn, ok in (("Cut\tCtrl+X", lambda: self.clip_set("local", "cut"), bool(sel)),
                             ("Copy\tCtrl+C", lambda: self.clip_set("local", "copy"), bool(sel)),
                             ("Paste\tCtrl+V", self.local_paste, bool(self.local_dir) and self._can_paste_local())):
            m.addAction(text, fn).setEnabled(ok)
        m.addSeparator()
        m.addAction("New folder…", self.local_mkdir)
        if len(sel) == 1:
            m.addAction("Rename…", lambda: self.local_rename(sel[0]))
        if sel:
            m.addAction("Move to Recycle Bin…", lambda: self.local_delete(sel))
        m.addSeparator()
        if self.local_dir:
            m.addAction("Open in Explorer", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.local_dir)))
        m.exec(global_pos)

    def _share_on_lan(self, paths: list[str]) -> None:
        share = self.shell.pages.get("share")
        if share:
            share.share_paths(paths)
            self.shell.navigate("share")

    def local_mkdir(self) -> None:
        if not self.local_dir:
            self.toast("Open a drive or folder first.", "warning")
            return
        name = ask_text(self, "New folder", f"Create a folder in {self.local_dir}", "New folder", validator=_valid_name)
        if name:
            try:
                (Path(self.local_dir) / name).mkdir()
            except OSError as e:
                show_error(self, "Could not create folder", str(e))

    def local_rename(self, path: str) -> None:
        p = Path(path)
        name = ask_text(self, "Rename", f"New name for {p.name}", p.name, validator=_valid_name, ok_text="Rename")
        if name and name != p.name:
            try:
                p.rename(p.with_name(name))
            except OSError as e:
                show_error(self, "Rename failed", str(e))

    def local_delete(self, paths: list[str]) -> None:
        from PySide6.QtCore import QFile
        names = ", ".join(Path(p).name for p in paths[:5]) + (" …" if len(paths) > 5 else "")
        if not confirm(self, "Move to Recycle Bin", f"Move {len(paths)} item(s) to the Recycle Bin?", "Move",
                       danger=True, detail=names):
            return
        failed = [p for p in paths if not QFile.moveToTrash(p)[0]]
        if failed:
            show_error(self, "Some items could not be moved", "\n".join(failed[:10]))

    # ------------------------------------------------------------------- remote pane
    def remote_cd(self, path: str) -> None:
        if not self.server:
            return
        if hasattr(self, "remote_search") and self.remote_search.text():
            self.remote_search.clear()
        path = posixpath.normpath(path) if path else "/"
        if not path.startswith("/"):
            path = posixpath.normpath(posixpath.join(self.remote_path or self.remote_home, path))
        server = self.server
        self.spinner.start()
        if self._list_handle:
            self._list_handle.cancel()

        def done(entries: list[RemoteEntry]) -> None:
            self.spinner.stop()
            if self.server is not server:
                return
            self.remote_path = path
            self._remote_cache[path] = entries
            self.remote_model.set_entries(entries)
            self.remote_tabs.visited(path)
            self._sync_remote_crumbs()
            self._update_commands()

        def failed(e: BaseException) -> None:
            self.spinner.stop()
            self.remote_tabs.cancel_pending()
            self._sync_remote_crumbs()
            self.toast(error_text(e), "error")

        self._list_handle = run_task(self.ctx.sftp.list_dir, server, path, on_done=done, on_error=failed, context=self)

    def remote_refresh(self) -> None:
        self.remote_cd(self.remote_path or self.remote_home)

    def remote_up(self) -> None:
        if self.remote_path and self.remote_path != "/":
            self.remote_cd(posixpath.dirname(self.remote_path.rstrip("/")) or "/")

    def _entry_at(self, proxy_index) -> RemoteEntry:
        return self.remote_model.entries[self.remote_proxy.mapToSource(proxy_index).row()]

    def _remote_selected(self) -> list[RemoteEntry]:
        return [self._entry_at(i) for i in self.remote_view.selectionModel().selectedRows(0)]

    def _remote_activate(self, idx) -> None:
        e = self._entry_at(idx)
        if e.is_dir or e.is_link:
            self.remote_cd(e.path)
        else:
            self.open_remote_file(e)

    OPEN_WARN_BYTES = 200 * 1024 * 1024

    def open_remote_file(self, e: RemoteEntry) -> None:
        """Download a temporary copy (to Termora's data folder) and open it with the default app.

        The copy is then watched: saving it uploads it back to the server (see :class:`EditSync`)."""
        if not self.server or e.is_dir:
            return
        if e.size and e.size > self.OPEN_WARN_BYTES and not confirm(
                self, "Open a large file?", f"{e.name} is {e.size / 1024 ** 2:,.0f} MB. Download a copy to open it?",
                "Download and open"):
            return
        import config
        folder = config.runtime_dir() / "opened" / f"server-{self.server.id}"
        folder.mkdir(parents=True, exist_ok=True)
        local = str(folder / safe_local_name(e.name))
        watched = self.edits.get(local)
        if watched and (watched.busy or watched.needs_upload()):
            # The local copy has changes the server does not have yet: open it rather than replace it.
            self._open_downloaded(local)
            self.toast(f"{e.name} has local changes that are not on the server yet; opened your copy.", "warning")
            return
        if watched:
            self.edits.unwatch(local)       # re-downloading rewrites the copy: that is not a save
        self._add_job(TransferJob("download", local, e.path, size=e.size, open_after=True))
        self.toast(f"Opening {e.name}… (downloading a copy)", "info")

    def _remote_menu(self, pos) -> None:
        if not self.server:
            return
        sel = self._remote_selected()
        m = QMenu(self)
        if len(sel) == 1 and not sel[0].is_dir:
            m.addAction("Open", lambda: self.open_remote_file(sel[0]))
            m.addSeparator()
        if len(sel) == 1 and (sel[0].is_dir or sel[0].is_link):
            m.addAction("Open in new tab", lambda: self.remote_tabs.new_tab(sel[0].path))
            m.addSeparator()
        a = m.addAction("Download to local folder", self.download_selected)
        a.setEnabled(bool(sel))
        m.addSeparator()
        for text, fn, ok in (("Cut\tCtrl+X", lambda: self.clip_set("remote", "cut"), bool(sel)),
                             ("Copy\tCtrl+C", lambda: self.clip_set("remote", "copy"), bool(sel)),
                             ("Paste\tCtrl+V", self.remote_paste, self._can_paste_remote())):
            m.addAction(text, fn).setEnabled(ok)
        m.addSeparator()
        m.addAction("New folder…", self.remote_mkdir)
        if len(sel) == 1:
            m.addAction("Rename…", lambda: self.remote_rename(sel[0]))
            m.addAction("Permissions…", lambda: self.remote_chmod(sel[0]))
            m.addAction("Copy path", lambda: self._copy(sel[0].path))
        if sel:
            m.addAction("Delete…", lambda: self.remote_delete(sel))
        m.addSeparator()
        hidden = m.addAction("Show hidden files")
        hidden.setCheckable(True)
        hidden.setChecked(self.remote_proxy.show_hidden)
        hidden.toggled.connect(self._toggle_hidden)
        m.addAction("Refresh", self.remote_refresh)
        m.exec(self.remote_view.viewport().mapToGlobal(pos))

    def _toggle_hidden(self, on: bool) -> None:
        self.remote_proxy.beginFilterChange()
        self.remote_proxy.show_hidden = on
        self.remote_proxy.endFilterChange()
        self.ctx.settings.set("sftp_show_hidden", on)
        self._update_commands()

    def _copy(self, text: str) -> None:
        from PySide6.QtGui import QGuiApplication
        QGuiApplication.clipboard().setText(text)

    def _remote_op(self, fn, *args, success: str, activity: str) -> None:
        server = self.server
        self.spinner.start()

        def done(_r) -> None:
            self.spinner.stop()
            self.toast(success, "success")
            self.ctx.log_activity("sftp", activity, server=server)
            self.remote_refresh()

        def failed(e: BaseException) -> None:
            self.spinner.stop()
            show_error(self, "SFTP operation failed", e)
            self.remote_refresh()

        run_task(fn, server, *args, on_done=done, on_error=failed, context=self)

    def remote_mkdir(self) -> None:
        name = ask_text(self, "New remote folder", f"Create a folder in {self.remote_path}", "new-folder",
                        validator=_valid_name)
        if name:
            path = remote_join(self.remote_path, name)
            self._remote_op(self.ctx.sftp.mkdir, path, success=f"Created {name}",
                            activity=f"Created remote folder {path} on {self.server.name}")

    def remote_rename(self, e: RemoteEntry) -> None:
        name = ask_text(self, "Rename", f"New name for {e.name}", e.name, validator=_valid_name, ok_text="Rename")
        if name and name != e.name:
            new = remote_join(posixpath.dirname(e.path), name)
            if any(x.name == name for x in self.remote_model.entries) and not confirm(
                self, "Overwrite?", f"<b>{name}</b> already exists. Replace it?", "Replace", danger=True
            ):
                return
            self._remote_op(self.ctx.sftp.rename, e.path, new, success=f"Renamed to {name}",
                            activity=f"Renamed {e.path} to {new} on {self.server.name}")

    def remote_chmod(self, e: RemoteEntry) -> None:
        # Listings from Windows sftp.exe mask group/other bits ("rwx******"), so read the
        # exact mode first; never pre-fill the dialog from masked data silently.
        server = self.server
        self.spinner.start()

        def done(mode: int) -> None:
            self.spinner.stop()
            self._open_chmod(e, mode, exact=True)

        def failed(err: BaseException) -> None:
            self.spinner.stop()
            self._open_chmod(e, e.mode, exact=False)

        run_task(self.ctx.sftp.exact_mode, self.ctx.ssh, server, e.path, on_done=done, on_error=failed, context=self)

    def _open_chmod(self, e: RemoteEntry, mode: int, exact: bool) -> None:
        dlg = ChmodDialog(e.name, mode, self, exact=exact)
        if dlg.exec():
            self._remote_op(self.ctx.sftp.chmod, e.path, dlg.mode, success=f"Permissions of {e.name} set to {dlg.mode}",
                            activity=f"chmod {dlg.mode} {e.path} on {self.server.name}")

    def remote_delete(self, entries: list[RemoteEntry]) -> None:
        dirs = [e for e in entries if e.is_dir and not e.is_link]
        names = ", ".join(e.name for e in entries[:6]) + (" …" if len(entries) > 6 else "")
        detail = f"{names}\n\nThis permanently deletes the items on {self.server.name}."
        if dirs:
            detail += " Folders are deleted recursively with all their contents."
        if not confirm(self, "Delete remote items", f"Permanently delete {len(entries)} item(s)?", "Delete",
                       danger=True, detail=detail):
            return
        server = self.server

        def work(cancel_event=None) -> None:
            for e in entries:
                self.ctx.sftp.remove(server, e, cancel_event)

        self._remote_op(lambda _s, cancel_event=None: work(cancel_event), success=f"Deleted {len(entries)} item(s)",
                        activity=f"Deleted {names} in {self.remote_path} on {server.name}")

    # ------------------------------------------------------------------- Explorer chrome: tabs and address bar
    def _local_title(self, path: str | None) -> str:
        if path is None:
            return "New tab"
        if not path:
            return THIS_PC
        p = Path(path)
        if p.parent == p:                              # drive root: "Local Disk (C:)"
            return self._drive_label(path)
        return p.name

    def _drives(self) -> list[dict]:
        """list_drives(), cached briefly: the breadcrumb asks on every navigation and network drives can be slow."""
        import time
        now = time.monotonic()
        cached = getattr(self, "_drive_cache", None)
        if cached is None or now - cached[0] > 10:
            self._drive_cache = cached = (now, list_drives())
        return cached[1]

    def _drive_label(self, root: str) -> str:
        for d in self._drives():
            if _same(d["root"], root):
                return d["text"]
        return root

    def _local_crumbs(self) -> list[tuple[str, str]]:
        crumbs = [(THIS_PC, "")]
        if not self.local_dir:
            return crumbs
        p = Path(self.local_dir)
        chain = [p, *p.parents][::-1]                  # drive root … current folder
        for i, part in enumerate(chain):
            crumbs.append((self._drive_label(str(part)) if i == 0 else part.name, str(part)))
        return crumbs

    def _sync_local_crumbs(self) -> None:
        if hasattr(self, "local_crumbs"):
            self.local_crumbs.set_crumbs(self._local_crumbs(), self.local_dir or THIS_PC)
            self.local_search.setPlaceholderText("Search")

    def _local_children(self, path: str):
        if not path:
            return [(d["text"], d["root"], self._folder_icons.icon(QFileInfo(d["root"]))) for d in self._drives()]
        show_hidden = bool(self.ctx.settings.get("sftp_local_show_hidden"))
        out = []
        try:
            with os.scandir(path) as it:
                for e in it:
                    try:
                        if not e.is_dir() or (not show_hidden and e.name.startswith((".", "$"))):
                            continue
                    except OSError:
                        continue
                    out.append(e)
        except OSError:
            return []
        folder = self._folder_icons.icon(QFileIconProvider.Folder)
        return [(e.name, e.path, folder) for e in sorted(out, key=lambda e: e.name.lower())]

    def _local_tabs_changed(self) -> None:
        paths = [p for p in self.local_tabs.paths() if p is not None]
        self.ctx.settings.set("sftp_local_tabs", {"paths": paths, "current": self.local_tabs.bar.currentIndex()})
        self._update_commands()

    def _remote_title(self, path: str | None) -> str:
        if path is None:
            return "Not connected" if not self.server else "New tab"
        return posixpath.basename(path.rstrip("/")) or "/"

    def _sync_remote_crumbs(self) -> None:
        if not self.server or not self.remote_path:
            self.remote_crumbs.set_crumbs([("Not connected" if not self.server else "", "")], "")
            self.remote_search.setPlaceholderText("Filter")
            return
        crumbs = [(self.server.name, "/")]
        acc = ""
        for part in [p for p in self.remote_path.split("/") if p]:
            acc += "/" + part
            crumbs.append((part, acc))
        self.remote_crumbs.set_crumbs(crumbs, self.remote_path)
        self.remote_search.setPlaceholderText("Filter")

    def _remote_children(self, path: str):
        """Sub-folders for a breadcrumb menu: from this session's listings, else listed now in the background."""
        if not self.server or not path:
            return None
        cached = self._remote_cache.get(path)
        if cached is not None:
            dirs = [e for e in cached if (e.is_dir or e.is_link) and (self.remote_proxy.show_hidden
                                                                      or not e.name.startswith("."))]
            folder = icons.icon("folder")
            return [(e.name, e.path, folder) for e in sorted(dirs, key=lambda e: e.name.lower())]
        server = self.server

        def done(entries) -> None:
            if self.server is server:
                self._remote_cache[path] = entries
                items = self._remote_children(path)
                if items is not None:
                    self.remote_crumbs.show_items(items)

        run_task(self.ctx.sftp.list_dir, server, path, on_done=done,
                 on_error=lambda e: self.toast(error_text(e), "error"), context=self)
        return None

    def _remote_tabs_changed(self) -> None:
        self._update_commands()

    # -- command bar state -------------------------------------------------------------------------------
    @staticmethod
    def _count_text(total, selected):
        if selected:
            return f"{selected} selected"
        return f"{total} item" if total == 1 else f"{total} items"

    def _update_commands(self, *_args) -> None:
        if not hasattr(self, "rc_download"):
            return
        on = self.server is not None
        lsel = self._local_selected()
        rsel = self._remote_selected() if on else []
        folder = bool(self.local_dir)
        shareable = bool(lsel) or (folder and Path(self.local_dir).parent != Path(self.local_dir))
        listing = not self.icons_mode() and not self.results_mode()
        if self.results_mode():
            total = self.results_tree.topLevelItemCount()
        elif self.icons_mode():
            total = len(self.icon_view.visible_paths())
        elif self.local_search.text().strip():
            total = getattr(self, "_local_matches", 0)
        else:
            total = self.fs_model.rowCount(self.local_view.rootIndex())
        self.local_count.setText(self._count_text(total, len(lsel)))
        self.remote_count.setText(self._count_text(self.remote_proxy.rowCount(), len(rsel)))
        for b, ok in ((self.lc_new, folder), (self.lc_cut, bool(lsel)), (self.lc_copy, bool(lsel)),
                      (self.lc_paste, folder and self._can_paste_local()), (self.lc_rename, len(lsel) == 1),
                      (self.lc_share, shareable), (self.btn_upload, on and bool(self.remote_path) and bool(lsel)),
                      (self.lc_delete, bool(lsel)),
                      (self.lc_sort, listing),
                      (self.rc_new, on), (self.rc_cut, bool(rsel)), (self.rc_copy, bool(rsel)),
                      (self.rc_paste, self._can_paste_remote()), (self.rc_rename, len(rsel) == 1),
                      (self.rc_download, folder and bool(rsel)), (self.rc_chmod, len(rsel) == 1),
                      (self.rc_delete, bool(rsel)),
                      (self.rc_sort, on), (self.rc_view, on), (self.rc_more, on)):
            b.setEnabled(ok)
        back, fwd, up, refresh = self.local_nav
        back.setEnabled(self.local_tabs.can_back())
        fwd.setEnabled(self.local_tabs.can_forward())
        up.setEnabled(folder)
        back, fwd, up, refresh = self.remote_nav
        back.setEnabled(on and self.remote_tabs.can_back())
        fwd.setEnabled(on and self.remote_tabs.can_forward())
        up.setEnabled(on and self.remote_path not in ("", "/"))
        refresh.setEnabled(on)
        self.remote_crumbs.setEnabled(on)
        self.remote_search.setEnabled(on)
        self.remote_tabs.add_btn.setEnabled(on)

    # -- clipboard: Cut / Copy / Paste ---------------------------------------------------------------------
    def clip_set(self, side: str, op: str) -> None:
        """Cut or Copy the selection. Local items also go on the Windows clipboard as files, so they can be
        pasted in File Explorer; remote items are put there as their paths (text)."""
        if side == "local":
            items = self._local_selected()
            if not items:
                return
            md = QMimeData()
            md.setUrls([QUrl.fromLocalFile(p) for p in items])
            md.setData(DROP_EFFECT, (2 if op == "cut" else 1).to_bytes(4, "little"))
            self._clip = {"side": "local", "op": op, "items": items}
            QGuiApplication.clipboard().setMimeData(md)
        else:
            items = self._remote_selected()
            if not items or not self.server:
                return
            text = "\n".join(e.path for e in items)
            self._clip = {"side": "remote", "op": op, "items": items, "server_id": self.server.id, "text": text}
            QGuiApplication.clipboard().setText(text)
        n = len(items)
        self.toast(f"{'Cut' if op == 'cut' else 'Copied'} {n} item{'s' if n != 1 else ''}. Paste with Ctrl+V.", "info")
        self._update_commands()

    def current_clip(self) -> dict | None:
        """What Paste would use: our own Cut/Copy if the clipboard still holds it, else files copied elsewhere
        (for example in File Explorer)."""
        md = QGuiApplication.clipboard().mimeData()
        files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()] if md is not None and md.hasUrls() else []
        if self._clip:
            if self._clip["side"] == "local" and sorted(map(os.path.normcase, files)) == \
                    sorted(map(os.path.normcase, self._clip["items"])):
                return self._clip
            if self._clip["side"] == "remote" and md is not None and md.text() == self._clip["text"]:
                return self._clip
            self._clip = None
        if files:
            effect = bytes(md.data(DROP_EFFECT))[:4]
            move = bool(effect) and int.from_bytes(effect.ljust(4, b"\0"), "little") & 2
            return {"side": "local", "op": "cut" if move else "copy", "items": files, "external": True}
        return None

    def _can_paste_local(self) -> bool:
        clip = self.current_clip()
        if not clip:
            return False
        return clip["side"] == "local" or (self.server is not None and clip.get("server_id") == self.server.id)

    def _can_paste_remote(self) -> bool:
        clip = self.current_clip()
        if not clip or not self.server or not self.remote_path:
            return False
        if clip["side"] == "local":
            return True
        return clip["op"] == "cut" and clip.get("server_id") == self.server.id

    def local_paste(self) -> None:
        clip = self.current_clip()
        if not clip or not self.local_dir:
            return
        if clip["side"] == "remote":
            if not self.server or clip.get("server_id") != self.server.id:
                self.toast("Connect to the server those items came from first.", "warning")
                return
            self._queue_downloads(clip["items"], self.local_dir)
            if clip["op"] == "cut":
                self.toast("Downloading a copy: the originals stay on the server.", "info")
            return
        self.paste_local_files(clip["items"], self.local_dir, move=clip["op"] == "cut")

    def paste_local_files(self, paths: list[str], dest: str, move: bool = False) -> None:
        """Copy (or move) files and folders into ``dest`` in the background. Existing items are never
        replaced without asking; copying into the same folder makes "name - Copy" like Explorer."""
        dest_p = Path(dest)
        plan: list[tuple[Path, Path, bool]] = []
        clashes: list[tuple[Path, Path]] = []
        for s in paths:
            src = Path(s)
            if not src.exists() or (move and _same(src.parent, dest_p)):
                continue
            if src.is_dir() and (_same(src, dest_p) or any(_same(src, p) for p in dest_p.parents)):
                show_error(self, "Cannot paste here", f"{src.name} cannot be pasted into itself.")
                return
            target = dest_p / src.name
            if target.exists():
                if not move and _same(src.parent, dest_p):
                    plan.append((src, unique_name(dest_p, src.name, copy=True), False))
                else:
                    clashes.append((src, target))
                continue
            plan.append((src, target, False))
        if clashes:
            choice = self.ask_conflict([t.name for _s, t in clashes], dest)
            if choice is None:
                return
            for src, target in clashes:
                if choice == "replace":
                    plan.append((src, target, True))
                elif choice == "keep":
                    plan.append((src, unique_name(dest_p, src.name), False))
        if not plan:
            return

        def work() -> list[str]:
            errors = []
            for src, target, replace in plan:
                try:
                    if src.is_dir():
                        if move and not target.exists():
                            shutil.move(str(src), str(target))
                        else:                       # copy, or merge into an existing folder (Replace)
                            shutil.copytree(src, target, dirs_exist_ok=replace)
                            if move:
                                shutil.rmtree(src)
                    elif move:
                        os.replace(src, target) if _same(src.anchor, target.anchor) else shutil.move(str(src), str(target))
                    else:
                        shutil.copy2(src, target)
                except OSError as e:
                    errors.append(f"{src.name}: {e.strerror or e}")
            return errors

        n = len(plan)
        verb = "Moving" if move else "Copying"

        def done(errors: list[str]) -> None:
            if errors:
                show_error(self, f"Some items could not be {'moved' if move else 'copied'}", "\n".join(errors[:10]))
            else:
                self.toast(f"{'Moved' if move else 'Pasted'} {n} item{'s' if n != 1 else ''}", "success")
            if move:
                self._clip = None
                QGuiApplication.clipboard().clear()
            self.local_refresh()

        self.toast(f"{verb} {n} item{'s' if n != 1 else ''}…", "info")
        run_task(work, on_done=done, on_error=lambda e: show_error(self, "Paste failed", e), context=self)

    def ask_conflict(self, names: list[str], dest: str) -> str | None:
        """Explorer's "Replace or skip files": returns "replace", "keep", "skip" or None (cancel)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Replace or skip files")
        box.setText(f"The destination already has {len(names)} item{'s' if len(names) != 1 else ''} "
                    f"with the same name.")
        box.setInformativeText(", ".join(names[:8]) + (" …" if len(names) > 8 else "") + f"\n\nin {dest}")
        replace = box.addButton("Replace", QMessageBox.DestructiveRole)
        keep = box.addButton("Keep both", QMessageBox.AcceptRole)
        skip = box.addButton("Skip these", QMessageBox.RejectRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(keep)
        box.exec()
        return {replace: "replace", keep: "keep", skip: "skip"}.get(box.clickedButton())

    def remote_paste(self) -> None:
        clip = self.current_clip()
        if not clip or not self.server or not self.remote_path:
            return
        if clip["side"] == "local":
            self._queue_uploads(clip["items"], self.remote_path)
            if clip["op"] == "cut":
                self.toast("Uploading a copy: the originals stay on this PC.", "info")
            return
        if clip["op"] != "cut" or clip.get("server_id") != self.server.id:
            self.toast("SFTP cannot copy files on the server. Use Cut to move them, or Download.", "warning")
            return
        here = self.remote_path
        entries = [e for e in clip["items"] if posixpath.dirname(e.path.rstrip("/")) != here]
        inside = [e for e in entries if e.is_dir and (here == e.path or here.startswith(e.path.rstrip("/") + "/"))]
        if inside:
            show_error(self, "Cannot move here", f"{inside[0].name} cannot be moved into itself.")
            return
        existing = {e.name for e in self.remote_model.entries}
        clashes = [e.name for e in entries if e.name in existing]
        if clashes:
            show_error(self, "Already exists", "These names already exist in this folder, so they were not moved:\n"
                       + ", ".join(clashes[:8]))
            entries = [e for e in entries if e.name not in existing]
        if not entries:
            return
        server = self.server

        def move(_server) -> None:
            for e in entries:
                self.ctx.sftp.rename(server, e.path, remote_join(here, e.name))

        self._clip = None
        names = ", ".join(e.name for e in entries[:6])
        self._remote_op(move, success=f"Moved {len(entries)} item(s) here",
                        activity=f"Moved {names} to {here} on {server.name}")

    # -- commands ------------------------------------------------------------------------------------------
    def local_new_file(self) -> None:
        if not self.local_dir:
            self.toast("Open a drive or folder first.", "warning")
            return
        name = ask_text(self, "New text document", f"Create a file in {self.local_dir}", "New Text Document.txt",
                        validator=_valid_name)
        if not name:
            return
        try:
            with open(Path(self.local_dir) / name, "x", encoding="utf-8"):      # "x": never replaces a file
                pass
        except FileExistsError:
            show_error(self, "Could not create file", f"{name} already exists.")
        except OSError as e:
            show_error(self, "Could not create file", str(e))

    def _local_rename_selected(self) -> None:
        sel = self._local_selected()
        if len(sel) == 1:
            self.local_rename(sel[0])

    def _local_delete_selected(self) -> None:
        sel = self._local_selected()
        if sel:
            self.local_delete(sel)

    def _local_share_selected(self) -> None:
        sel = self._local_selected() or ([self.local_dir] if self.local_dir else [])
        if sel:
            self._share_on_lan(sel)

    def _local_copy_path(self) -> None:
        sel = self._local_selected() or ([self.local_dir] if self.local_dir else [])
        if sel:
            self._copy("\n".join(sel))
            self.toast("Path copied", "success")

    def _remote_single(self, fn) -> None:
        sel = self._remote_selected() if self.server else []
        if len(sel) == 1:
            fn(sel[0])

    def _remote_delete_selected(self) -> None:
        sel = self._remote_selected() if self.server else []
        if sel:
            self.remote_delete(sel)

    def _remote_copy_path(self) -> None:
        if not self.server:
            return
        sel = [e.path for e in self._remote_selected()] or [self.remote_path]
        self._copy("\n".join(sel))
        self.toast("Path copied", "success")

    def local_select(self, mode: str) -> None:
        """Select all / none / invert in whichever local view is showing."""
        if self.results_mode():
            for i in range(self.results_tree.topLevelItemCount()):
                it = self.results_tree.topLevelItem(i)
                it.setSelected(mode == "all" or (mode == "invert" and not it.isSelected()))
        elif self.icons_mode():
            if mode == "invert":
                self.icon_view.invert_selection()
            else:
                self.icon_view.select_all(mode == "all")
        else:
            self._select_in(self.local_view, self.fs_model, self.local_view.rootIndex(), mode)

    def remote_select(self, mode: str) -> None:
        if self.server:
            self._select_in(self.remote_view, self.remote_proxy, QModelIndex(), mode)

    @staticmethod
    def _select_in(view, model, root, mode: str) -> None:
        sm = view.selectionModel()
        if mode == "none":
            sm.clearSelection()
            return
        rows = model.rowCount(root)
        if not rows:
            return
        sel = QItemSelection()
        for r in range(rows):
            hidden = view.isRowHidden(r, root) if isinstance(view, QTreeView) else view.isRowHidden(r)
            if not hidden:
                sel.select(model.index(r, 0, root), model.index(r, model.columnCount(root) - 1, root))
        flag = QItemSelectionModel.Toggle if mode == "invert" else QItemSelectionModel.ClearAndSelect
        sm.select(sel, flag | QItemSelectionModel.Rows)

    # -- Sort / View / More menus --------------------------------------------------------------------------
    def _fill_sort_menu(self, menu: QMenu, view, header, columns) -> None:
        menu.clear()
        sec, order = header.sortIndicatorSection(), header.sortIndicatorOrder()
        group = QActionGroup(menu)
        for col, name in columns:
            a = menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(col == sec)
            group.addAction(a)
            a.triggered.connect(lambda _=False, c=col: view.sortByColumn(c, header.sortIndicatorOrder()))
        menu.addSeparator()
        group2 = QActionGroup(menu)
        for o, name in ((Qt.AscendingOrder, "Ascending"), (Qt.DescendingOrder, "Descending")):
            a = menu.addAction(name)
            a.setCheckable(True)
            a.setChecked(o == order)
            group2.addAction(a)
            a.triggered.connect(lambda _=False, o=o: view.sortByColumn(header.sortIndicatorSection(), o))

    def _fill_local_view_menu(self) -> None:
        m = self.local_view_menu
        m.clear()
        group = QActionGroup(m)
        icons_on = self.icons_mode() or (self.results_mode() and self.ctx.settings.get("sftp_local_view") == "icons")
        for text, icon_name, want in (("Details", "list", False), ("Large icons", "grid", True)):
            a = m.addAction(icons.icon(icon_name), text)
            a.setCheckable(True)
            a.setChecked(icons_on == want)
            group.addAction(a)
            a.triggered.connect(lambda _=False, w=want: (self.icons_mode() != w or self.results_mode())
                                and self.toggle_local_view())
        m.addSeparator()
        a = m.addAction("Navigation pane")
        a.setCheckable(True)
        a.setChecked(not self.quick.isHidden())
        a.triggered.connect(self.toggle_quick_access)
        (self.result_columns if self.results_mode() else self.local_columns).add_option(m)
        a = m.addAction("Hidden items")
        a.setCheckable(True)
        a.setChecked(bool(self.ctx.settings.get("sftp_local_show_hidden")))
        a.toggled.connect(self._set_local_hidden)
        m.addSeparator()
        a = m.addAction("Remote pane")
        a.setCheckable(True)
        a.setChecked(not self.remote_pane.isHidden())
        a.triggered.connect(self.toggle_remote)

    def _apply_local_hidden(self, on: bool) -> None:
        flags = QDir.AllEntries | QDir.NoDotAndDotDot | QDir.AllDirs
        self.fs_model.setFilter(flags | QDir.Hidden if on else flags)

    def _set_local_hidden(self, on: bool) -> None:
        self.ctx.settings.set("sftp_local_show_hidden", on)
        self._apply_local_hidden(on)

    def _fill_remote_view_menu(self) -> None:
        m = self.remote_view_menu
        m.clear()
        self.remote_columns.add_option(m)
        a = m.addAction("Hidden items")
        a.setCheckable(True)
        a.setChecked(self.remote_proxy.show_hidden)
        a.toggled.connect(self._toggle_hidden)

    def _fill_local_more(self) -> None:
        m = self.local_more
        m.clear()
        sel = self._local_selected()
        m.addAction("Select all\tCtrl+A", lambda: self.local_select("all"))
        m.addAction("Select none", lambda: self.local_select("none"))
        m.addAction("Invert selection", lambda: self.local_select("invert"))
        m.addSeparator()
        m.addAction("Copy path\tCtrl+Shift+C", self._local_copy_path).setEnabled(bool(sel or self.local_dir))
        one_dir = len(sel) == 1 and Path(sel[0]).is_dir()
        m.addAction("Open in new tab\tCtrl+T", lambda: self.local_tabs.new_tab(sel[0] if one_dir else None))
        pin = sel[0] if one_dir else self.local_dir
        m.addAction("Pin to Quick access", lambda: self.pin_folder(pin)).setEnabled(bool(pin))
        m.addAction(icons.icon("terminal"), "Open terminal here", lambda: self.open_terminal_here("cmd"))
        if self.local_dir:
            name = "File Explorer" if sys.platform == "win32" else "the file manager"
            m.addAction(f"Open in {name}", lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.local_dir)))

    def _fill_remote_more(self) -> None:
        m = self.remote_more
        m.clear()
        sel = self._remote_selected() if self.server else []
        m.addAction("Select all\tCtrl+A", lambda: self.remote_select("all"))
        m.addAction("Select none", lambda: self.remote_select("none"))
        m.addAction("Invert selection", lambda: self.remote_select("invert"))
        m.addSeparator()
        m.addAction("Copy path\tCtrl+Shift+C", self._remote_copy_path)
        one_dir = len(sel) == 1 and (sel[0].is_dir or sel[0].is_link)
        m.addAction("Open in new tab\tCtrl+T", lambda: self.remote_tabs.new_tab(sel[0].path if one_dir else None))
        m.addAction(icons.icon("home"), "Home folder", lambda: self.remote_cd(self.remote_home))
        m.addAction(icons.icon("refresh"), "Refresh\tF5", self.remote_refresh)

    # ------------------------------------------------------------------- transfers
    def upload_selected(self) -> None:
        sel = self._local_selected()
        if sel and self.server:
            self._queue_uploads(sel, self.remote_path)

    def download_selected(self) -> None:
        sel = self._remote_selected()
        if sel:
            self._queue_downloads(sel, self.local_dir)

    def _upload_dropped(self, paths: list[str], target: str) -> None:
        if self.server:
            self._queue_uploads(paths, target or self.remote_path)
        else:
            self.toast("Connect to a server first.", "warning")

    def _download_dropped(self, entries: list[dict], target: str) -> None:
        items = [RemoteEntry(d["name"], d["path"], d["is_dir"], d.get("size", 0), "", "") for d in entries]
        self._queue_downloads(items, target or self.local_dir)

    def _queue_uploads(self, paths: list[str], remote_dir: str) -> None:
        existing = {e.name for e in self.remote_model.entries} if remote_dir == self.remote_path else set()
        clashes = [Path(p).name for p in paths if Path(p).name in existing]
        if clashes and not confirm(self, "Overwrite remote files?",
                                   f"{len(clashes)} item(s) already exist in {remote_dir} and will be overwritten.",
                                   "Overwrite", danger=True, detail=", ".join(clashes[:8])):
            return
        for p in paths:
            src = Path(p)
            self._add_job(TransferJob("upload", str(src), remote_join(remote_dir, src.name), is_dir=src.is_dir(),
                                      size=src.stat().st_size if src.is_file() else 0))

    def _queue_downloads(self, entries: list[RemoteEntry], local_dir: str) -> None:
        if not local_dir:
            self.toast("Open a drive or folder on the left first (not “This PC”), then download.", "warning")
            return
        # Remote names are not trusted as local paths: "C:evil.dll" would leave the folder and "name:x" would
        # write an NTFS alternate data stream. Folders must keep their exact name (get -r), so unsafe ones are
        # skipped; their contents are checked again before the transfer (SFTPService.run_transfer).
        planned: list[tuple[RemoteEntry, Path]] = []
        skipped: list[str] = []
        for e in entries:
            dest = download_target(local_dir, e.name)
            if dest is not None and e.is_dir:
                dest = None if unsafe_local_name(e.name) else dest.parent / e.name
            if dest is None:
                skipped.append(e.name)
            else:
                planned.append((e, dest))
        if skipped:
            self.toast(f"Skipped {len(skipped)} item(s) whose names this PC cannot store safely: "
                       + ", ".join(n[:40] for n in skipped[:5]), "warning")
        clashes = [dest.name for _e, dest in planned if dest.exists()]
        if clashes and not confirm(self, "Overwrite local files?",
                                   f"{len(clashes)} item(s) already exist in {local_dir} and will be overwritten.",
                                   "Overwrite", danger=True, detail=", ".join(clashes[:8])):
            return
        for e, dest in planned:
            self._add_job(TransferJob("download", str(dest), e.path, is_dir=e.is_dir, size=e.size))

    def _add_job(self, job: TransferJob) -> None:
        self._job_seq += 1
        job.id = self._job_seq
        if job.server_id is None:
            job.server_id = self.server.id
        self.jobs.append(job)
        row = TransferRow(job, self.cancel_job)
        self.rows[job.id] = row
        self.transfer_list.insertWidget(self.transfer_list.count() - 1, row)
        self._pump()

    def _pump(self) -> None:
        while self._running < self.MAX_PARALLEL:
            job = next((j for j in self.jobs if j.status == "queued"), None)
            if not job:
                break
            server = self.ctx.servers.get(job.server_id)
            if not server:
                job.status, job.message = "failed", "Server no longer exists"
                self.rows[job.id].refresh()
                continue
            self._running += 1
            job.status = "running"
            self.rows[job.id].refresh()

            def work(progress=None, job=job, server=server) -> TransferJob:
                self.ctx.sftp.run_transfer(server, job, progress or (lambda _job: None))
                return job

            run_task(work, on_progress=self._job_progress, on_done=self._job_done,
                     on_error=lambda e, job=job: self._job_error(job, e), context=self)
        self._update_summary()

    def _job_progress(self, job: TransferJob) -> None:
        row = self.rows.get(job.id)
        if row:
            row.refresh()

    def _job_done(self, job: TransferJob) -> None:
        self._running -= 1
        self._job_progress(job)
        server = self.ctx.servers.get(job.server_id)
        verb = "Uploaded" if job.direction == "upload" else "Downloaded"
        if job.status == "done":
            self.ctx.log_activity("sftp", f"{verb} {job.name} ({job.remote_path}) {'to' if job.direction == 'upload' else 'from'} "
                                          f"{server.name if server else '?'}", server=server)
            if job.direction == "upload" and self.server and posixpath.dirname(job.remote_path) == self.remote_path:
                self.remote_refresh()
            if job.open_after:
                if server:
                    self._start_edit_sync(job, server)
                self._open_downloaded(job.local_path)
        elif job.status == "failed" and not job.edit_sync:
            self.ctx.log_activity("sftp", f"{verb[:-2]} of {job.name} failed: {job.message}", "error", server)
            self.toast(f"Transfer of {job.name} failed: {job.message}", "error")
        if job.edit_sync:
            self._edit_uploaded(job)
        self._pump()

    # -- edit and save back ------------------------------------------------------------------------------
    def _start_edit_sync(self, job: TransferJob, server: Server) -> None:
        """Watch a freshly opened copy; the server version it matches is recorded in the background."""
        f = self.edits.watch(server.id, server.name, job.remote_path, job.local_path, None)
        f.busy = True                   # until the server stamp is known
        run_task(lambda: self.ctx.sftp.remote_stamp(server, job.remote_path),
                 on_done=lambda stamp: self._edit_ready(f, stamp),
                 on_error=lambda _e: self._edit_ready(f, None), context=self)

    def _edit_ready(self, f, stamp) -> None:
        f.remote_stamp = stamp
        f.busy = False
        self._edit_continue(f)

    def _edit_continue(self, f) -> None:
        f.dirty_again = False
        if self.edits.get(f.local_path) is f and f.needs_upload():
            self._edit_saved(f)

    def _edit_saved(self, f) -> None:
        """The local copy was saved: check the server copy has not changed, then upload."""
        if f.busy or self.edits.get(f.local_path) is not f:
            return
        server = self.ctx.servers.get(f.server_id)
        if not server:
            self.edits.unwatch(f.local_path)
            return
        from app.core.edit_sync import local_stamp
        f.busy, f.dirty_again = True, False
        stamp = local_stamp(f.local_path)
        run_task(lambda: self.ctx.sftp.remote_stamp(server, f.remote_path),
                 on_done=lambda remote: self._edit_checked(f, server, stamp, remote),
                 on_error=lambda e: self._edit_failed(f, stamp, error_text(e)), context=self)

    def _edit_checked(self, f, server: Server, stamp, remote) -> None:
        if self.edits.get(f.local_path) is not f:          # stopped syncing meanwhile
            f.busy = False
            return
        question = None
        if f.remote_stamp and remote is None:
            question = ((f"{f.remote_path} is no longer on {f.server_name} (deleted or moved). "
                         "Upload your saved copy to create it again?"), "Upload my copy")
        elif f.remote_stamp and remote != f.remote_stamp:
            question = ((f"{f.remote_path} on {f.server_name} was changed by someone else after you opened it. "
                         "Uploading your saved copy will replace those changes."), "Replace server copy")
        if question and not confirm(self, "File changed on the server", question[0], question[1], danger=True):
            f.busy, f.skipped = False, stamp
            self.toast(f"{f.name} was not uploaded. Your changes are kept in the local copy; "
                       "save again to retry.", "warning")
            return
        job = TransferJob("upload", f.local_path, f.remote_path, size=stamp[1] if stamp else 0, edit_sync=True)
        job.server_id = server.id
        self._edit_jobs[id(job)] = (f, stamp)
        self._add_job(job)

    def _edit_uploaded(self, job: TransferJob) -> None:
        f, stamp = self._edit_jobs.pop(id(job), (None, None))
        if f is None:
            return
        if job.status != "done":
            self._edit_failed(f, stamp, job.message or job.status)
            return
        f.uploads += 1
        self.edits.mark_synced(f, stamp)
        self.toast(f"Saved {f.name} to {f.server_name}", "success")
        server = self.ctx.servers.get(f.server_id)
        if not server:
            self._edit_ready(f, None)
            return
        run_task(lambda: self.ctx.sftp.remote_stamp(server, f.remote_path),
                 on_done=lambda s: self._edit_ready(f, s),
                 on_error=lambda _e: self._edit_ready(f, None), context=self)

    def _edit_failed(self, f, stamp, message: str) -> None:
        f.busy, f.skipped = False, stamp            # no retry loop: the next save tries again
        self.ctx.log_activity("sftp", f"Saving {f.remote_path} back to {f.server_name} failed: {message}", "error",
                              self.ctx.servers.get(f.server_id))
        self.toast(f"Could not save {f.name} to {f.server_name}: {message}. Save again to retry.", "error")

    def stop_edit_sync(self, local_path: str) -> None:
        f = self.edits.unwatch(local_path)
        if f:
            self.toast(f"Stopped syncing {f.name}. Later saves stay on this PC.", "info")

    def _sync_edits_button(self) -> None:
        n = len(self.edits.files())
        self.btn_edits.setVisible(n > 0)
        self.btn_edits.setText(f"Editing {n} file{'s' if n != 1 else ''}")

    def _show_edits_menu(self) -> None:
        from app.core import file_open
        m = QMenu(self)
        for f in self.edits.files():
            sub_menu = m.addMenu(f"{f.name}  ·  {f.server_name}")
            sub_menu.setToolTipsVisible(True)
            info = sub_menu.addAction(f"{f.remote_path}  ({f.uploads} upload{'s' if f.uploads != 1 else ''})")
            info.setEnabled(False)
            sub_menu.addAction("Open", lambda p=f.local_path: self._open_downloaded(p))
            sub_menu.addAction("Show in File Explorer", lambda p=f.local_path: file_open.show_in_explorer(p))
            sub_menu.addSeparator()
            sub_menu.addAction("Stop syncing", lambda p=f.local_path: self.stop_edit_sync(p))
        m.addSeparator()
        m.addAction("Stop syncing all", self._stop_all_edits)
        m.exec(self.btn_edits.mapToGlobal(self.btn_edits.rect().bottomLeft()))

    def _stop_all_edits(self) -> None:
        self.edits.clear()
        self.toast("Stopped syncing opened files.", "info")

    def _open_downloaded(self, path: str) -> None:
        from app.core import file_open
        if file_open.is_executable(path):
            # Never run a program or script that came from a server automatically.
            file_open.show_in_explorer(path)
            self.toast(f"{Path(path).name} is a program or script, so it was not opened. It is selected in "
                       "File Explorer.", "warning")
        elif not file_open.open_with_default_app(path):
            file_open.show_in_explorer(path)
            self.toast(f"Windows has no app for {Path(path).name}; it is selected in File Explorer.", "warning")

    def _job_error(self, job: TransferJob, e: BaseException) -> None:
        job.status, job.message = "failed", error_text(e)
        self._job_done(job)

    def cancel_job(self, job: TransferJob) -> None:
        if job.status == "queued":
            job.status, job.message = "cancelled", "Cancelled"
            self.rows[job.id].refresh()
            self._update_summary()
        elif job.status == "running":
            job.cancel_event.set()

    def clear_finished(self) -> None:
        for job in [j for j in self.jobs if j.status in ("done", "failed", "cancelled")]:
            row = self.rows.pop(job.id)
            row.deleteLater()
            self.jobs.remove(job)
        self._update_summary()

    def _update_summary(self) -> None:
        active = sum(1 for j in self.jobs if j.status in ("queued", "running"))
        done = sum(1 for j in self.jobs if j.status == "done")
        failed = sum(1 for j in self.jobs if j.status == "failed")
        cancelled = len(self.jobs) - active - done - failed
        empty = not self.jobs
        first_job = self.queue_toggle.isHidden()
        self.queue_toggle.setVisible(not empty)
        self.clear_jobs.setVisible(not empty)
        if empty or first_job:
            self._show_queue(not empty)
        self.clear_jobs.setEnabled(len(self.jobs) > active)
        counts = ((active, "active"), (done, "completed"), (failed, "failed"), (cancelled, "cancelled"))
        self.transfer_summary.setText("Drag files between panes to start a transfer" if empty else
                                      "  ·  ".join(f"{n} {name}" for n, name in counts if n))

    def shutdown(self) -> None:
        self._stop_search()
        self.edits.clear()
        for j in self.jobs:
            if j.status in ("queued", "running"):
                j.cancel_event.set()
                j.status = "cancelled" if j.status == "queued" else j.status


