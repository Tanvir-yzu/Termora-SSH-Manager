"""Snippets: saved shell commands shown beside the terminal, pasted or run in the active session.

Snippets are stored in plain text in the local SQLite database; the editor warns users not to put
passwords in them. Running a snippet only types it into the user's own interactive shell — exactly
as if they had pasted it — so no command is ever executed behind the user's back.
"""
from __future__ import annotations

import json
from collections.abc import Callable

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from app.core.errors import ValidationError
from app.models.models import Snippet
from app.terminal.paste_guard import has_controls
from app.ui.components import icons
from app.ui.components.widgets import (
    IconLabel,
    SearchEdit,
    button,
    confirm,
    hbox,
    label,
    tool_button,
)
from app.ui.themes import theme

MAX_NAME = 100
MAX_COMMAND = 20_000
ID_ROLE = Qt.UserRole + 1
CMD_ROLE = Qt.UserRole + 2
MONO = ["Cascadia Mono", "Consolas", "Courier New"]


def validate_snippet(name: str, command: str) -> tuple[str, str]:
    name = name.strip()
    if not name:
        raise ValidationError("Give the snippet a name.")
    if len(name) > MAX_NAME:
        raise ValidationError(f"The name is too long (maximum {MAX_NAME} characters).")
    if not command.strip():
        raise ValidationError("The command is empty.")
    if len(command) > MAX_COMMAND:
        raise ValidationError(f"The command is too long (maximum {MAX_COMMAND} characters).")
    if "\x00" in name or "\x00" in command:
        raise ValidationError("Snippets cannot contain NUL characters.")
    return name, command.replace("\r\n", "\n").rstrip("\n")


def preview(command: str) -> str:
    lines = [ln for ln in command.splitlines() if ln.strip()]
    if not lines:
        return ""
    return lines[0].strip() + (f"   (+{len(lines) - 1} more lines)" if len(lines) > 1 else "")


# ------------------------------------------------------------------------------------------------ dialog

class SnippetDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, snippet: Snippet | None = None, command: str = ""):
        super().__init__(parent)
        self._orig = snippet
        self.setWindowTitle("Edit snippet" if snippet else "New snippet")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(10)
        lay.addWidget(label(self.windowTitle(), "h2"))
        lay.addWidget(label("Name", "muted"))
        self.name = QLineEdit(snippet.name if snippet else "")
        self.name.setPlaceholderText("e.g. Restart nginx")
        self.name.setMaxLength(MAX_NAME)
        lay.addWidget(self.name)
        lay.addWidget(label("Command", "muted"))
        self.command = QPlainTextEdit(snippet.command if snippet else command)
        self.command.setPlaceholderText("sudo systemctl restart nginx")
        f = QFont(MONO[0])
        f.setFamilies(MONO)
        f.setPointSize(10)
        self.command.setFont(f)
        self.command.setMinimumHeight(150)
        self.command.setTabChangesFocus(True)
        lay.addWidget(self.command, 1)
        lay.addWidget(label("Multi-line snippets are sent as one paste. Snippets are saved unencrypted in the "
                            "local database, so never put passwords or keys in them.", "subtle", wrap=True))
        self.error = label("", wrap=True)
        self.error.setStyleSheet(f"color: {theme.current().danger};")
        self.error.hide()
        lay.addWidget(self.error)
        ok = button("Save", "save", "primary", on_click=self._accept)
        ok.setDefault(True)
        lay.addLayout(hbox(None, button("Cancel", on_click=self.reject), ok))
        (self.command if self.name.text() else self.name).setFocus()
        self.snippet: Snippet | None = None

    def _accept(self) -> None:
        try:
            name, command = validate_snippet(self.name.text(), self.command.toPlainText())
        except ValidationError as e:
            self.error.setText(e.user_message)
            self.error.show()
            return
        self.snippet = Snippet(name=name, command=command, id=self._orig.id if self._orig else None)
        self.accept()


# ------------------------------------------------------------------------------------------------ list

