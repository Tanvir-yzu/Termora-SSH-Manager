"""Logcat viewer: live stream, level filter, search, pause/resume, clear, export."""
from __future__ import annotations

import collections
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout,
                               QWidget)

from app.android.logcat import LogcatStream
from app.android.models import AndroidDevice, LogEntry
from app.android.parsers import LEVELS
from app.ui.components.widgets import SearchEdit, button, error_text, label, set_icon
from app.ui.themes import theme
from app.workers.tasks import run_task

LEVEL_NAMES = {"V": "Verbose", "D": "Debug", "I": "Info", "W": "Warning", "E": "Error", "F": "Fatal"}


def level_color(level: str) -> str:
    p = theme.current()
    return {"V": p.subtle, "D": p.muted, "I": p.text, "W": p.warning, "E": p.danger, "F": p.danger}.get(level, p.text)


class LogcatPanel(QWidget):
    def __init__(self, page, parent: QWidget | None = None):
        super().__init__(parent)
        self.page = page
        self.ctx = page.ctx
        self.dev: AndroidDevice | None = None
        self.stream = LogcatStream(self.ctx.android.adb, self)
        self.stream.entries.connect(self._on_entries)
        self.stream.stopped.connect(self._on_stopped)
        self.max_lines = int(self.ctx.settings.get("adb_logcat_max_lines") or 20000)
        self.buffer: collections.deque[LogEntry] = collections.deque(maxlen=self.max_lines)
        self.paused = False
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(8)
        bar = QHBoxLayout()
        self.btn_run = button("Start", "play", "primary", "Start streaming logcat", self.toggle_run)
        self.btn_pause = button("Pause", "pause", None, "Pause the view (new lines are kept)", self.toggle_pause)
        bar.addWidget(self.btn_run)
        bar.addWidget(self.btn_pause)
        self.level = QComboBox()
        for lv in LEVELS:
            self.level.addItem(f"{LEVEL_NAMES[lv]} and above", lv)
        self.level.setCurrentIndex(0)
        self.level.currentIndexChanged.connect(self._refilter)
        bar.addWidget(self.level)
        self.search = SearchEdit("Search tag or message…")
        self.search.textChanged.connect(self._refilter)
        bar.addWidget(self.search, 1)
        self.timestamps = QCheckBox("Timestamps")
        self.timestamps.setChecked(True)
        self.timestamps.toggled.connect(self._refilter)
        bar.addWidget(self.timestamps)
        self.autoscroll = QCheckBox("Auto-scroll")
        self.autoscroll.setChecked(True)
        bar.addWidget(self.autoscroll)
        bar.addWidget(button("Clear", "eraser", "ghost", "Clear the view (and optionally the device buffer)",
                             self.clear))
        bar.addWidget(button("Export…", "save", "ghost", "Save the filtered lines to a text file", self.export))
        v.addLayout(bar)
        self.view = QPlainTextEdit()
        self.view.setObjectName("LogcatView")
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.view.setMaximumBlockCount(self.max_lines)
        v.addWidget(self.view, 1)
        self.status = label("Stopped", "subtle")
        v.addWidget(self.status)
        self._update_buttons()

    # -- device ---------------------------------------------------------------------------------------------
    def set_device(self, dev: AndroidDevice | None) -> None:
        if self.dev and (dev is None or dev.serial != self.dev.serial):
            self.stop()
            self.buffer.clear()
            self.view.clear()
        if dev is not None and not dev.ready and self.stream.running:
            self.stop()
        self.dev = dev
        self._update_buttons()

    def _update_buttons(self) -> None:
        ready = bool(self.dev and self.dev.ready)
        running = self.stream.running
        self.btn_run.setEnabled(ready or running)
        self.btn_run.setText("Stop" if running else "Start")
        set_icon(self.btn_run, "stop" if running else "play", "accent_text")
        self.btn_pause.setEnabled(running)
        self.btn_pause.setText("Resume" if self.paused else "Pause")
        set_icon(self.btn_pause, "play" if self.paused else "pause", "muted")

    # -- streaming ------------------------------------------------------------------------------------------
    def toggle_run(self) -> None:
        if self.stream.running:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if not (self.dev and self.dev.ready):
            return
        try:
            self.stream.adb = self.ctx.android.adb
            self.stream.start(self.dev.serial, int(self.ctx.settings.get("adb_logcat_tail") or 500))
        except Exception as e:  # noqa: BLE001
            self.status.setText(error_text(e))
            return
        self.paused = False
        self.status.setText(f"Streaming from {self.dev.name}…")
        self._update_buttons()

    def stop(self) -> None:
        self.stream.stop()
        self.status.setText(f"Stopped · {len(self.buffer)} line(s) kept")
        self._update_buttons()

    def toggle_pause(self) -> None:
        self.paused = not self.paused
        if not self.paused:
            self._refilter()
        self.status.setText("Paused — new lines are collected but not shown" if self.paused else "Streaming…")
        self._update_buttons()

    def _on_stopped(self, reason: str) -> None:
        self.status.setText(f"Stopped: {reason}" if reason else "Stopped")
        self._update_buttons()

    def _on_entries(self, batch: list[LogEntry]) -> None:
        self.buffer.extend(batch)
        if self.paused:
            self.status.setText(f"Paused · {len(self.buffer)} line(s) collected")
            return
        self._append([e for e in batch if self._match(e)])

    # -- filtering / rendering ------------------------------------------------------------------------------
    def _match(self, e: LogEntry) -> bool:
        if LEVELS.index(e.level) < LEVELS.index(self.level.currentData() or "V"):
            return False
        q = self.search.text().strip().lower()
        return not q or q in e.tag.lower() or q in e.message.lower()

    def _line(self, e: LogEntry) -> str:
        if self.timestamps.isChecked():
            return f"{e.date} {e.time}  {e.pid:>5} {e.tid:>5}  {e.level}  {e.tag}: {e.message}"
        return f"{e.level}  {e.tag}: {e.message}"

    def _append(self, entries: list[LogEntry]) -> None:
        if not entries:
            return
        sb = self.view.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4
        cur = QTextCursor(self.view.document())
        cur.movePosition(QTextCursor.End)
        fmt = QTextCharFormat()
        cur.beginEditBlock()
        for e in entries:
            fmt.setForeground(QColor(level_color(e.level)))
            if not self.view.document().isEmpty():
                cur.insertBlock()
            cur.insertText(self._line(e), fmt)
        cur.endEditBlock()
        if self.autoscroll.isChecked() and at_bottom:
            sb.setValue(sb.maximum())

    def _refilter(self) -> None:
        self.view.clear()
        self._append([e for e in self.buffer if self._match(e)])

    def visible_lines(self) -> list[str]:
        return [self._line(e) for e in self.buffer if self._match(e)]

    def clear(self) -> None:
        self.buffer.clear()
        self.view.clear()
        if self.dev and self.dev.ready:
            from app.ui.components.widgets import confirm
            if confirm(self, "Clear logcat", f"Also clear the log buffer on {self.dev.name}?", "Clear device buffer"):
                run_task(self.stream.clear_device_buffer, self.dev.serial,
                         on_error=lambda e: self.status.setText(error_text(e)), context=self)

    def export(self) -> None:
        lines = self.visible_lines()
        if not lines:
            self.status.setText("Nothing to export.")
            return
        name = f"logcat-{(self.dev.name if self.dev else 'device')}-{datetime.now():%Y%m%d-%H%M%S}.txt"
        name = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
        path, _ = QFileDialog.getSaveFileName(self, "Export logcat", str(Path.home() / "Downloads" / name),
                                              "Text files (*.txt)")
        if not path:
            return
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.page.toast(f"Saved {len(lines)} line(s) to {path}", "success")

    def shutdown(self) -> None:
        self.stream.stop()


__all__ = ["LogcatPanel", "Qt"]
