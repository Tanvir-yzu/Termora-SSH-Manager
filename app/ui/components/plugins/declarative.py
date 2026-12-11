"""Renders a validated declarative plugin spec (app/plugins/ui_protocol.py) with Termora's own widgets.

The plugin never receives a widget: user actions come back as ``event(element_id, event, values)`` where
values are the current input values of the panel (inputs, text areas, selects, checked checklist items).
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui.components.widgets import button, label

_LEVEL_ROLE = {"info": "badge", "success": "badge-success", "warning": "badge-warning", "error": "badge-danger",
               "running": "badge-accent"}
_TAB_MARK = {"queued": "○", "running": "◐", "ok": "✓", "failed": "✗", "cancelled": "■", "": ""}
_FIELDS = ("input", "select", "textarea", "checklist")
_GROWS = ("outputs", "textarea", "checklist")
_NO_ALIGN = Qt.AlignmentFlag(0)
# Heights come from the widget's own font, never a fixed pixel value, so text is never cut off at Windows
# display scaling (125%, 150%) or with a larger font. FIELD_PAD covers the theme's padding (7px top and
# bottom), the border and a little room for descenders.
FIELD_PAD = 18
LIST_ROWS = 4.5             # a checklist shows four and a half rows before it scrolls (the half shows there is more)
SHORT_CHARS = 9             # an input with size="short" (a port, a count) is about this many characters wide


def field_height(w: QWidget) -> int:
    """The smallest height at which a one-line field shows its whole text in its current font."""
    w.ensurePolished()
    return max(w.sizeHint().height(), w.fontMetrics().height() + FIELD_PAD)


def list_height(lst: QListWidget, rows: float = LIST_ROWS) -> int:
    """Room for ``rows`` checklist rows (the theme pads each item 6px top and bottom; the tick box is 17px)."""
    lst.ensurePolished()
    row = max(lst.fontMetrics().height(), 17) + 14
    return int(row * rows) + 2 * lst.frameWidth() + 4


def short_width(w: QWidget) -> int:
    w.ensurePolished()
    return w.fontMetrics().horizontalAdvance("0" * SHORT_CHARS) + 2 * 10 + 4    # theme padding 10px each side


class _WrapRow(QWidget):
    """A row that keeps its children side by side while they fit and wraps when the panel is narrow.

    Fields (with any button beside them) stack one under the other; a row of only buttons goes into as many
    equal columns as fit (5 buttons become 3 + 2, then 2 + 2 + 1, then one per line).
    """
    SPACING = 10
    SLACK = 16          # extra width needed before going back to more columns, so the row doesn't flicker

    def __init__(self) -> None:
        super().__init__()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(self.SPACING)
        self._grid.setVerticalSpacing(8)
        self._items: list[tuple[QWidget, int, Qt.AlignmentFlag]] = []
        self._buttons_only = False
        self._cols = 0

    def add(self, w: QWidget, stretch: int = 0, align: Qt.AlignmentFlag = _NO_ALIGN) -> None:
        self._items.append((w, stretch, align))

    def finish(self, buttons_only: bool = False) -> None:
        self._buttons_only = buttons_only
        self._place(len(self._items))

    def columns(self) -> int:
        return self._cols

    READABLE_CHARS = 14     # a field that shares a row stacks before it gets narrower than this many characters

    def _min_width(self, w: QWidget, stretch: int) -> int:
        hint = w.minimumSizeHint() if stretch else w.sizeHint()     # fixed-size items keep their own width
        width = max(hint.width(), w.minimumWidth())
        if stretch and len(self._items) > 1:
            width = max(width, w.fontMetrics().horizontalAdvance("0" * self.READABLE_CHARS) + 44)
        return min(width, w.maximumWidth())

    def _need(self, cols: int) -> int:
        if not self._items:
            return 0
        if self._buttons_only:
            widest = max(w.sizeHint().width() for w, _s, _a in self._items)
            return cols * widest + (cols - 1) * self.SPACING
        if cols == 1:
            return max(self._min_width(w, s) for w, s, _a in self._items)
        return sum(self._min_width(w, s) for w, s, _a in self._items) + (len(self._items) - 1) * self.SPACING

    def _columns_for(self, width: int) -> int:
        n = len(self._items)
        options = range(n, 0, -1) if self._buttons_only else (n, 1)
        for cols in options:
            slack = self.SLACK if cols > self._cols else 0
            if self._need(cols) + slack <= width:
                return cols
        return 1

    def _place(self, cols: int) -> None:
        cols = max(1, cols)
        for w, _s, _a in self._items:
            self._grid.removeWidget(w)
        for c in range(max(self._cols, len(self._items))):
            self._grid.setColumnStretch(c, 0)
        single_line = cols >= len(self._items)
        for i, (w, stretch, align) in enumerate(self._items):
            r, c = divmod(i, cols)
            # wrapped, every item fills its cell (a button that kept its own size beside a field included);
            # side by side, each item goes back to its own size policy
            if w.property("_row_policy") is None:
                w.setProperty("_row_policy", int(w.sizePolicy().horizontalPolicy().value))
            policy = QSizePolicy.Policy(w.property("_row_policy")) if single_line else QSizePolicy.Expanding
            w.setSizePolicy(policy, w.sizePolicy().verticalPolicy())
            # stacked, a button beside a field no longer needs to line up with the field's bottom edge
            self._grid.addWidget(w, r, c, align if single_line else _NO_ALIGN)
            if single_line:
                self._grid.setColumnStretch(c, stretch)
        if not single_line:
            for c in range(cols):
                self._grid.setColumnStretch(c, 1)
        self._cols = cols

    def minimumSizeHint(self) -> QSize:
        # as narrow as the widest single item: the row wraps instead of pushing the panel wider than the window
        return QSize(self._need(1), super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:
        cols = self._columns_for(event.size().width())
        if cols != self._cols:
            self._place(cols)
        super().resizeEvent(event)


class DeclarativeView(QWidget):
    event = Signal(str, str, dict)          # element id, event, values

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.elements: dict[str, tuple[str, QWidget]] = {}
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        # A long panel scrolls instead of squeezing every field to a sliver.
        self._scroll = QScrollArea()
        self._scroll.setObjectName("PluginPanelScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        # rows wrap to fit the width; a horizontal bar appears only if the window is narrower than one field
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._scroll.setStyleSheet("QScrollArea#PluginPanelScroll, QWidget#PluginPanelBody "
                                   "{ background: transparent; border: none; }")
        self._outer.addWidget(self._scroll, 1)
        self._root: QWidget | None = None

    # -- building -----------------------------------------------------------------------------------------
    def render(self, spec: dict) -> None:
        if self._root is not None:
            self._root.setParent(None)
            self._root.deleteLater()
        self.elements.clear()
        self._root = self._build(spec)
        self._root.setObjectName("PluginPanelBody")
        if self._root.layout() is not None:
            self._root.layout().setContentsMargins(0, 0, 12, 4)     # room for the scroll bar
        self._scroll.setWidget(self._root)

    def _build(self, node: dict) -> QWidget:
        kind = node["type"]
        eid = node.get("id")
        w: QWidget
        if kind == "row":
            w = _WrapRow()
            children = node.get("children", [])
            has_field = any(c["type"] in _FIELDS for c in children)
            for child in children:
                cw = self._build(child)
                if has_field and child["type"] in _FIELDS:
                    # fields share the width; a short field (a port) keeps its own size
                    w.add(cw, 0 if child.get("size") == "short" else 1)
                elif has_field:
                    # a button beside a field keeps its own size and lines up with the field
                    if child["type"] == "button":
                        cw.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
                    w.add(cw, 0, Qt.AlignBottom)
                else:
                    w.add(cw, 1)
            w.finish(buttons_only=bool(children) and all(c["type"] == "button" for c in children))
        elif kind == "column":
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(8)
            stretchy = False
            for child in node.get("children", []):
                cw = self._build(child)
                grows = child["type"] in _GROWS or (child["type"] == "row" and any(
                    c["type"] in _GROWS for c in child.get("children", [])))
                stretchy = stretchy or grows
                lay.addWidget(cw, 1 if grows else 0)
            if not stretchy:
                lay.addStretch(1)  # keep short panels at the top instead of spreading them over the page
        elif kind == "heading":
            w = label(node.get("text", ""), "h2")
        elif kind == "text":
            w = label(node.get("text", ""), {"muted": "muted", "subtle": "subtle", "mono": "mono"}.get(
                node.get("style") or "", None), wrap=True)
            w.setTextFormat(Qt.PlainText)
        elif kind == "button":
            variant = node.get("style") if node.get("style") in ("primary", "danger", "ghost") else None
            w = button(node.get("label", ""), None, variant)
            w.setEnabled(node.get("enabled", True))
            w.clicked.connect(lambda _=False, i=eid: self.event.emit(i, "click", self.values()))
        elif kind == "input":
            edit = QLineEdit(node.get("value", ""))
            edit.setPlaceholderText(node.get("placeholder", ""))
            edit.setMinimumHeight(field_height(edit))
            edit.setReadOnly(bool(node.get("readonly")))
            edit.setCursorPosition(0)
            edit.returnPressed.connect(lambda i=eid: self.event.emit(i, "submit", self.values()))
            w = self._labelled(node, self._with_copy(edit) if node.get("copy") else edit)
            if node.get("size") == "short" and not node.get("copy"):
                edit.setMaximumWidth(short_width(edit))
                caption = w.findChild(QLabel) if w is not edit else None
                w.setMaximumWidth(max(short_width(edit), caption.sizeHint().width() if caption else 0))
        elif kind == "textarea":
            edit = QPlainTextEdit(node.get("value", ""))
            edit.setPlaceholderText(node.get("placeholder", ""))
            if node.get("monospace"):
                edit.setFont(QFont("Cascadia Mono", 10))
            edit.setMinimumHeight(edit.fontMetrics().lineSpacing() * int(node.get("rows", 4)) + FIELD_PAD)
            w = self._labelled(node, edit)
        elif kind == "checklist":
            lst = QListWidget()
            lst.setObjectName("PluginChecklist")
            lst.setWordWrap(True)                       # long rows wrap in a narrow window instead of being cut
            lst.setResizeMode(QListWidget.Adjust)
            lst.setTextElideMode(Qt.ElideNone)
            lst.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            lst.setMinimumHeight(list_height(lst))
            self._fill_checklist(lst, node.get("items", []))
            lst.itemChanged.connect(lambda _it, i=eid: self.event.emit(i, "change", self.values()))
            w = self._labelled(node, lst)
        elif kind == "select":
            box = QComboBox()
            # a long option no longer sets the panel's minimum width (it is cut short in a narrow window instead)
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(10)
            box.addItems(node.get("options", []))
            box.setMinimumHeight(field_height(box))
            if node.get("value"):
                box.setCurrentText(node["value"])
            box.currentTextChanged.connect(lambda _t, i=eid: self.event.emit(i, "change", self.values()))
            w = self._labelled(node, box)
        elif kind == "status":
            w = label(node.get("text", ""), _LEVEL_ROLE.get(node.get("level", "info"), "badge"), wrap=True)
            w.setVisible(bool(node.get("text")))
        elif kind == "outputs":
            tabs = QTabWidget()
            tabs.setDocumentMode(True)
            self._fill_tabs(tabs, node.get("tabs", []))
            w = tabs
        else:   # divider: one thin line with room around it
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(0, 6, 0, 6)
            line = QFrame()
            line.setFrameShape(QFrame.NoFrame)
            line.setFixedHeight(1)
            line.setObjectName("CmdSep")
            v.addWidget(line)
        if eid:
            self.elements[eid] = (kind, w)
        return w

    @staticmethod
    def _with_copy(edit: QLineEdit) -> QWidget:
        """A read-only friendly field with a Copy button beside it (copies here; the plugin is not involved)."""
        box = QWidget()
        h = QHBoxLayout(box)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        h.addWidget(edit, 1)
        copy = button("Copy", "copy")
        copy.setObjectName("PluginCopy")
        copy.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        copy.setMinimumHeight(edit.minimumHeight())
        copy.setEnabled(bool(edit.text()))
        edit.textChanged.connect(lambda t: copy.setEnabled(bool(t)))

        def do_copy() -> None:
            QGuiApplication.clipboard().setText(edit.text())
            copy.setText("Copied")
            QTimer.singleShot(1500, copy, lambda: copy.setText("Copy"))   # cancelled if the panel is redrawn
        copy.clicked.connect(lambda _=False: do_copy())
        h.addWidget(copy)
        return box

    def _labelled(self, node: dict, inner: QWidget) -> QWidget:
        if not node.get("label"):
            inner.setEnabled(node.get("enabled", True))
            return inner
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        v.addWidget(label(node["label"], "muted", wrap=True))   # a long caption wraps in a narrow window
        v.addWidget(inner, 1)
        inner.setEnabled(node.get("enabled", True))
        return box

    @staticmethod
    def _fill_checklist(lst: QListWidget, items: list[dict]) -> None:
        lst.blockSignals(True)
        lst.clear()
        for it in items:
            text = it["label"] + (f"   —   {it['detail']}" if it.get("detail") else "")
            li = QListWidgetItem(text)
            li.setFlags(li.flags() | Qt.ItemIsUserCheckable)
            li.setCheckState(Qt.Checked if it.get("checked") else Qt.Unchecked)
            li.setData(Qt.UserRole, it["value"])
            lst.addItem(li)
        lst.blockSignals(False)

    @staticmethod
    def _fill_tabs(tabs: QTabWidget, specs: list[dict]) -> None:
        current = tabs.currentIndex()
        existing = {tabs.widget(i).property("tab_id"): tabs.widget(i) for i in range(tabs.count())}
        tabs.clear()
        for t in specs:
            view = existing.get(t["id"]) or QPlainTextEdit()
            view.setReadOnly(True)
            view.setObjectName("LogcatView")
            view.setProperty("tab_id", t["id"])
            if view.toPlainText() != t["text"]:
                view.setPlainText(t["text"])
                view.verticalScrollBar().setValue(view.verticalScrollBar().maximum())
            mark = _TAB_MARK.get(t.get("status", ""), "")
            tabs.addTab(view, f"{mark} {t['title']}".strip())
        if 0 <= current < tabs.count():
            tabs.setCurrentIndex(current)

    # -- updates / values ---------------------------------------------------------------------------------
    def update_element(self, element: str, props: dict) -> None:
        entry = self.elements.get(element)
        if entry is None:
            return
        kind, w = entry
        inner = w
        for cls in (QLineEdit, QPlainTextEdit, QListWidget, QComboBox):
            found = w if isinstance(w, cls) else w.findChild(cls)
            if found is not None and kind in ("input", "textarea", "checklist", "select"):
                inner = found
                break
        if "enabled" in props:
            inner.setEnabled(bool(props["enabled"]))
        if kind in ("heading", "text") and "text" in props:
            w.setText(props["text"])
        elif kind == "button" and "label" in props:
            w.setText(props["label"])
        elif kind == "status":
            if "text" in props:
                w.setText(props["text"])
                w.setVisible(bool(props["text"]))
            if "level" in props:
                w.setProperty("role", _LEVEL_ROLE.get(props["level"], "badge"))
                w.style().unpolish(w)
                w.style().polish(w)
        elif kind == "input" and "value" in props:
            inner.setText(props["value"])
            if inner.isReadOnly():
                inner.setCursorPosition(0)      # a long link shows its start (https://...) in a narrow window
        elif kind == "textarea" and "value" in props:
            inner.setPlainText(props["value"])
        elif kind == "checklist" and "items" in props:
            self._fill_checklist(inner, props["items"])
        elif kind == "select":
            if "options" in props:
                inner.blockSignals(True)
                inner.clear()
                inner.addItems(props["options"])
                inner.blockSignals(False)
            if "value" in props:
                inner.setCurrentText(props["value"])
        elif kind == "outputs" and "tabs" in props:
            self._fill_tabs(w, props["tabs"])

    def values(self) -> dict:
        out: dict = {}
        for eid, (kind, w) in self.elements.items():
            if kind == "input":
                out[eid] = (w if isinstance(w, QLineEdit) else w.findChild(QLineEdit)).text()
            elif kind == "textarea":
                out[eid] = (w if isinstance(w, QPlainTextEdit) else w.findChild(QPlainTextEdit)).toPlainText()
            elif kind == "select":
                out[eid] = (w if isinstance(w, QComboBox) else w.findChild(QComboBox)).currentText()
            elif kind == "checklist":
                lst = w if isinstance(w, QListWidget) else w.findChild(QListWidget)
                out[eid] = [lst.item(i).data(Qt.UserRole) for i in range(lst.count())
                            if lst.item(i).checkState() == Qt.Checked]
        return out


__all__ = ["DeclarativeView", "QLabel", "QPushButton"]
