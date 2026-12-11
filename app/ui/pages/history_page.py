"""Connection history and activity log."""
from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHeaderView, QMenu, QTableWidget,
                               QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)

from app.ui.components.widgets import PageHeader, SearchEdit, button, confirm, hbox, show_error
from app.ui.pages.base import Page
from app.ui.themes import theme

H_COLS = ("Started", "Server", "Host", "Type", "Status", "Duration", "Message")
A_COLS = ("Time", "Level", "Category", "Message")


def _table(cols) -> QTableWidget:
    t = QTableWidget(0, len(cols))
    t.setHorizontalHeaderLabels(cols)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(32)
    t.setShowGrid(False)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSortingEnabled(True)
    t.setWordWrap(False)
    t.horizontalHeader().setStretchLastSection(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    t.setContextMenuPolicy(Qt.CustomContextMenu)
    t.customContextMenuRequested.connect(lambda pos: _table_menu(t, pos))
    return t


def _table_menu(t: QTableWidget, pos) -> None:
    menu = QMenu(t)
    copy = menu.addAction("Copy")
    copy.setEnabled(bool(t.selectedItems()))
    chosen = menu.exec(t.viewport().mapToGlobal(pos))
    if chosen == copy and t.selectedItems():
        _copy_cells(t)


def _copy_cells(t: QTableWidget) -> None:
    items = sorted(t.selectedItems(), key=lambda it: (it.row(), it.column()))
    if not items:
        return
    lines, last = [], None
    for it in items:
        if it.row() != last:
            lines.append(it.text())
            last = it.row()
        else:
            lines[-1] += "\t" + it.text()
    QGuiApplication.clipboard().setText("\n".join(lines))


class HistoryPage(Page):
    key = "history"
    title = "Connection History"

    def __init__(self, shell):
        super().__init__(shell)
        export = button("Export CSV", "upload", on_click=self.export_csv)
        clear = button("Clear…", "trash", "danger", on_click=self.clear)
        self.root.addWidget(PageHeader("History", "Connection history and audit log of actions performed in the app.",
                                       [export, clear]))
        self.search = SearchEdit("Filter by server, host or message…")
        self.search.textChanged.connect(lambda _t: self.refresh())
        self.kind = QComboBox()
        self.kind.addItem("All types", None)
        for k in ("terminal", "sftp", "test"):
            self.kind.addItem(k.capitalize(), k)
        self.kind.currentIndexChanged.connect(lambda _i: self.refresh())
        self.level = QComboBox()
        self.level.addItem("All levels", None)
        for lv in ("info", "warning", "error"):
            self.level.addItem(lv.capitalize(), lv)
        self.level.currentIndexChanged.connect(lambda _i: self.refresh())
        self.root.addLayout(hbox(self.search, self.kind, self.level))
        self.tabs = QTabWidget()
        self.h_table = _table(H_COLS)
        for c, w in enumerate((150, 160, 160, 80, 80, 80)):
            self.h_table.horizontalHeader().resizeSection(c, w)
        self.a_table = _table(A_COLS)
        for c, w in enumerate((150, 80, 110)):
            self.a_table.horizontalHeader().resizeSection(c, w)
        for t, name in ((self.h_table, "Connections"), (self.a_table, "Activity log")):
            w = QWidget()
            lay = QVBoxLayout(w)
            lay.setContentsMargins(8, 10, 8, 8)
            t.setStyleSheet("QTableWidget { border: none; }")
            lay.addWidget(t)
            self.tabs.addTab(w, name)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.root.addWidget(self.tabs, 1)
        self.ctx.bus.history_changed.connect(self._maybe_refresh)
        self.ctx.bus.activity_logged.connect(lambda _e: self._maybe_refresh())
        self._tab_changed(0)

    def _maybe_refresh(self) -> None:
        if self.isVisible():
            self.refresh()

    def _tab_changed(self, i: int) -> None:
        self.kind.setVisible(i == 0)
        self.level.setVisible(i == 1)
        self.refresh()

    def on_show(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        text = self.search.text().strip()
        p = theme.current()
        colors = {"success": p.success, "failed": p.danger, "closed": p.muted, "connecting": p.warning,
                  "info": p.accent, "warning": p.warning, "error": p.danger}
        if self.tabs.currentIndex() == 0:
            rows = self.ctx.history.recent(1000, text, self.kind.currentData())
            t = self.h_table
            t.setSortingEnabled(False)
            t.setRowCount(len(rows))
            for r, h in enumerate(rows):
                dur = "" if h.duration_seconds is None else f"{h.duration_seconds:.0f}s"
                for c, v in enumerate([h.started_at.replace("T", " "), h.server_name, h.host, h.kind, h.status, dur, h.message]):
                    it = QTableWidgetItem(v)
                    if c == 4:
                        it.setForeground(Qt.GlobalColor.transparent if False else _qc(colors.get(h.status, p.text)))
                    it.setToolTip(v)
                    t.setItem(r, c, it)
            t.setSortingEnabled(True)
        else:
            rows = self.ctx.activity_repo.recent(2000, text, self.level.currentData())
            t = self.a_table
            t.setSortingEnabled(False)
            t.setRowCount(len(rows))
            for r, a in enumerate(rows):
                for c, v in enumerate([a.ts.replace("T", " "), a.level, a.category, a.message]):
                    it = QTableWidgetItem(v)
                    if c == 1:
                        it.setForeground(_qc(colors.get(a.level, p.text)))
                    it.setToolTip(v)
                    t.setItem(r, c, it)
            t.setSortingEnabled(True)

    def export_csv(self) -> None:
        conn = self.tabs.currentIndex() == 0
        default = str(Path.home() / ("connection_history.csv" if conn else "activity_log.csv"))
        path, _ = QFileDialog.getSaveFileName(self, "Export CSV", default, "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if conn:
                    w.writerow(["started_at", "ended_at", "server", "host", "kind", "status", "duration_s", "message"])
                    for h in self.ctx.history.recent(100000):
                        w.writerow([h.started_at, h.ended_at, h.server_name, h.host, h.kind, h.status, h.duration_seconds, h.message])
                else:
                    w.writerow(["ts", "level", "category", "message"])
                    for a in self.ctx.activity_repo.recent(100000):
                        w.writerow([a.ts, a.level, a.category, a.message])
        except OSError as e:
            show_error(self, "Export failed", str(e))
            return
        self.toast(f"Exported to {path}", "success")

    def clear(self) -> None:
        conn = self.tabs.currentIndex() == 0
        what = "connection history" if conn else "activity log"
        if not confirm(self, f"Clear {what}", f"Permanently delete the entire {what}?", "Clear", danger=True):
            return
        if conn:
            self.ctx.history.clear()
        else:
            self.ctx.activity_repo.clear()
        self.ctx.log_activity("history", f"Cleared {what}", "warning")
        self.ctx.bus.history_changed.emit()
        self.refresh()


def _qc(color: str):
    from PySide6.QtGui import QColor
    return QColor(color)
