"""A screen backed by the native Rust emulator, with the interface of :class:`TerminalScreen`.

The terminal widget, search, selection, link detection, command suggestions and plugin terminal
sharing all read the screen through a small pyte-shaped API (``lines``, ``columns``, ``history``,
``line()``, ``buffer[y][x]``, ``cursor``, ``mode``, ``in_alt``, ``title`` ...). This adapter provides
exactly that API on top of ``termora_engine.Emulator`` (alacritty_terminal), so the existing
QPainter renderer draws it unchanged. Cells are pyte ``Char`` tuples; rows are cached until the
next feed/resize.

Used for panes that run on the Rust engine. Differences from the pyte screen:

* ``on_line_break`` fires before the first line feed / clear / alternate-screen switch *of each
  output chunk* (pyte calls it per line feed); the command tracker only needs the first one.
* Scrollback text is exactly what alacritty keeps (reflowed on resize, like modern terminals).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from pyte.screens import Char

from app.terminal.screen import BRACKETED_PASTE, DECCKM

_BREAKS = re.compile(r"\n|\x1b\[[23]J|\x1b\[\?(?:1049|1047|47)[hl]")
_FLAGS = (1, 2, 4, 8, 16)            # bold, italic, underline, reverse, strikethrough
_DEFAULT = Char(" ", "default", "default", False, False, False, False, False, False)
#: pyte stores private modes shifted left by 5 (see app/terminal/screen.py).
MOUSE_REPORTING = 1000 << 5
SGR_MOUSE = 1006 << 5


class _Cursor:
    __slots__ = ("hidden", "x", "y")

    def __init__(self, x: int = 0, y: int = 0, hidden: bool = False):
        self.x, self.y, self.hidden = x, y, hidden


class _History:
    """``len(history)`` and ``history[i]`` / iteration over scrollback rows (oldest first)."""

    def __init__(self, screen: RustScreen):
        self._s = screen

    def __len__(self) -> int:
        return self._s._history_size

    def __getitem__(self, i):
        n = len(self)
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(n))]
        if i < 0:
            i += n
        if not 0 <= i < n:
            raise IndexError(i)
        return self._s._row(i - n)

    def __iter__(self):
        return (self[i] for i in range(len(self)))

    def clear(self) -> None:
        self._s.clear_history()


class _Buffer:
    """``buffer[y][x]`` for visible rows."""

    def __init__(self, screen: RustScreen):
        self._s = screen

    def __getitem__(self, y: int) -> list[Char]:
        if not 0 <= y < self._s.lines:
            return [_DEFAULT] * self._s.columns
        return self._s._row(y)


class RustScreen:
    def __init__(self, columns: int, lines: int, scrollback: int = 5000, module=None):
        if module is None:
            import termora_engine as module
        self._mod = module
        self._scrollback = max(100, scrollback)
        self._emu = module.Emulator(columns, lines, self._scrollback)
        self._rows: dict[int, list[Char]] = {}
        self.history = _History(self)
        self.buffer = _Buffer(self)
        self.cursor = _Cursor()
        self.title = ""
        self.mode: set[int] = set()
        self.in_alt = False
        self.content_version = 0
        self.on_write: Callable[[str], None] | None = None
        self.on_title: Callable[[str], None] | None = None
        self.on_bell: Callable[[], None] | None = None
        self.on_line_break: Callable[[], None] | None = None
        self._sync()

    # -- state -----------------------------------------------------------------------------------------
    def _sync(self) -> None:
        e = self._emu
        self.columns, self.lines = e.columns, e.rows
        before = getattr(self, "_history_size", 0)
        self._history_size = e.history_size
        if self._history_size != before:
            self.content_version += 1
        x, y = e.cursor
        self.cursor.x, self.cursor.y, self.cursor.hidden = min(x, self.columns - 1), y, not e.cursor_visible
        self.in_alt = e.alt_screen
        mode: set[int] = set()
        if e.app_cursor:
            mode.add(DECCKM)
        if e.bracketed_paste:
            mode.add(BRACKETED_PASTE)
        if e.mouse_reporting:
            mode.add(MOUSE_REPORTING)
        if e.sgr_mouse:
            mode.add(SGR_MOUSE)
        self.mode = mode
        self._rows.clear()

    def _row(self, line: int) -> list[Char]:
        """``line``: 0..lines-1 on screen, negative into scrollback."""
        row = self._rows.get(line)
        if row is None:
            row = [Char(t, fg, bg, bool(f & 1), bool(f & 2), bool(f & 4), bool(f & 16), bool(f & 8), False)
                   for t, fg, bg, f in self._emu.line_cells(line)]
            if len(row) < self.columns:
                row += [_DEFAULT] * (self.columns - len(row))
            self._rows[line] = row
        return row

    # -- output ----------------------------------------------------------------------------------------
    def feed(self, data: str) -> None:
        if not data:
            return
        if self.on_line_break is not None:
            m = _BREAKS.search(data)
            if m:
                if m.start():
                    self._feed(data[: m.start()])
                self.on_line_break()
                data = data[m.start():]
        self._feed(data)

    def _feed(self, data: str) -> None:
        for kind, value in self._emu.feed(data):
            if kind == "reply" and self.on_write:
                self.on_write(value)
            elif kind in ("title", "reset_title"):
                self.title = value
                if self.on_title:
                    self.on_title(value)
            elif kind == "bell" and self.on_bell:
                self.on_bell()
        self._sync()

    # -- pyte-compatible API ---------------------------------------------------------------------------
    @property
    def total_lines(self) -> int:
        return self._history_size + self.lines

    def line(self, index: int) -> list[Char]:
        """Absolute line ``index`` across scrollback (0 = oldest) and screen."""
        return self._row(index - self._history_size)

    @property
    def display(self) -> list[str]:
        """Visible rows as strings padded to the width (pyte's ``Screen.display``)."""
        return ["".join(c.data for c in self._row(y)).ljust(self.columns) for y in range(self.lines)]

    def line_text(self, index: int) -> str:
        return "".join(c.data for c in self.line(index)).rstrip()

    def resize(self, lines: int | None = None, columns: int | None = None) -> None:
        lines, columns = lines or self.lines, columns or self.columns
        if (lines, columns) != (self.lines, self.columns):
            self._emu.resize(columns, lines)
            self._sync()

    def reset(self) -> None:
        self._feed("\x1bc")

    def clear_history(self) -> None:
        self._feed("\x1b[3J")

    @property
    def default_char(self) -> Char:
        return _DEFAULT

    def __getattr__(self, name: str) -> Any:     # pragma: no cover - surfaced as a clear error
        raise AttributeError(f"RustScreen has no attribute {name!r} (pyte-only API)")
