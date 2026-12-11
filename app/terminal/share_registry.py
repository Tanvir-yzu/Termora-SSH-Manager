"""Terminal registry: one place where open terminal panes can be found by an id, watched and typed into.

Used by the plugin API (``terminal.*`` methods, app/plugins/api.py) so a permitted plugin can stream a
terminal's output and, after the user approves it for that terminal, send keystrokes. The registry itself
knows nothing about plugins; panes register themselves (app/ui/components/terminal_pane.py).

A registered pane provides::

    share_info() -> dict          title, kind, server (Server | None), cols, rows, running
    share_snapshot() -> str       the current screen as ANSI text (to start a viewer)
    share_write(text) -> bool     send keystrokes to the process (False when it is not running)
"""
from __future__ import annotations

import itertools
import logging

from PySide6.QtCore import QObject, Signal

log = logging.getLogger(__name__)

_ANSI_COLORS = ("black", "red", "green", "brown", "blue", "magenta", "cyan", "white")
_ALIASES = {"yellow": "brown"}


class TerminalRegistry(QObject):
    output = Signal(str, str)        # terminal id, data (as received from the process)
    closed = Signal(str)             # terminal id — the pane was destroyed

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._ids = itertools.count(1)
        self._panes: dict[str, object] = {}

    def register(self, pane) -> str:
        tid = f"t{next(self._ids)}"
        self._panes[tid] = pane
        return tid

    def unregister(self, tid: str) -> None:
        if self._panes.pop(tid, None) is not None:
            self.closed.emit(tid)

    def get(self, tid) -> object | None:
        return self._panes.get(tid) if isinstance(tid, str) else None

    def ids(self) -> list[str]:
        return list(self._panes)

    def info(self, tid: str) -> dict | None:
        pane = self.get(tid)
        if pane is None:
            return None
        try:
            return {"id": tid, **pane.share_info()}
        except RuntimeError:          # Qt object already deleted
            self._panes.pop(tid, None)
            return None


# ------------------------------------------------------------------------------------------ snapshot helper
def _color(value: str, background: bool) -> str:
    if not value or value == "default":
        return ""
    value = _ALIASES.get(value, value)
    base = 40 if background else 30
    if value in _ANSI_COLORS:
        return str(base + _ANSI_COLORS.index(value))
    if value.startswith("bright") and value[6:] in _ANSI_COLORS:
        return str(base + 60 + _ANSI_COLORS.index(value[6:]))
    if len(value) == 6:
        try:
            r, g, b = int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)
        except ValueError:
            return ""
        return f"{48 if background else 38};2;{r};{g};{b}"
    return ""


def _sgr(ch) -> str:
    parts = ["0"]
    if ch.bold:
        parts.append("1")
    if ch.italics:
        parts.append("3")
    if ch.underscore:
        parts.append("4")
    if ch.blink:
        parts.append("5")
    if ch.reverse:
        parts.append("7")
    if ch.strikethrough:
        parts.append("9")
    for code in (_color(ch.fg, False), _color(ch.bg, True)):
        if code:
            parts.append(code)
    return "\x1b[" + ";".join(parts) + "m"


def _row_ansi(cells) -> str:
    # drop trailing default blanks so lines do not wrap in a narrower viewer
    end = len(cells)
    while end and (cells[end - 1].data in ("", " ") and _sgr(cells[end - 1]) == "\x1b[0m"):
        end -= 1
    out, last = [], "\x1b[0m"
    for ch in cells[:end]:
        style = _sgr(ch)
        if style != last:
            out.append(style)
            last = style
        out.append(ch.data or "")       # wide characters: the second cell has data ""
    if last != "\x1b[0m":
        out.append("\x1b[0m")
    return "".join(out)


def screen_to_ansi(screen, scrollback: int = 200) -> str:
    """The visible screen (plus up to ``scrollback`` history lines on the main screen) as ANSI text that a
    terminal emulator of the same size can replay; ends with the cursor at its current position."""
    lines: list[str] = []
    history = getattr(screen, "history", None)
    in_alt = bool(getattr(screen, "in_alt", False))
    if history is not None and not in_alt and scrollback > 0:
        for row in list(history)[-scrollback:]:
            lines.append(_row_ansi(row[: screen.columns]))
    for y in range(screen.lines):
        row = screen.buffer[y]
        lines.append(_row_ansi([row[x] for x in range(screen.columns)]))
    body = "\x1b[0m" + "\r\n".join(lines)
    # cursor: rows counted from the top of the visible screen
    return body + f"\x1b[{screen.cursor.y + 1};{screen.cursor.x + 1}H"