class _SnippetDelegate(QStyledItemDelegate):
    ROW_H = 60

    def __init__(self, view: SnippetList):
        super().__init__(view)
        self.view = view
        self._px: dict[tuple[str, str], object] = {}

    def _pixmap(self, name: str, color: str):
        key = (name, color)
        if key not in self._px:
            self._px[key] = icons.pixmap(name, color, 14)
        return self._px[key]

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(option.rect.width(), self.ROW_H)

    @staticmethod
    def run_rect(rect: QRect) -> QRect:
        return QRect(rect.right() - 34, rect.top() + (rect.height() - 28) // 2, 28, 28)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        pal = theme.current()
        r = option.rect.adjusted(2, 2, -2, -2)
        hovered = bool(option.state & QStyle.State_MouseOver)
        selected = bool(option.state & QStyle.State_Selected)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        if hovered or selected:
            path = QPainterPath()
            path.addRoundedRect(r, 8, 8)
            p.fillPath(path, QColor(pal.hover))
            if selected and self.view.hasFocus():
                p.setPen(QColor(pal.border_strong))
                p.drawPath(path)
        # icon + name
        p.drawPixmap(r.left() + 10, r.top() + 11, self._pixmap("braces", pal.accent))
        name_font = QFont(option.font)
        name_font.setWeight(QFont.DemiBold)
        p.setFont(name_font)
        p.setPen(QColor(pal.text))
        right_pad = 44 if hovered else 10
        name_rect = QRect(r.left() + 32, r.top() + 7, r.width() - 32 - right_pad, 20)
        p.drawText(name_rect, Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetrics(name_font).elidedText(index.data(Qt.DisplayRole) or "", Qt.ElideRight, name_rect.width()))
        # command preview
        mono = QFont(MONO[0])
        mono.setFamilies(MONO)
        mono.setPointSizeF(max(7.5, option.font.pointSizeF() - 1))
        p.setFont(mono)
        p.setPen(QColor(pal.muted))
        cmd_rect = QRect(r.left() + 10, r.top() + 31, r.width() - 10 - right_pad, 18)
        p.drawText(cmd_rect, Qt.AlignVCenter | Qt.AlignLeft,
                   QFontMetrics(mono).elidedText(preview(index.data(CMD_ROLE) or ""), Qt.ElideRight, cmd_rect.width()))
        # run button (hover only)
        if hovered:
            rr = self.run_rect(r)
            over_run = rr.contains(self.view.viewport().mapFromGlobal(self.view.cursor().pos()))
            btn = QPainterPath()
            btn.addRoundedRect(rr, 6, 6)
            fill = QColor(pal.accent)
            if not over_run:
                fill.setAlpha(60)
            p.fillPath(btn, fill)
            p.drawPixmap(rr.left() + 7, rr.top() + 7,
                         self._pixmap("play", pal.accent_text if over_run else pal.accent))
        p.restore()


class SnippetList(QListWidget):
    paste_requested = Signal(int)
    run_requested = Signal(int)
    context_requested = Signal(int, QPoint)

    def __init__(self):
        super().__init__()
        self.setObjectName("SnippetList")
        self.setMouseTracking(True)
        self.viewport().setAttribute(Qt.WA_Hover, True)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setUniformItemSizes(True)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context)
        self._delegate = _SnippetDelegate(self)
        self.setItemDelegate(self._delegate)

    def set_snippets(self, snippets: list[Snippet]) -> None:
        current = self.current_id()
        self.clear()
        for s in snippets:
            it = QListWidgetItem(s.name)
            it.setData(ID_ROLE, s.id)
            it.setData(CMD_ROLE, s.command)
            it.setToolTip(f"<b>{_html(s.name)}</b><pre style='margin:4px 0 0 0'>{_html(s.command[:1500])}</pre>"
                          "<span style='color:gray'>Click to paste · ▶ or Ctrl+Enter to run</span>")
            self.addItem(it)
            if s.id == current:
                self.setCurrentItem(it)

    def current_id(self) -> int | None:
        it = self.currentItem()
        return it.data(ID_ROLE) if it else None

    def mouseMoveEvent(self, e) -> None:  # repaint so the run button follows the cursor
        super().mouseMoveEvent(e)
        self.viewport().update()

    def mouseReleaseEvent(self, e) -> None:
        super().mouseReleaseEvent(e)
        if e.button() != Qt.LeftButton:
            return
        it = self.itemAt(e.position().toPoint())
        if not it:
            return
        rect = self.visualItemRect(it).adjusted(2, 2, -2, -2)
        sid = it.data(ID_ROLE)
        if _SnippetDelegate.run_rect(rect).contains(e.position().toPoint()):
            self.run_requested.emit(sid)
        else:
            self.paste_requested.emit(sid)

    def keyPressEvent(self, e) -> None:
        sid = self.current_id()
        if sid is not None and e.key() in (Qt.Key_Return, Qt.Key_Enter):
            (self.run_requested if e.modifiers() & Qt.ControlModifier else self.paste_requested).emit(sid)
            return
        super().keyPressEvent(e)

    def _context(self, pos: QPoint) -> None:
        it = self.itemAt(pos)
        if it:
            self.setCurrentItem(it)
            self.context_requested.emit(it.data(ID_ROLE), self.viewport().mapToGlobal(pos))

    def event(self, e) -> bool:
        if e.type() == QEvent.Leave:
            self.viewport().update()
        return super().event(e)


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ------------------------------------------------------------------------------------------------ panel

