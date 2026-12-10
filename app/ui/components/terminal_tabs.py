"""Terminal tab bar with user names and colours.

* Double-click a tab (or right-click → Rename…) to edit its name in place; Enter saves, Esc cancels.
* Right-click → Colour to mark a tab (e.g. red for production). Coloured tabs get a stripe on top
  and a light tint; the colour is stored on the tab and travels with it when tabs are moved.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QColorDialog, QLineEdit, QMenu, QTabBar

from app.ui.components import icons
from app.ui.themes import theme

TAB_COLORS: list[tuple[str, str]] = [
    ("Red", "#e5484d"), ("Orange", "#f76b15"), ("Yellow", "#e2b714"), ("Green", "#30a46c"),
    ("Teal", "#12a594"), ("Blue", "#3b82f6"), ("Purple", "#8e4ec6"), ("Pink", "#d6409f"),
]
COLOR_ROLE = Qt.UserRole + 41

_TYPE_ICON = {"cmd": "terminal", "powershell": "terminal", "pwsh": "terminal", "ssh": "server", "adb": "smartphone"}
_STATE_ROLE = {"connected": "success", "connecting": "warning", "error": "danger",
               "online": "success", "offline": "danger"}


def session_icon(kind: str, state: str, size: int = 16) -> QIcon:
    """A tab icon combining the shell-type glyph with a small status dot (type + running state)."""
    pal = theme.current()
    type_name = _TYPE_ICON.get(kind, "terminal")
    dot = QColor(getattr(pal, _STATE_ROLE.get(state, "muted"), pal.muted))
    phys = size * 2
    px = QPixmap(phys, phys)
    px.setDevicePixelRatio(2.0)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    p.drawPixmap(0, 0, icons.pixmap(type_name, pal.muted, size))
    p.setPen(Qt.NoPen)
    p.setBrush(dot)
    r = max(2.5, size * 0.2)
    p.drawEllipse(QPointF(size - r, size - r), r, r)
    p.end()
    return QIcon(px)


def _swatch(color: str):
    from PySide6.QtGui import QIcon, QPixmap
    px = QPixmap(14, 14)
    px.fill(Qt.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawEllipse(1, 1, 12, 12)
    p.end()
    return QIcon(px)


class TerminalTabBar(QTabBar):
    rename_committed = Signal(int, str)      # index, new name ("" = automatic name)
    color_changed = Signal(int, str)         # index, colour ("" = none)
    duplicate_requested = Signal(int)
    close_others_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._editor: QLineEdit | None = None
        self._edit_index = -1
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    # -- colours ------------------------------------------------------------------------------------
    def tab_color(self, index: int) -> str:
        return self.tabData(index) or "" if 0 <= index < self.count() else ""

    def set_tab_color(self, index: int, color: str) -> None:
        self.setTabData(index, color or None)
        self.update()

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for i in range(self.count()):
            color = self.tabData(i)
            if not color:
                continue
            # The pill drawn by the stylesheet sits inside the tab rect (margin: right 6 px, bottom 8 px).
            r = QRectF(self.tabRect(i)).adjusted(0.5, 0.5, -6.5, -8.5)
            pill = QPainterPath()
            pill.addRoundedRect(r, 9, 9)
            tint = QColor(color)
            tint.setAlpha(70 if i == self.currentIndex() else 40)
            p.fillPath(pill, tint)
            bar = QPainterPath()
            bar.addRoundedRect(QRectF(r.left() + 8, r.bottom() - 3, r.width() - 16, 3), 1.5, 1.5)
            p.fillPath(bar, QColor(color))
        p.end()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MiddleButton:
            i = self.tabAt(e.position().toPoint())
            if i >= 0:
                self.tabCloseRequested.emit(i)
                return
        super().mouseReleaseEvent(e)

    # -- inline rename --------------------------------------------------------------------------------
    def mouseDoubleClickEvent(self, e) -> None:
        i = self.tabAt(e.position().toPoint())
        if i >= 0:
            self.start_rename(i)
        else:
            super().mouseDoubleClickEvent(e)

    def start_rename(self, index: int) -> None:
        self._finish(commit=False)
        r = self.tabRect(index)
        ed = QLineEdit(self)
        ed.setObjectName("TabRenameEditor")
        ed.setMaxLength(60)
        ed.setText(self._plain_text(index))
        ed.selectAll()
        ed.setGeometry(r.adjusted(6, 4, -6, -4))
        ed.installEventFilter(self)
        ed.returnPressed.connect(lambda: self._finish(commit=True))
        ed.editingFinished.connect(lambda: self._finish(commit=True))
        self._editor, self._edit_index = ed, index
        ed.show()
        ed.setFocus()

    def _plain_text(self, index: int) -> str:
        text = self.tabText(index)
        return text.split("  ⧉")[0]

    def eventFilter(self, obj, ev) -> bool:
        if obj is self._editor and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
            self._finish(commit=False)
            return True
        return super().eventFilter(obj, ev)

    def _finish(self, commit: bool) -> None:
        ed, idx = self._editor, self._edit_index
        if ed is None:
            return
        self._editor, self._edit_index = None, -1
        text = ed.text().strip()
        ed.hide()
        ed.deleteLater()
        if commit and 0 <= idx < self.count():
            self.rename_committed.emit(idx, text)

    # -- context menu ----------------------------------------------------------------------------------
    def _menu(self, pos) -> None:
        i = self.tabAt(pos)
        if i < 0:
            return
        m = QMenu(self)
        m.addAction("Rename…", lambda: self.start_rename(i))
        m.addAction("Reset name", lambda: self.rename_committed.emit(i, ""))
        colors = m.addMenu("Colour")
        current = self.tab_color(i)
        for name, hexv in TAB_COLORS:
            a = colors.addAction(_swatch(hexv), name, lambda h=hexv: self._set_color(i, h))
            a.setCheckable(True)
            a.setChecked(current.lower() == hexv.lower())
        colors.addSeparator()
        colors.addAction("Custom…", lambda: self._custom_color(i))
        none = colors.addAction("None", lambda: self._set_color(i, ""))
        none.setEnabled(bool(current))
        m.addSeparator()
        m.addAction("Duplicate tab", lambda: self.duplicate_requested.emit(i))
        others = m.addAction("Close other tabs", lambda: self.close_others_requested.emit(i))
        others.setEnabled(self.count() > 1)
        m.exec(self.mapToGlobal(pos))

    def _set_color(self, index: int, color: str) -> None:
        self.set_tab_color(index, color)
        self.color_changed.emit(index, color)

    def _custom_color(self, index: int) -> None:
        c = QColorDialog.getColor(QColor(self.tab_color(index) or "#3b82f6"), self, "Tab colour")
        if c.isValid():
            self._set_color(index, c.name())
