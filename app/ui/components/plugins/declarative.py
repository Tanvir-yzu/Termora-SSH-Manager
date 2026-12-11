"""Renders a validated declarative plugin spec (app/plugins/ui_protocol.py) with Termora's own widgets.

The plugin never receives a widget: user actions come back as ``event(element_id, event, values)`` where
values are the current input values of the panel (inputs, text areas, selects, checked checklist items).
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui.components.widgets import button, label

_LEVEL_ROLE = {"info": "badge", "success": "badge-success", "warning": "badge-warning", "error": "badge-danger",
               "running": "badge-accent"}
_TAB_MARK = {"queued": "○", "running": "◐", "ok": "✓", "failed": "✗", "cancelled": "■", "": ""}


class DeclarativeView(QWidget):
    event = Signal(str, str, dict)          # element id, event, values

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.elements: dict[str, tuple[str, QWidget]] = {}
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._root: QWidget | None = None

    # -- building -----------------------------------------------------------------------------------------
    def render(self, spec: dict) -> None:
        if self._root is not None:
            self._root.setParent(None)
            self._root.deleteLater()
        self.elements.clear()
        self._root = self._build(spec)
        self._outer.addWidget(self._root, 1)

    def _build(self, node: dict) -> QWidget:
        kind = node["type"]
        eid = node.get("id")
        w: QWidget
        if kind in ("column", "row"):
            w = QWidget()
            lay = QVBoxLayout(w) if kind == "column" else QHBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            for child in node.get("children", []):
                lay.addWidget(self._build(child), 1 if child["type"] in ("outputs", "textarea", "checklist") else 0)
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
            w = self._labelled(node, QLineEdit(node.get("value", "")))
            edit = w.findChild(QLineEdit)
            edit.setPlaceholderText(node.get("placeholder", ""))
            edit.returnPressed.connect(lambda i=eid: self.event.emit(i, "submit", self.values()))
        elif kind == "textarea":
            edit = QPlainTextEdit(node.get("value", ""))
            edit.setPlaceholderText(node.get("placeholder", ""))
            if node.get("monospace"):
                edit.setFont(QFont("Cascadia Mono", 10))
            edit.setMinimumHeight(24 * int(node.get("rows", 4)))
            w = self._labelled(node, edit)
        elif kind == "checklist":
            lst = QListWidget()
            self._fill_checklist(lst, node.get("items", []))
            lst.itemChanged.connect(lambda _it, i=eid: self.event.emit(i, "change", self.values()))
            w = self._labelled(node, lst)
        elif kind == "select":
            box = QComboBox()
            box.addItems(node.get("options", []))
            if node.get("value"):
                box.setCurrentText(node["value"])
            box.currentTextChanged.connect(lambda _t, i=eid: self.event.emit(i, "change", self.values()))
            w = self._labelled(node, box)
        elif kind == "status":
            w = label(node.get("text", ""), _LEVEL_ROLE.get(node.get("level", "info"), "badge"))
            w.setVisible(bool(node.get("text")))
        elif kind == "outputs":
            tabs = QTabWidget()
            tabs.setDocumentMode(True)
            self._fill_tabs(tabs, node.get("tabs", []))
            w = tabs
        else:   # divider
            w = QFrame()
            w.setFrameShape(QFrame.HLine)
            w.setObjectName("CmdSep")
        if eid:
            self.elements[eid] = (kind, w)
        return w

    def _labelled(self, node: dict, inner: QWidget) -> QWidget:
        if not node.get("label"):
            inner.setEnabled(node.get("enabled", True))
            return inner
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        v.addWidget(label(node["label"], "muted"))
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
