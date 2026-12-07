"""Command autocomplete for the terminal: works out what the user is typing at the shell prompt
and shows matching commands they used before (plus snippets) in a popup under the cursor.

How the current input is found
------------------------------
When the user starts typing on a fresh line we remember where the cursor was (the *anchor*, i.e.
the end of the prompt) and the prompt text in front of it. The current input is then simply what
the screen shows between the anchor and the end of that row. Reading it from the screen (instead
of re-implementing readline from keystrokes) means shell Tab completion, history recall and
in-line editing are all reflected correctly.

Privacy rules
-------------
* Nothing is recorded inside full-screen programs (vim, htop, less: the alternate screen).
* Passwords typed at ``sudo``/``ssh``/``passwd`` prompts are not echoed, so they never appear
  on screen and are never recorded. As an extra guard, a line is not recorded when the text in
  front of it looks like a password/passphrase/token prompt.
* Like bash's ``HISTCONTROL=ignorespace``, commands typed with a leading space are not recorded.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QMouseEvent,
    QPainter,
    QPainterPath,
)
from PySide6.QtWidgets import QWidget

MAX_COMMAND_LEN = 1000
MAX_ITEMS = 8
_SECRET_PROMPT = re.compile(r"pass(word|phrase|code)?\b|\bpin\b|token|secret|otp|verification code",
                            re.IGNORECASE)
_HISTORY_KEYS = {"\x1b[A", "\x1bOA", "\x1b[B", "\x1bOB"}
_RESET_KEYS = {"\x03", "\x04", "\x0c", "\x1a"}   # Ctrl+C, Ctrl+D, Ctrl+L, Ctrl+Z


def should_record(command: str, prompt: str) -> bool:
    if not command.strip() or command[0].isspace() or len(command.strip()) < 2:
        return False
    if len(command) > MAX_COMMAND_LEN or any(ord(c) < 32 or ord(c) == 127 for c in command):
        return False
    return not _SECRET_PROMPT.search(prompt)


@dataclass
class Suggestion:
    command: str
    kind: str = "history"   # "history" | "snippet"


class InputTracker:
    """Pure logic (no Qt), driven by the keystrokes sent to the PTY and the pyte screen."""

    INVALID = (-1, -1)

    PENDING_TIMEOUT = 15.0   # seconds to wait for the shell to finish echoing a submitted line

    def __init__(self, screen, on_command: Callable[[str], None] | None = None):
        self.screen = screen
        self.on_command = on_command
        self.anchor: tuple[int, int] | None = None   # (row, col) of the prompt end
        self.prompt = ""
        self.suppressed = False   # hide suggestions until the next ordinary keystroke
        # Enter was pressed on (row, col, prompt, time); the line is read when the shell moves on,
        # because the echo of fast typing (or a slow link) may still be on its way.
        self.pending: tuple[int, int, str, float] | None = None
        screen.on_line_break = self._resolve_pending

    def _resolve_pending(self) -> None:
        if self.pending is None:
            return
        y, x, prompt, since = self.pending
        self.pending = None
        if self.screen.in_alt or time.monotonic() - since > self.PENDING_TIMEOUT or y >= self.screen.lines:
            return
        if self._row_text(y, 0, x) != prompt:
            return
        cmd = self._row_text(y, x, self.screen.columns).rstrip()
        if self.on_command and should_record(cmd, prompt):
            self.on_command(cmd)

    def reset(self) -> None:
        self.anchor = None
        self.prompt = ""
        self.suppressed = False

    def _row_text(self, y: int, x0: int, x1: int) -> str:
        row = self.screen.buffer[y]
        return "".join(row[x].data for x in range(x0, x1))

    def _set_anchor(self) -> None:
        if self.screen.in_alt:
            self.anchor = self.INVALID
            return
        y, x = self.screen.cursor.y, self.screen.cursor.x
        prompt = self._row_text(y, 0, x)
        # No prompt in front of the cursor (typed before the prompt was printed): don't guess.
        self.anchor = (y, x) if prompt.strip() else self.INVALID
        self.prompt = prompt

    def on_send(self, data: str) -> None:
        """Call *before* ``data`` is written to the PTY."""
        if data == "\r":
            if self.anchor not in (None, self.INVALID) and not self.screen.in_alt \
                    and self.screen.cursor.y == self.anchor[0]:
                self.pending = (self.anchor[0], self.anchor[1], self.prompt, time.monotonic())
            self.reset()
            return
        if data in _RESET_KEYS or (("\r" in data or "\n" in data) and not data.startswith("\x1b[")):
            self.reset()
            return
        if data in _HISTORY_KEYS:
            if self.anchor is None:
                self._set_anchor()
            self.suppressed = True
            return
        printable = data.startswith("\x1b[200~") or data == "\t" or \
            (not data.startswith("\x1b") and all(c >= " " and c != "\x7f" for c in data))
        if printable:
            if self.anchor is None:
                self._set_anchor()
            self.suppressed = False

    def current_line(self) -> str | None:
        """Text typed after the prompt on the current row, or None if it can't be determined."""
        if self.anchor is None or self.anchor == self.INVALID or self.screen.in_alt:
            return None
        y, x = self.anchor
        cur = self.screen.cursor
        if cur.y != y or cur.x < x or y >= self.screen.lines:
            return None
        if self._row_text(y, 0, x) != self.prompt:   # line was redrawn (Ctrl+R search, clear …)
            return None
        return self._row_text(y, x, self.screen.columns).rstrip()

    def current_prefix(self) -> str | None:
        """Current input when the cursor is at its end (the only case where we suggest)."""
        line = self.current_line()
        if line is None or self.suppressed:
            return None
        cur = self.screen.cursor
        typed_to_cursor = self._row_text(cur.y, self.anchor[1], cur.x)  # type: ignore[index]
        if typed_to_cursor.rstrip() != line:
            return None   # cursor is in the middle of the line
        return typed_to_cursor if line else None