class SnippetPanel(QFrame):
    """Right-hand panel of the terminal page. ``use`` is called with (command, execute)."""

    def __init__(self, ctx, use: Callable[[str, bool], bool], parent: QWidget | None = None):
        super().__init__(parent)
        self.ctx = ctx
        self._use = use
        self.setObjectName("SnippetPanel")
        self.setMinimumWidth(240)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(IconLabel("braces", "accent", 16))
        head.addWidget(label("Snippets", "h2"))
        head.addStretch(1)
        self.count_label = label("", "badge")
        head.addWidget(self.count_label)
        head.addWidget(tool_button("upload", "Import snippets from a JSON file", self.import_json))
        head.addWidget(tool_button("download", "Export all snippets to a JSON file", self.export_json))
        lay.addLayout(head)
        self.btn_new = button("New Snippet", "plus", "primary", on_click=self.new_snippet)
        lay.addWidget(self.btn_new)
        self.search = SearchEdit("Search snippets…")
        self.search.textChanged.connect(self.reload)
        lay.addWidget(self.search)
        self.list = SnippetList()
        self.list.paste_requested.connect(lambda sid: self._apply(sid, False))
        self.list.run_requested.connect(lambda sid: self._apply(sid, True))
        self.list.context_requested.connect(self._menu)
        lay.addWidget(self.list, 1)
        self.empty = label("", "muted", wrap=True)
        self.empty.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        lay.addWidget(self.empty)
        lay.addWidget(label("Click to paste · ▶ to run", "subtle"), 0, Qt.AlignHCenter)
        ctx.bus.snippets_changed.connect(self.reload)
        self.reload()

    # -- data -----------------------------------------------------------------------------------
    def reload(self, *_args) -> None:
        items = self.ctx.snippets.list(self.search.text())
        self.list.set_snippets(items)
        total = self.ctx.snippets.count()
        self.count_label.setText(str(total))
        self.count_label.setVisible(total > 0)
        no_items = not items
        self.list.setVisible(not no_items)
        self.empty.setVisible(no_items)
        if no_items:
            self.empty.setText("No snippets match your search." if total else
                               "No snippets yet.\nSave commands you use often and run them with one click.")

    def _get(self, sid: int) -> Snippet | None:
        s = self.ctx.snippets.get(sid)
        if s is None:
            self.reload()
        return s

    # -- actions --------------------------------------------------------------------------------
    def _apply(self, sid: int, execute: bool) -> None:
        s = self._get(sid)
        if s:
            self._use(s.command, execute)

    def new_snippet(self, command: str = "") -> Snippet | None:
        d = SnippetDialog(self.window(), command=command)
        if d.exec() != QDialog.Accepted or not d.snippet:
            return None
        s = self.ctx.snippets.create(d.snippet)
        self.ctx.bus.snippets_changed.emit()
        self.ctx.bus.toast.emit(f"Snippet “{s.name}” saved", "success")
        return s

    def edit(self, sid: int) -> None:
        s = self._get(sid)
        if not s:
            return
        d = SnippetDialog(self.window(), snippet=s)
        if d.exec() == QDialog.Accepted and d.snippet:
            self.ctx.snippets.update(d.snippet)
            self.ctx.bus.snippets_changed.emit()

    def duplicate(self, sid: int) -> None:
        s = self._get(sid)
        if s:
            self.ctx.snippets.create(Snippet(name=f"{s.name} (copy)"[:MAX_NAME], command=s.command))
            self.ctx.bus.snippets_changed.emit()

    def delete(self, sid: int, ask: bool = True) -> None:
        s = self._get(sid)
        if not s:
            return
        if ask and not confirm(self.window(), "Delete snippet", f"Delete the snippet <b>{_html(s.name)}</b>?",
                               "Delete", danger=True):
            return
        self.ctx.snippets.delete(sid)
        self.ctx.bus.snippets_changed.emit()

    def _menu(self, sid: int, pos: QPoint) -> None:
        s = self._get(sid)
        if not s:
            return
        m = QMenu(self)
        m.addAction(icons.icon("play", theme.current().muted, 16), "Run in terminal", lambda: self._apply(sid, True))
        m.addAction(icons.icon("terminal", theme.current().muted, 16), "Paste into terminal",
                    lambda: self._apply(sid, False))
        m.addAction(icons.icon("copy", theme.current().muted, 16), "Copy command",
                    lambda: QGuiApplication.clipboard().setText(s.command))
        m.addSeparator()
        m.addAction(icons.icon("edit", theme.current().muted, 16), "Edit…", lambda: self.edit(sid))
        m.addAction(icons.icon("plus", theme.current().muted, 16), "Duplicate", lambda: self.duplicate(sid))
        m.addSeparator()
        m.addAction(icons.icon("trash", theme.current().danger, 16), "Delete…", lambda: self.delete(sid))
        m.exec(pos)

    def on_theme_changed(self) -> None:
        self.list.viewport().update()

    # -- import / export ----------------------------------------------------------------------------
    def export_json(self) -> None:
        snippets = self.ctx.snippets.list()
        if not snippets:
            self.ctx.bus.toast.emit("No snippets to export.", "info")
            return
        path, _ = QFileDialog.getSaveFileName(self.window(), "Export snippets", "snippets.json",
                                              "JSON files (*.json)")
        if not path:
            return
        data = [{"name": s.name, "command": s.command} for s in snippets]
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except OSError as e:
            self.ctx.bus.toast.emit(f"Export failed: {e}", "error")
            return
        self.ctx.bus.toast.emit(f"Exported {len(snippets)} snippet(s).", "success")

    def import_json(self, path: str | None = None) -> None:
        if not path:
            path, _ = QFileDialog.getOpenFileName(self.window(), "Import snippets", "", "JSON files (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            self.ctx.bus.toast.emit(f"Import failed: {e}", "error")
            return
        if not isinstance(data, list):
            self.ctx.bus.toast.emit("Import failed: expected a JSON list of snippets.", "error")
            return
        imported = rejected = 0
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            command = str(item.get("command", ""))
            if not name or not command.strip():
                continue
            if has_controls(command) or has_controls(name):
                rejected += 1             # ESC / Ctrl keys could break out of a paste or run the line
                continue
            try:
                self.ctx.snippets.create(Snippet(name=name[:MAX_NAME], command=command[:MAX_COMMAND]))
                imported += 1
            except Exception:  # noqa: BLE001 - skip malformed entries, keep importing the rest
                continue
        self.ctx.bus.snippets_changed.emit()
        if rejected:
            self.ctx.bus.toast.emit(f"Imported {imported} snippet(s); skipped {rejected} that contain control "
                                    "characters.", "warning")
        else:
            self.ctx.bus.toast.emit(f"Imported {imported} snippet(s).", "success")
