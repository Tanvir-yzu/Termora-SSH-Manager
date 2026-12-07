"""pyte screen extended with scrollback, alternate screen buffer, title and
device-report plumbing needed for a real interactive terminal."""
from __future__ import annotations

import copy
from collections import deque
from typing import Any, Callable

import pyte
from pyte.screens import Char, Margins

DECCKM = 1 << 5            # application cursor keys
BRACKETED_PASTE = 2004 << 5
_ALT_MODES = (1049, 1047, 47)


class TerminalScreen(pyte.Screen):
    def __init__(self, columns: int, lines: int, scrollback: int = 5000):
        self.history: deque[list[Char]] = deque(maxlen=max(100, scrollback))
        self.in_alt = False
        self._saved_main: tuple[dict[int, dict[int, Char]], Any] | None = None
        self.on_write: Callable[[str], None] | None = None
        self.on_title: Callable[[str], None] | None = None
        self.on_bell: Callable[[], None] | None = None
        self.on_line_break: Callable[[], None] | None = None  # before a line feed / clear / alt switch
        self.content_version = 0  # bumps on every scrollback append (for selection anchoring)
        super().__init__(columns, lines)

    # -- process I/O ------------------------------------------------------------------
    def write_process_input(self, data: str) -> None:  # DA / DSR replies go back to the PTY
        if self.on_write:
            self.on_write(data)

    def set_title(self, param: str) -> None:
        super().set_title(param)
        if self.on_title:
            self.on_title(param)

    def bell(self, *args: Any) -> None:
        if self.on_bell:
            self.on_bell()

    # -- scrollback ------------------------------------------------------------------------
    def _line_break(self) -> None:
        if self.on_line_break:
            self.on_line_break()

    def index(self) -> None:
        self._line_break()
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == bottom and top == 0 and not self.in_alt:
            row = self.buffer[top]
            self.history.append([row[x] for x in range(self.columns)])
            self.content_version += 1
        super().index()

    def erase_in_display(self, how: int = 0, *args: Any, **kwargs: Any) -> None:
        if how in (2, 3):
            self._line_break()
        if how == 3:
            self.history.clear()
        super().erase_in_display(how, *args, **kwargs)

    def clear_history(self) -> None:
        self.history.clear()

    # -- alternate screen (vim, less, htop ...) ------------------------------------------------
    def set_mode(self, *modes: int, **kwargs: Any) -> None:
        if kwargs.get("private") and any(m in _ALT_MODES for m in modes):
            self._enter_alt()
            modes = tuple(m for m in modes if m not in _ALT_MODES)
            if not modes:
                return
        super().set_mode(*modes, **kwargs)

    def reset_mode(self, *modes: int, **kwargs: Any) -> None:
        if kwargs.get("private") and any(m in _ALT_MODES for m in modes):
            self._leave_alt()
            modes = tuple(m for m in modes if m not in _ALT_MODES)
            if not modes:
                return
        super().reset_mode(*modes, **kwargs)

    def _enter_alt(self) -> None:
        if self.in_alt:
            return
        self._line_break()
        saved = {y: dict(row) for y, row in self.buffer.items()}
        self._saved_main = (saved, copy.copy(self.cursor))
        self.in_alt = True
        self.buffer.clear()
        self.dirty.update(range(self.lines))

    def _leave_alt(self) -> None:
        if not self.in_alt:
            return
        self.in_alt = False
        self.buffer.clear()
        if self._saved_main:
            rows, cursor = self._saved_main
            for y, row in rows.items():
                if y < self.lines:
                    self.buffer[y].update({x: c for x, c in row.items() if x < self.columns})
            self.cursor = cursor
            self.ensure_hbounds()
            self.ensure_vbounds()
        self._saved_main = None
        self.dirty.update(range(self.lines))

    # -- resize keeping the bottom (shell prompt) visible -------------------------------------------
    def resize(self, lines: int | None = None, columns: int | None = None) -> None:
        lines = lines or self.lines
        columns = columns or self.columns
        if lines == self.lines and columns == self.columns:
            return
        if lines < self.lines:
            excess = max(0, self.cursor.y - (lines - 1))
            if excess:
                if not self.in_alt:
                    for y in range(excess):
                        row = self.buffer[y]
                        self.history.append([row[x] for x in range(self.columns)])
                        self.content_version += 1
                shifted = {y - excess: row for y, row in self.buffer.items() if y >= excess}
                self.buffer.clear()
                self.buffer.update(shifted)
                self.cursor.y -= excess
            for y in [y for y in self.buffer if y >= lines]:
                del self.buffer[y]
        if columns < self.columns:
            for row in self.buffer.values():
                for x in range(columns, self.columns):
                    row.pop(x, None)
        self.lines, self.columns = lines, columns
        self.set_margins()
        self.ensure_hbounds()
        self.ensure_vbounds()
        self.dirty.update(range(lines))

    # -- helpers for the view ----------------------------------------------------------------------
    @property
    def total_lines(self) -> int:
        return len(self.history) + self.lines

    def line(self, index: int) -> list[Char]:
        """Absolute line ``index`` across scrollback (0 = oldest) and screen."""
        h = len(self.history)
        if index < h:
            row = self.history[index]
            if len(row) < self.columns:
                return row + [self.default_char] * (self.columns - len(row))
            return row[: self.columns]
        row = self.buffer[index - h]
        return [row[x] for x in range(self.columns)]

    def line_text(self, index: int) -> str:
        return "".join(c.data for c in self.line(index)).rstrip()