class SuggestionPopup(QWidget):
    """Non-focusable list drawn over the terminal; the terminal keeps keyboard focus."""

    picked = Signal(int)   # index

    PAD = 6
    ROW_PAD = 7

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.items: list[Suggestion] = []
        self.prefix = ""
        self.selected: int | None = None
        self._hover: int | None = None
        self._font = QFont()
        self._colors: dict[str, QColor] = {}
        self._icon: Callable[[str, str], object] | None = None
        self.hide()

    def configure(self, font: QFont, colors: dict[str, str], icon_fn: Callable[[str, str], object]) -> None:
        self._font = QFont(font)
        self._colors = {k: QColor(v) for k, v in colors.items()}
        self._icon = icon_fn

    @property
    def row_h(self) -> int:
        return int(QFontMetricsF(self._font).height()) + self.ROW_PAD * 2

    def set_items(self, prefix: str, items: list[Suggestion]) -> None:
        if [i.command for i in items] != [i.command for i in self.items]:
            self.selected = None
        self.prefix, self.items = prefix, items[:MAX_ITEMS]
        if self.selected is not None and self.selected >= len(self.items):
            self.selected = None
        self.update()

    def ideal_size(self, max_width: int) -> QSize:
        fm = QFontMetricsF(self._font)
        text_w = max((fm.horizontalAdvance(i.command) for i in self.items), default=100)
        w = int(min(max_width, max(260, text_w + 52)))
        return QSize(w, self.row_h * len(self.items) + self.PAD * 2)

    def move_selection(self, delta: int) -> None:
        if not self.items:
            return
        if self.selected is None:
            self.selected = 0 if delta > 0 else None
        else:
            nxt = self.selected + delta
            self.selected = None if nxt < 0 else min(nxt, len(self.items) - 1)
        self.update()

    def _row_at(self, pos: QPoint) -> int | None:
        i = (pos.y() - self.PAD) // self.row_h
        return i if 0 <= i < len(self.items) else None

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        h = self._row_at(e.position().toPoint())
        if h != self._hover:
            self._hover = h
            self.update()

    def leaveEvent(self, e) -> None:
        self._hover = None
        self.update()

    def mousePressEvent(self, e: QMouseEvent) -> None:
        i = self._row_at(e.position().toPoint())
        if i is not None and e.button() == Qt.LeftButton:
            self.picked.emit(i)
        e.accept()

    def paintEvent(self, _e) -> None:
        c = self._colors
        if not c:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        frame = QPainterPath()
        frame.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        p.fillPath(frame, c["bg"])
        p.setPen(c["border"])
        p.drawPath(frame)
        fm = QFontMetricsF(self._font)
        p.setFont(self._font)
        rh = self.row_h
        for i, item in enumerate(self.items):
            r = QRect(self.PAD, self.PAD + i * rh, self.width() - self.PAD * 2, rh)
            if i == self.selected or i == self._hover:
                hl = QPainterPath()
                hl.addRoundedRect(QRectF(r), 6, 6)
                p.fillPath(hl, c["selected"] if i == self.selected else c["hover"])
            if self._icon:
                px = self._icon("braces" if item.kind == "snippet" else "clock",
                                c["accent"].name() if item.kind == "snippet" else c["muted"].name())
                p.drawPixmap(r.left() + 8, r.top() + (rh - 14) // 2, px)
            x = r.left() + 32
            avail = r.right() - x - 6
            text = item.command
            head = text[:len(self.prefix)] if text.startswith(self.prefix) else ""
            tail = text[len(head):]
            if fm.horizontalAdvance(text) > avail:
                tail = fm.elidedText(tail, Qt.ElideRight, max(10, avail - fm.horizontalAdvance(head)))
            if head:
                p.setPen(c["match"])
                p.drawText(QRectF(x, r.top(), avail, rh), Qt.AlignVCenter | Qt.AlignLeft, head)
                x += fm.horizontalAdvance(head)
            p.setPen(c["text"])
            p.drawText(QRectF(x, r.top(), max(0, r.right() - x), rh), Qt.AlignVCenter | Qt.AlignLeft, tail)
        p.end()
