"""Windows 11 File Explorer-style chrome for the SFTP page: folder tabs, a breadcrumb address bar and a
command bar. The widgets know nothing about files; the page supplies paths, titles and actions."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMenu,
    QSizePolicy,
    QTabBar,
    QToolButton,
    QWidget,
)

from app.ui.components.widgets import set_icon

Crumb = tuple[str, str]                                    # (label, path)
ChildProvider = Callable[[str], "list[tuple[str, str, QIcon | None]] | None"]


# ----------------------------------------------------------------------------------------- breadcrumb
class BreadcrumbBar(QFrame):
    """Clickable path segments; click the empty space (or F4 / Ctrl+L) to type a path instead."""

    navigate = Signal(str)       # a crumb or a folder from a chevron menu was clicked
    submitted = Signal(str)      # a typed path, Enter pressed

    def __init__(self, root_icon: str, children: ChildProvider | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Breadcrumb")
        self.setCursor(Qt.IBeamCursor)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(125)
        self._children = children
        self._crumbs: list[Crumb] = []
        self._items: list[Crumb] = []
        self._text = ""
        self._widgets: list[tuple[QToolButton, QToolButton]] = []
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 1, 4, 1)
        lay.setSpacing(0)
        self.root_btn = QToolButton()
        self.root_btn.setObjectName("Crumb")
        self.root_btn.setCursor(Qt.PointingHandCursor)
        set_icon(self.root_btn, root_icon, "muted", 16)
        self.root_btn.clicked.connect(lambda: self._crumbs and self.navigate.emit(self._crumbs[0][1]))
        lay.addWidget(self.root_btn)
        self.overflow = QToolButton()
        self.overflow.setObjectName("CrumbChevron")
        self.overflow.setText("«")
        self.overflow.setToolTip("More folders in the path")
        self.overflow.setPopupMode(QToolButton.InstantPopup)
        self.overflow.setMenu(QMenu(self.overflow))
        self.overflow.hide()
        lay.addWidget(self.overflow)
        self._crumb_box = QWidget()
        self._crumb_lay = QHBoxLayout(self._crumb_box)
        self._crumb_lay.setContentsMargins(0, 0, 0, 0)
        self._crumb_lay.setSpacing(0)
        lay.addWidget(self._crumb_box)
        lay.addStretch(1)
        self.edit = QLineEdit()
        self.edit.setObjectName("BreadcrumbEdit")
        self.edit.hide()
        self.edit.returnPressed.connect(self._submit)
        self.edit.installEventFilter(self)
        lay.addWidget(self.edit, 1)

    # -- content ----------------------------------------------------------------------------------
    def set_crumbs(self, crumbs: list[Crumb], text: str) -> None:
        """``crumbs[0]`` is the root (shown as the icon); ``text`` is what the edit box shows."""
        self._crumbs = list(crumbs)
        self._text = text
        self.edit.setText(text)
        while self._crumb_lay.count():
            w = self._crumb_lay.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self._widgets = []
        root_label, root_path = crumbs[0] if crumbs else ("", "")
        self.root_btn.setToolTip(root_label)
        items = crumbs[1:] if len(crumbs) > 1 else list(crumbs)
        self._root_chevron = self._chevron(root_path) if len(crumbs) > 1 else None
        if self._root_chevron:
            self._crumb_lay.addWidget(self._root_chevron)
        for lbl, path in items:
            btn = QToolButton()
            btn.setObjectName("Crumb")
            btn.setText(lbl)
            btn.setToolTip(path or lbl)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, p=path: self.navigate.emit(p))
            chev = self._chevron(path)
            self._crumb_lay.addWidget(btn)
            self._crumb_lay.addWidget(chev)
            self._widgets.append((btn, chev))
        self._items = items
        self._fit()

    def _chevron(self, path: str) -> QToolButton:
        b = QToolButton()
        b.setObjectName("CrumbChevron")
        b.setCursor(Qt.PointingHandCursor)
        set_icon(b, "chevron-right", "subtle", 12)
        b.setToolTip("Folders")
        b.clicked.connect(lambda _=False, p=path, w=b: self._show_children(p, w))
        return b

    def _show_children(self, path: str, anchor: QWidget) -> None:
        self._anchor = anchor
        items = self._children(path) if self._children else None
        if items is not None:                 # None: the provider is still loading and calls show_items later
            self.show_items(items)

    def show_items(self, items: list[tuple[str, str, QIcon | None]]) -> None:
        """Pop up a folder menu under the chevron that was clicked last."""
        anchor = getattr(self, "_anchor", None)
        if anchor is None or not anchor.isVisible():
            return
        m = QMenu(self)
        for name, child, icon in items[:300]:
            a = m.addAction(icon, name) if icon else m.addAction(name)
            a.triggered.connect(lambda _=False, c=child: self.navigate.emit(c))
        if not items:
            m.addAction("No folders").setEnabled(False)
        m.exec(anchor.mapToGlobal(QPoint(0, anchor.height())))

    def _fit(self) -> None:
        """Hide the leading crumbs that do not fit and list them in the « menu, like Explorer."""
        if not self._widgets:
            self.overflow.hide()
            return
        self._widgets[-1][0].setText(self._items[-1][0])
        widths = [b.sizeHint().width() + c.sizeHint().width() for b, c in self._widgets]
        prefix = self._root_chevron.sizeHint().width() if self._root_chevron else 0
        avail = self.width() - self.root_btn.sizeHint().width() - 12 - prefix
        total, first = sum(widths), 0
        while first < len(widths) - 1 and total > avail:
            total -= widths[first]
            first += 1
        if self._root_chevron:
            self._root_chevron.setVisible(first == 0)
        if first:
            avail += prefix - self.overflow.sizeHint().width()
        for i, (b, c) in enumerate(self._widgets):
            if i == len(widths) - 1:
                # Elide a long leaf instead of forcing the whole splitter wider.
                room = avail - (total - widths[i]) - c.sizeHint().width()
                b.setText(b.fontMetrics().elidedText(self._items[i][0], Qt.ElideMiddle, max(24, room - 16)))
            b.setVisible(i >= first and not self.editing)
            c.setVisible(i >= first and not self.editing)
        menu = self.overflow.menu()
        menu.clear()
        hidden = self._items[:first]
        for lbl, path in reversed(hidden):
            menu.addAction(lbl, lambda p=path: self.navigate.emit(p))
        self.overflow.setVisible(first > 0 and not self.editing)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    # -- typing a path ----------------------------------------------------------------------------
    @property
    def editing(self) -> bool:
        return not self.edit.isHidden()

    def start_edit(self) -> None:
        self._crumb_box.hide()
        self.overflow.hide()
        self.edit.show()
        self.edit.setFocus(Qt.ShortcutFocusReason)
        self.edit.selectAll()

    def finish_edit(self) -> None:
        if not self.editing:
            return
        self.edit.hide()
        self._crumb_box.show()
        self._fit()

    def _submit(self) -> None:
        text = self.edit.text().strip()
        self.finish_edit()
        self.submitted.emit(text)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton and not self.editing:
            self.start_edit()
        super().mousePressEvent(e)

    def eventFilter(self, obj, e) -> bool:
        if obj is self.edit:
            if e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape:
                self.edit.setText(self._text)
                self.finish_edit()
                return True
            if e.type() == QEvent.FocusOut:
                self.finish_edit()
        return super().eventFilter(obj, e)


# ----------------------------------------------------------------------------------------- tabs
@dataclass
class TabState:
    path: str | None = None
    back: list[str] = field(default_factory=list)
    forward: list[str] = field(default_factory=list)


class FolderTabs(QWidget):
    """A tab per open folder, each with its own Back/Forward history.

    The page navigates with its own function (``go``); after every successful navigation it calls
    :meth:`visited`, which records history for the current tab and updates its title.
    """

    changed = Signal()           # current tab, its path or its history changed

    MAX_HISTORY = 50

    def __init__(self, go: Callable[[str], None], title: Callable[[str | None], str], icon: str,
                 home: Callable[[], str | None], parent: QWidget | None = None):
        super().__init__(parent)
        self._go, self._title, self._icon, self._home = go, title, icon, home
        self._states: dict[int, TabState] = {}
        self._seq = 0
        self._pending: tuple[str, str] | None = None
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.bar = QTabBar()
        self.bar.setObjectName("FolderTabs")
        self.bar.setDocumentMode(True)
        self.bar.setExpanding(False)
        self.bar.setMovable(True)
        self.bar.setTabsClosable(True)
        self.bar.setElideMode(Qt.ElideRight)
        self.bar.setUsesScrollButtons(True)
        self.bar.setDrawBase(False)
        self.bar.currentChanged.connect(self._switched)
        self.bar.tabCloseRequested.connect(self.close_tab)
        self.bar.setContextMenuPolicy(Qt.CustomContextMenu)
        self.bar.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.bar, 0, Qt.AlignBottom)
        self.add_btn = QToolButton()
        self.add_btn.setObjectName("NewTab")
        self.add_btn.setToolTip("Add new tab (Ctrl+T)")
        self.add_btn.setCursor(Qt.PointingHandCursor)
        set_icon(self.add_btn, "plus", "muted", 16)
        self.add_btn.clicked.connect(lambda: self.new_tab())
        lay.addWidget(self.add_btn, 0, Qt.AlignVCenter)
        lay.addStretch(1)

    # -- state ------------------------------------------------------------------------------------
    @property
    def state(self) -> TabState:
        i = self.bar.currentIndex()
        return self._states[self.bar.tabData(i)] if i >= 0 else TabState()

    def paths(self) -> list[str | None]:
        return [self._states[self.bar.tabData(i)].path for i in range(self.bar.count())]

    def can_back(self) -> bool:
        return bool(self.state.back)

    def can_forward(self) -> bool:
        return bool(self.state.forward)

    # -- tabs -------------------------------------------------------------------------------------
    def _add(self, path: str | None, select: bool = True, at: int | None = None) -> int:
        self._seq += 1
        self._states[self._seq] = TabState(path)
        index = self.bar.insertTab(self.bar.count() if at is None else at, self._title(path))
        self.bar.setTabData(index, self._seq)
        from app.ui.components import icons
        self.bar.setTabIcon(index, icons.icon(self._icon, None, 16))
        self.bar.setTabToolTip(index, path or "")
        self._sync_close_buttons()
        if select:
            self.bar.setCurrentIndex(index)
        return index

    def new_tab(self, path: str | None = None) -> None:
        """Open ``path`` (default: the home folder) in a new tab after the current one."""
        target = path if path is not None else self._home()
        self._add(None, select=False, at=self.bar.currentIndex() + 1)
        self.bar.setCurrentIndex(self.bar.currentIndex() + 1)
        if target is not None:
            self._go(target)

    def reset(self, paths: list[str | None], current: int = 0) -> None:
        """Replace all tabs (used on start-up, connect and disconnect)."""
        self.bar.blockSignals(True)
        while self.bar.count():
            self.bar.removeTab(0)
        self._states.clear()
        for p in paths or [None]:
            self._add(p, select=False)
        self.bar.setCurrentIndex(max(0, min(current, self.bar.count() - 1)))
        self.bar.blockSignals(False)
        self._sync_close_buttons()
        self.changed.emit()

    def close_tab(self, index: int) -> None:
        if self.bar.count() <= 1:
            return
        self._states.pop(self.bar.tabData(index), None)
        self.bar.removeTab(index)          # currentChanged navigates to the neighbouring tab
        self._sync_close_buttons()
        self.changed.emit()

    def close_current(self) -> None:
        self.close_tab(self.bar.currentIndex())

    def _close_others(self, keep: int) -> None:
        for i in reversed(range(self.bar.count())):
            if i != keep:
                self._states.pop(self.bar.tabData(i), None)
                self.bar.removeTab(i)
        self._sync_close_buttons()
        self.changed.emit()

    def _close_right(self, index: int) -> None:
        for i in reversed(range(index + 1, self.bar.count())):
            self._states.pop(self.bar.tabData(i), None)
            self.bar.removeTab(i)
        self._sync_close_buttons()
        self.changed.emit()

    def next_tab(self, step: int = 1) -> None:
        if self.bar.count() > 1:
            self.bar.setCurrentIndex((self.bar.currentIndex() + step) % self.bar.count())

    def _sync_close_buttons(self) -> None:
        only = self.bar.count() <= 1
        for i in range(self.bar.count()):
            b = self.bar.tabButton(i, QTabBar.RightSide)
            if b is not None:
                b.setVisible(not only)

    def _switched(self, index: int) -> None:
        if index < 0:
            return
        path = self.state.path
        self.changed.emit()
        if path is not None:
            self._go(path)

    def _menu(self, pos) -> None:
        index = self.bar.tabAt(pos)
        if index < 0:
            return
        m = QMenu(self)
        path = self._states[self.bar.tabData(index)].path
        m.addAction("New tab", lambda: self.new_tab())
        a = m.addAction("Duplicate tab", lambda: (self.bar.setCurrentIndex(index), self.new_tab(path)))
        a.setEnabled(path is not None)
        m.addSeparator()
        for text, fn, ok in (("Close tab", lambda: self.close_tab(index), self.bar.count() > 1),
                             ("Close other tabs", lambda: self._close_others(index), self.bar.count() > 1),
                             ("Close tabs to the right", lambda: self._close_right(index),
                              index < self.bar.count() - 1)):
            m.addAction(text, fn).setEnabled(ok)
        m.exec(self.bar.mapToGlobal(pos))

    # -- history ------------------------------------------------------------------------------------
    def back(self) -> None:
        st = self.state
        if st.back:
            self._pending = ("back", st.back[-1])
            self._go(st.back[-1])

    def forward(self) -> None:
        st = self.state
        if st.forward:
            self._pending = ("forward", st.forward[-1])
            self._go(st.forward[-1])

    def cancel_pending(self) -> None:
        """Navigation failed (folder gone, server error): keep the history as it was."""
        self._pending = None

    def visited(self, path: str) -> None:
        st = self.state
        pending, self._pending = self._pending, None
        if path != st.path:
            if pending == ("back", path) and st.back and st.back[-1] == path:
                st.back.pop()
                if st.path is not None:
                    st.forward.append(st.path)
            elif pending == ("forward", path) and st.forward and st.forward[-1] == path:
                st.forward.pop()
                if st.path is not None:
                    st.back.append(st.path)
            elif st.path is not None:
                st.back.append(st.path)
                st.forward.clear()
            del st.back[:-self.MAX_HISTORY]
            st.path = path
        i = self.bar.currentIndex()
        if i >= 0:
            self.bar.setTabText(i, self._title(path))
            self.bar.setTabToolTip(i, path)
        self.changed.emit()


# ----------------------------------------------------------------------------------------- command bar
class CommandBar(QFrame):
    """Explorer's command bar: text+icon buttons that collapse to icons when the pane gets narrow."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("CommandBar")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.lay = QHBoxLayout(self)
        self.lay.setContentsMargins(4, 2, 4, 2)
        self.lay.setSpacing(2)
        self._texted: list[QToolButton] = []

    def add(self, icon: str, tooltip: str, on_click: Callable[[], None] | None = None, text: str = "",
            menu: QMenu | None = None, role: str = "muted") -> QToolButton:
        b = QToolButton()
        b.setCursor(Qt.PointingHandCursor)
        b.setToolTip(tooltip)
        set_icon(b, icon, role, 16)
        if text:
            b.setText(text)
            b.setProperty("fullText", text)
            b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            self._texted.append(b)
        if menu is not None:
            if text:                       # "New ⌄", "Sort ⌄", "View ⌄"; the icon-only "⋯" has no chevron
                b.setObjectName("CmdMenu")
            b.setMenu(menu)
            b.setPopupMode(QToolButton.InstantPopup)
        elif on_click:
            b.clicked.connect(lambda _=False: on_click())
        self.lay.addWidget(b)
        return b

    def separator(self) -> None:
        s = QFrame()
        s.setObjectName("CmdSep")
        s.setFixedSize(1, 22)
        self.lay.addWidget(s)

    def stretch(self) -> None:
        self.lay.addStretch(1)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._compact(False)
        if self.lay.sizeHint().width() > self.width():
            self._compact(True)

    def _compact(self, on: bool) -> None:
        for b in self._texted:
            b.setToolButtonStyle(Qt.ToolButtonIconOnly if on else Qt.ToolButtonTextBesideIcon)
