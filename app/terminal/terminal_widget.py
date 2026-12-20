"""Custom-painted VT terminal widget.

Pipeline:  PTY bytes -> pyte.Stream -> TerminalScreen (cells) -> QPainter.
Keyboard input is translated to VT sequences and written to the PTY.
"""
from __future__ import annotations

import logging
import math
import re
from typing import Callable

import pyte
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QFontInfo, QFontMetricsF, QGuiApplication, QKeyEvent,
                           QMouseEvent, QPainter, QPaintEvent, QResizeEvent, QWheelEvent)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QScrollBar, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from app.terminal.autocomplete import InputTracker, Suggestion, SuggestionPopup, should_record
from app.terminal.paste_guard import has_controls, strip_controls
from app.terminal.screen import BRACKETED_PASTE, DECCKM, TerminalScreen

log = logging.getLogger(__name__)

from app.terminal.color_schemes import SCHEMES as _SCHEMES  # noqa: E402
from app.terminal.color_schemes import get_scheme  # noqa: E402

# Renderer colour tables by scheme id (plus the legacy "dark"/"light" aliases).
SCHEMES: dict[str, dict[str, str]] = {k: s.colors() for k, s in _SCHEMES.items()}
SCHEMES["dark"] = SCHEMES["openssh-dark"]
SCHEMES["light"] = SCHEMES["openssh-light"]


def _mix(a: str, b: str, t: float) -> str:
    ca, cb = QColor(a), QColor(b)
    return QColor(round(ca.red() + (cb.red() - ca.red()) * t), round(ca.green() + (cb.green() - ca.green()) * t),
                  round(ca.blue() + (cb.blue() - ca.blue()) * t)).name()


def popup_colors(scheme_id: str) -> dict[str, str]:
    """Suggestion-popup colours derived from the terminal scheme, so the popup always matches it."""
    s = get_scheme(scheme_id)
    bg, fg = s.background, s.foreground
    accent = s.normal[4]
    return {"bg": _mix(bg, fg, 0.07), "border": _mix(bg, fg, 0.22), "hover": _mix(bg, fg, 0.13),
            "selected": s.selection, "text": fg, "muted": _mix(fg, bg, 0.4), "match": accent, "accent": accent}


# Breathing room around the text grid and a slightly taller line for readability.
PAD_X, PAD_Y = 12, 10
LINE_HEIGHT = 1.12
MIN_FONT, MAX_FONT = 9, 40

_KEYMAP = {
    Qt.Key_Up: "A", Qt.Key_Down: "B", Qt.Key_Right: "C", Qt.Key_Left: "D",
}
_TILDE = {
    Qt.Key_Insert: 2, Qt.Key_Delete: 3, Qt.Key_PageUp: 5, Qt.Key_PageDown: 6,
    Qt.Key_F5: 15, Qt.Key_F6: 17, Qt.Key_F7: 18, Qt.Key_F8: 19, Qt.Key_F9: 20, Qt.Key_F10: 21,
    Qt.Key_F11: 23, Qt.Key_F12: 24,
}
_SS3 = {Qt.Key_F1: "P", Qt.Key_F2: "Q", Qt.Key_F3: "R", Qt.Key_F4: "S"}


def _modifier_param(mods: Qt.KeyboardModifier) -> int:
    p = 1
    if mods & Qt.ShiftModifier:
        p += 1
    if mods & Qt.AltModifier:
        p += 2
    if mods & Qt.ControlModifier:
        p += 4
    return p


def key_to_sequence(key: int, text: str, mods: Qt.KeyboardModifier, app_cursor: bool) -> str | None:
    """Translate a Qt key event into the byte sequence a VT/xterm terminal sends."""
    ctrl = bool(mods & Qt.ControlModifier)
    alt = bool(mods & Qt.AltModifier)
    shift = bool(mods & Qt.ShiftModifier)
    mp = _modifier_param(mods)

    if key in _KEYMAP:
        c = _KEYMAP[key]
        if mp > 1:
            return f"\x1b[1;{mp}{c}"
        return ("\x1bO" if app_cursor else "\x1b[") + c
    if key in (Qt.Key_Home, Qt.Key_End):
        c = "H" if key == Qt.Key_Home else "F"
        if mp > 1:
            return f"\x1b[1;{mp}{c}"
        return ("\x1bO" if app_cursor else "\x1b[") + c
    if key in _TILDE:
        n = _TILDE[key]
        return f"\x1b[{n};{mp}~" if mp > 1 else f"\x1b[{n}~"
    if key in _SS3:
        return f"\x1b[1;{mp}{_SS3[key]}" if mp > 1 else "\x1bO" + _SS3[key]
    if key in (Qt.Key_Return, Qt.Key_Enter):
        return "\x1b\r" if alt else "\r"
    if key == Qt.Key_Backspace:
        seq = "\x08" if ctrl else "\x7f"
        return "\x1b" + seq if alt else seq
    if key == Qt.Key_Tab:
        return "\t"
    if key == Qt.Key_Backtab:
        return "\x1b[Z"
    if key == Qt.Key_Escape:
        return "\x1b"
    if ctrl and not alt:
        if Qt.Key_A <= key <= Qt.Key_Z:
            return chr(key - Qt.Key_A + 1)
        specials = {Qt.Key_Space: "\x00", Qt.Key_At: "\x00", Qt.Key_BracketLeft: "\x1b",
                    Qt.Key_Backslash: "\x1c", Qt.Key_BracketRight: "\x1d", Qt.Key_AsciiCircum: "\x1e",
                    Qt.Key_Underscore: "\x1f", Qt.Key_Minus: "\x1f", Qt.Key_2: "\x00", Qt.Key_6: "\x1e",
                    Qt.Key_Slash: "\x1f", Qt.Key_Question: "\x7f"}
        if key in specials:
            return specials[key]
    if text:
        if alt and not ctrl and len(text) == 1:
            return "\x1b" + text
        return text
    _ = shift
    return None


# Only web links are clickable: a remote server controls what is printed, so schemes such as file:, ms-settings:
# or custom app handlers are never opened from terminal output.
_URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
_TRAILING = ".,;:!?*"
_PAIRS = {")": "(", "]": "[", "}": "{"}


def find_links(text: str) -> list[tuple[int, int, str]]:
    """Web links in one line of terminal text, as (start, end, url) with ``end`` exclusive.

    Trailing punctuation and unbalanced closing brackets are not part of the link, so
    "see http://localhost:5173/." and "(http://example.com)" give the bare URL.
    """
    out: list[tuple[int, int, str]] = []
    for m in _URL_RE.finditer(text):
        url = m.group(0)
        while url:
            last = url[-1]
            if last in _TRAILING or (last in _PAIRS and url.count(last) > url.count(_PAIRS[last])):
                url = url[:-1]
            else:
                break
        if "://" in url and not url.endswith("://"):
            out.append((m.start(), m.start() + len(url), url))
    return out


def make_screen(emulator: str, columns: int, lines: int, scrollback: int):
    """(screen, stream, name). ``"rust"`` uses the native emulator when it can be loaded; anything
    else, or a failure to load it, gives the pyte screen (never an error)."""
    if emulator == "rust":
        try:
            from app.terminal.rust_screen import RustScreen

            screen = RustScreen(columns, lines, scrollback)
            return screen, screen, "rust"
        except Exception as e:  # noqa: BLE001 - fall back to the always-available pyte emulator
            logging.getLogger(__name__).warning("Rust emulator unavailable, using pyte: %s", e)
    screen = TerminalScreen(columns, lines, scrollback)
    return screen, pyte.Stream(screen), "pyte"


class TerminalView(QWidget):
    """The painted character grid. Hosted by :class:`TerminalWidget` with a scrollbar."""

    send = Signal(str)               # bytes for the PTY
    size_changed = Signal(int, int)  # cols, rows
    title_changed = Signal(str)
    scroll_changed = Signal()
    scheme_changed = Signal(str)      # background colour
    font_size_changed = Signal(int)
    command_entered = Signal(str)   # a command the user ran at the shell prompt (for suggestions)
    find_requested = Signal()        # the user asked to open the in-terminal search bar

    def __init__(self, parent: QWidget | None = None, *, font_family: str = "Cascadia Mono",
                 font_size: int = 11, scrollback: int = 5000, scheme: str = "dark",
                 copy_on_select: bool = False, emulator: str = "pyte"):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WA_InputMethodEnabled)
        self.setMouseTracking(True)            # hovering a link underlines it
        self.setCursor(Qt.IBeamCursor)
        self._hover_link: tuple[int, int, int, str] | None = None   # (line, start col, end col, url)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.screen, self.stream, self.emulator = make_screen(emulator, 80, 24, scrollback)
        self.screen.on_write = self.send.emit
        self.screen.on_title = self.title_changed.emit
        self.scroll_offset = 0  # lines scrolled up from the bottom
        self.copy_on_select = copy_on_select
        self._sel_anchor: tuple[int, int] | None = None
        self._sel_end: tuple[int, int] | None = None
        self._selecting = False
        self._cursor_on = True
        self._colors: dict[str, QColor] = {}
        self._search_query = ""
        self._search_matches: list[tuple[int, int, int]] = []   # (line, start col, end col)
        self._search_by_line: dict[int, list[tuple[int, int]]] = {}
        self._search_index = -1
        self._search_match = QColor("#F59E0B")
        self._search_current = QColor("#F59E0B")
        self.context_actions: list[tuple[str, Callable[[], None]]] = []
        # extra entries computed when the menu opens (plugin context-menu items)
        self.context_actions_provider: Callable[[], list[tuple[str, Callable[[], None]]]] | None = None
        # autocomplete
        self.suggestion_provider: Callable[[str], list[Suggestion]] | None = None
        self.suggestions_enabled = True
        self.tracker = InputTracker(self.screen, self.command_entered.emit)
        self.popup = SuggestionPopup(self)
        self.popup.picked.connect(lambda i: self._accept_suggestion(i, run=False))
        self._icon_cache: dict[tuple[str, str], object] = {}
        self._scheme_name = scheme
        self._suggest_timer = QTimer(self, singleShot=True, interval=30, timeout=self._refresh_suggestions)
        self.set_scheme(scheme)
        self.set_font(font_family, font_size)

        self._repaint = QTimer(self, singleShot=True, interval=16, timeout=self.update)
        self._blink = QTimer(self, interval=600, timeout=self._toggle_cursor)
        self._blink.start()
        self._resize_timer = QTimer(self, singleShot=True, interval=60, timeout=self._apply_resize)

    # -- configuration ---------------------------------------------------------------------
    def set_scheme(self, name: str) -> None:
        scheme = SCHEMES.get(name, SCHEMES["openssh-dark"])
        self._colors = {k: QColor(v) for k, v in scheme.items()}
        self._hex_cache: dict[str, QColor] = {}
        self._scheme_name = name if name in SCHEMES else "openssh-dark"
        yellow = self._colors.get("brown", QColor("#F59E0B"))
        self._search_match = QColor(yellow)
        self._search_match.setAlpha(70)
        self._search_current = QColor(yellow)
        self._search_current.setAlpha(150)
        self.scheme_changed.emit(scheme["background"])
        self._configure_popup()
        self.update()

    def _configure_popup(self) -> None:
        if hasattr(self, "_font") and hasattr(self, "popup"):
            self.popup.configure(self._font, popup_colors(self._scheme_name), self._icon)
            self.popup.hide()

    def _icon(self, name: str, color: str):
        key = (name, color)
        if key not in self._icon_cache:
            from app.ui.components import icons   # lazy: keeps the terminal package free of UI imports
            self._icon_cache[key] = icons.pixmap(name, color, 14)
        return self._icon_cache[key]

    def set_font(self, family: str, size: int) -> None:
        f = QFont(family)
        f.setStyleHint(QFont.Monospace)
        f.setFixedPitch(True)
        f.setPointSize(max(6, min(40, int(size))))
        if not QFontInfo(f).fixedPitch():  # requested family missing -> proportional substitute
            fallback = QFont("Consolas")
            fallback.setPointSize(f.pointSize())
            fallback.setStyleHint(QFont.Monospace)
            f = fallback
        self._font = f
        self._bold = QFont(f)
        self._bold.setBold(True)
        self._italic = QFont(f)
        self._italic.setItalic(True)
        fm = QFontMetricsF(f)
        self.cell_w = max(1.0, fm.horizontalAdvance("M"))
        self.cell_h = math.ceil(fm.lineSpacing() * LINE_HEIGHT)
        self.ascent = fm.ascent()
        self.font_size_changed.emit(self.font_size)
        self._configure_popup()
        self._schedule_resize()
        self.update()

    def zoom(self, delta: int) -> None:
        self.set_font(self._font.family(), max(MIN_FONT, min(MAX_FONT, self._font.pointSize() + delta)))

    @property
    def font_size(self) -> int:
        return self._font.pointSize()

    # -- data ---------------------------------------------------------------------------------
    def feed(self, data: str) -> None:
        if self._hover_link is not None:      # the text under the mouse may change
            self._set_hover(None)
        before = len(self.screen.history)
        self.stream.feed(data)
        if self.scroll_offset:
            # keep the viewport anchored on the same content while new lines arrive
            grown = len(self.screen.history) - before
            self.scroll_offset = min(self.scroll_offset + max(0, grown), len(self.screen.history))
        self._cursor_on = True
        self.scroll_changed.emit()
        if self.tracker.anchor is not None and self.suggestions_enabled:
            self._suggest_timer.start()   # the echo of what was typed has arrived
        if not self._repaint.isActive():
            self._repaint.start()

    def write_local(self, text: str) -> None:
        """Display a local status message inside the terminal."""
        self.feed(text.replace("\n", "\r\n"))

    def reset(self) -> None:
        self.tracker.reset()
        self._hide_popup()
        self.screen.reset()
        self.screen.clear_history()
        self.scroll_offset = 0
        self.clear_selection()
        self.scroll_changed.emit()
        self.update()

    # -- geometry -----------------------------------------------------------------------------
    @property
    def grid_size(self) -> tuple[int, int]:
        cols = max(20, int((self.width() - 2 * PAD_X) / self.cell_w))
        rows = max(5, int((self.height() - 2 * PAD_Y) / self.cell_h))
        return cols, rows

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._hide_popup()
        self._schedule_resize()

    def _schedule_resize(self) -> None:
        if hasattr(self, "_resize_timer"):
            self._resize_timer.start()

    def _apply_resize(self) -> None:
        cols, rows = self.grid_size
        if (cols, rows) != (self.screen.columns, self.screen.lines):
            self.screen.resize(rows, cols)
            self.size_changed.emit(cols, rows)
            self.scroll_changed.emit()
            self.update()

    def _cell_at(self, pos: QPoint) -> tuple[int, int]:
        col = int(max(0, pos.x() - PAD_X) / self.cell_w)
        row = int(max(0, pos.y() - PAD_Y) / self.cell_h)
        col = min(col, self.screen.columns - 1)
        row = min(row, self.screen.lines - 1)
        return self._top_line() + row, col

    def _top_line(self) -> int:
        return len(self.screen.history) - self.scroll_offset

    # -- painting ------------------------------------------------------------------------------
    def _color(self, name: str, default_key: str, bold: bool = False) -> QColor:
        if name == "default":
            return self._colors[default_key]
        if bold and name in ("black", "red", "green", "brown", "blue", "magenta", "cyan", "white"):
            name = "bright" + name
        c = self._colors.get(name)
        if c is not None:
            return c
        c = self._hex_cache.get(name)
        if c is None:
            c = QColor("#" + name) if len(name) == 6 else self._colors[default_key]
            if not c.isValid():
                c = self._colors[default_key]
            self._hex_cache[name] = c
        return c

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        bg_default = self._colors["background"]
        p.fillRect(self.rect(), bg_default)
        scr = self.screen
        top = self._top_line()
        sel = self._selection_range()
        sel_color = self._colors["selection"]
        cw, ch = self.cell_w, self.cell_h
        x0, y0 = float(PAD_X), float(PAD_Y)
        first_row = max(0, int((event.rect().top() - y0) // ch))
        last_row = min(scr.lines - 1, int((event.rect().bottom() - y0) // ch) + 1)
        for row in range(first_row, last_row + 1):
            abs_line = top + row
            if abs_line >= scr.total_lines:
                break
            cells = scr.line(abs_line)
            y = y0 + row * ch
            x = 0
            n = len(cells)
            has_search = bool(self._search_by_line)
            while x < n:
                c = cells[x]
                fg_name, bg_name = c.fg, c.bg
                reverse = c.reverse
                selected = sel is not None and self._in_selection(sel, abs_line, x)
                sk = self._match_kind(abs_line, x) if has_search else 0
                key = (fg_name, bg_name, c.bold, c.italics, c.underscore, c.strikethrough, reverse, selected, sk)
                start = x
                chars = [c.data or " "]
                x += 1
                while x < n:
                    d = cells[x]
                    sel2 = sel is not None and self._in_selection(sel, abs_line, x)
                    sk2 = self._match_kind(abs_line, x) if has_search else 0
                    if (d.fg, d.bg, d.bold, d.italics, d.underscore, d.strikethrough, d.reverse, sel2, sk2) != key:
                        break
                    chars.append(d.data if d.data else "")
                    x += 1
                fg = self._color(fg_name, "foreground", c.bold)
                bg = self._color(bg_name, "background")
                if reverse:
                    fg, bg = bg, fg
                if selected:
                    bg = sel_color
                elif sk == 2:
                    bg = self._search_current
                elif sk == 1:
                    bg = self._search_match
                rect = QRectF(x0 + start * cw, y, (x - start) * cw, ch)
                if bg != bg_default:
                    p.fillRect(rect, bg)
                text = "".join(chars)
                if text.strip():
                    p.setFont(self._bold if c.bold else self._italic if c.italics else self._font)
                    p.setPen(fg)
                    if text.isascii():
                        p.drawText(QRectF(rect.x(), y, rect.width() + cw, ch), Qt.AlignLeft | Qt.AlignVCenter, text)
                    else:
                        cx = start
                        for chunk in chars:
                            if chunk:
                                p.drawText(QRectF(x0 + cx * cw, y, cw * 2, ch), Qt.AlignLeft | Qt.AlignVCenter, chunk)
                            cx += 1
                if c.underscore:
                    p.fillRect(QRectF(rect.x(), y + ch - 2, rect.width(), 1), fg)
                if c.strikethrough:
                    p.fillRect(QRectF(rect.x(), y + ch / 2, rect.width(), 1), fg)
        # hovered link
        if self._hover_link is not None:
            line, s, t, _url = self._hover_link
            row = line - top
            if 0 <= row < scr.lines and line < scr.total_lines:
                cells = scr.line(line)
                fg = self._color(cells[s].fg, "foreground", cells[s].bold) if s < len(cells) else \
                    self._colors["foreground"]
                p.fillRect(QRectF(x0 + s * cw, y0 + row * ch + ch - 2, (t - s) * cw, 1), fg)
        # cursor
        if self.scroll_offset == 0 and not scr.cursor.hidden:
            cx = x0 + scr.cursor.x * cw
            cy = y0 + scr.cursor.y * ch
            cur = self._colors["cursor"]
            if self.hasFocus():
                if self._cursor_on:
                    p.fillRect(QRectF(cx, cy, cw, ch), cur)
                    cell = scr.buffer[scr.cursor.y][scr.cursor.x]
                    if cell.data.strip():
                        p.setPen(bg_default)
                        p.setFont(self._bold if cell.bold else self._font)
                        p.drawText(QRectF(cx, cy, cw * 2, ch), Qt.AlignLeft | Qt.AlignVCenter, cell.data)
            else:
                p.setPen(cur)
                p.drawRect(QRectF(cx + 0.5, cy + 0.5, cw - 1, ch - 1))
        p.end()

    def _toggle_cursor(self) -> None:
        self._cursor_on = not self._cursor_on
        if self.scroll_offset == 0 and self.hasFocus():
            cw, ch = self.cell_w, self.cell_h
            self.update(QRect(int(4 + self.screen.cursor.x * cw) - 1, int(2 + self.screen.cursor.y * ch) - 1,
                              int(cw * 2) + 2, int(ch) + 2))

    # -- selection ---------------------------------------------------------------------------------
    def _selection_range(self) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if self._sel_anchor is None or self._sel_end is None or self._sel_anchor == self._sel_end:
            return None
        a, b = sorted([self._sel_anchor, self._sel_end])
        return a, b

    @staticmethod
    def _in_selection(sel, line: int, col: int) -> bool:
        (l1, c1), (l2, c2) = sel
        if line < l1 or line > l2:
            return False
        if l1 == l2:
            return c1 <= col < c2
        if line == l1:
            return col >= c1
        if line == l2:
            return col < c2
        return True

    def selected_text(self) -> str:
        sel = self._selection_range()
        if not sel:
            return ""
        (l1, c1), (l2, c2) = sel
        out = []
        for line in range(l1, l2 + 1):
            cells = self.screen.line(line)
            s = c1 if line == l1 else 0
            e = c2 if line == l2 else len(cells)
            out.append("".join(c.data for c in cells[s:e]).rstrip())
        return "\n".join(out)

    def clear_selection(self) -> None:
        self._sel_anchor = self._sel_end = None
        self.update()

    def select_all(self) -> None:
        self._sel_anchor = (0, 0)
        self._sel_end = (self.screen.total_lines - 1, self.screen.columns)
        self.update()

    def copy_selection(self) -> bool:
        text = self.selected_text()
        if text:
            QGuiApplication.clipboard().setText(text)
            return True
        return False

    def paste(self) -> None:
        self.paste_text(QGuiApplication.clipboard().text())

    def paste_text(self, text: str) -> None:
        """Send ``text`` as if pasted: control characters are removed (so a paste can neither end
        bracketed paste early nor press keys like Ctrl-O), line breaks become CR and bracketed paste
        is honoured."""
        text = strip_controls(text or "")
        if not text:
            return
        text = text.replace("\n", "\r")
        if BRACKETED_PASTE in self.screen.mode:
            text = "\x1b[200~" + text + "\x1b[201~"
        self._to_bottom()
        self.send_input(text)

    # -- links ------------------------------------------------------------------------------------------
    def link_at(self, pos: QPoint) -> tuple[int, int, int, str] | None:
        """The web link under widget position ``pos``, as (line, start col, end col, url)."""
        if pos.x() < PAD_X or pos.y() < PAD_Y or pos.x() >= PAD_X + self.screen.columns * self.cell_w \
                or pos.y() >= PAD_Y + self.screen.lines * self.cell_h:
            return None
        line, col = self._cell_at(pos)
        if line >= self.screen.total_lines:
            return None
        # one character per cell, so string positions are column numbers (wide characters included)
        text = "".join((c.data or " ")[:1] for c in self.screen.line(line))
        for s, t, url in find_links(text):
            if s <= col < t:
                return line, s, t, url
        return None

    def open_link(self, url: str) -> bool:
        if not _URL_RE.fullmatch(url):
            return False
        return QDesktopServices.openUrl(QUrl(url))

    def _set_hover(self, link: tuple[int, int, int, str] | None, ctrl: bool = False) -> None:
        if link != self._hover_link:
            self._hover_link = link
            self.setToolTip(f"{link[3]}\nCtrl+click to open" if link else "")
            self.update()
        self.setCursor(Qt.PointingHandCursor if link and ctrl else Qt.IBeamCursor)

    def leaveEvent(self, e) -> None:
        self._set_hover(None)
        super().leaveEvent(e)

    def keyReleaseEvent(self, e: QKeyEvent) -> None:
        if e.key() == Qt.Key_Control and self._hover_link:
            self._set_hover(self._hover_link, ctrl=False)
        super().keyReleaseEvent(e)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        self.setFocus()
        self._hide_popup(suppress=True)
        if e.button() == Qt.LeftButton and e.modifiers() & Qt.ControlModifier:
            link = self.link_at(e.position().toPoint())
            if link:
                self.open_link(link[3])
                return
        if e.button() == Qt.LeftButton:
            self._sel_anchor = self._sel_end = self._cell_at(e.position().toPoint())
            self._selecting = True
            self.update()
        elif e.button() == Qt.MiddleButton:
            self.paste()

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        pos = e.position().toPoint()
        if not self._selecting:
            self._set_hover(self.link_at(pos), bool(e.modifiers() & Qt.ControlModifier))
            return
        if pos.y() < 0:
            self.scroll_by(1)
        elif pos.y() > self.height():
            self.scroll_by(-1)
        line, col = self._cell_at(pos)
        if pos.x() > self.width() - 6:
            col = self.screen.columns
        self._sel_end = (line, col + (1 if self._sel_anchor and (line, col) >= self._sel_anchor else 0))
        self.update()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        if e.button() == Qt.LeftButton:
            self._selecting = False
            if self.copy_on_select:
                self.copy_selection()

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        line, col = self._cell_at(e.position().toPoint())
        cells = self.screen.line(line)
        is_word = lambda ch: ch.isalnum() or ch in "-_./~:@"  # noqa: E731
        if not is_word(cells[col].data or " "):
            return
        s = col
        while s > 0 and is_word(cells[s - 1].data or " "):
            s -= 1
        t = col
        while t < len(cells) and is_word(cells[t].data or " "):
            t += 1
        self._sel_anchor, self._sel_end = (line, s), (line, t)
        self.update()
        if self.copy_on_select:
            self.copy_selection()

    def contextMenuEvent(self, e) -> None:
        menu = QMenu(self)
        link = self.link_at(e.pos())
        if link:
            url = link[3]
            menu.addAction("Open Link", lambda: self.open_link(url))
            menu.addAction("Copy Link Address", lambda: QGuiApplication.clipboard().setText(url))
            menu.addSeparator()
        a_copy = menu.addAction("Copy\tCtrl+Shift+C")
        a_copy.setEnabled(bool(self.selected_text()))
        a_paste = menu.addAction("Paste\tCtrl+Shift+V")
        menu.addAction("Select All", self.select_all)
        menu.addSeparator()
        menu.addAction("Clear Scrollback", self._clear_scrollback)
        extra = self.context_actions_provider() if self.context_actions_provider else []
        for label, cb in [*self.context_actions, *extra]:
            if label == "-":
                menu.addSeparator()
            else:
                menu.addAction(label, cb)
        chosen = menu.exec(e.globalPos())
        if chosen == a_copy:
            self.copy_selection()
        elif chosen == a_paste:
            self.paste()

    def _clear_scrollback(self) -> None:
        self.clear_scrollback()

    def clear_scrollback(self) -> None:
        self.screen.clear_history()
        self.scroll_offset = 0
        self.clear_selection()
        self.scroll_changed.emit()

    # -- in-terminal search -------------------------------------------------------------------------
    def search(self, text: str) -> int:
        """Run a case-insensitive search over scrollback; returns the match count."""
        self._search_query = text
        self._search_matches = []
        self._search_by_line = {}
        if text:
            needle = text.casefold()
            for line in range(self.screen.total_lines):
                hay = self.screen.line_text(line).casefold()
                pos = 0
                while True:
                    hit = hay.find(needle, pos)
                    if hit < 0:
                        break
                    self._search_matches.append((line, hit, hit + len(text)))
                    pos = hit + 1
            for m in self._search_matches:
                self._search_by_line.setdefault(m[0], []).append((m[1], m[2]))
        self._search_index = 0 if self._search_matches else -1
        if self._search_matches:
            self._reveal_match()
        else:
            self.update()
        return len(self._search_matches)

    def next_match(self, step: int = 1) -> bool:
        if not self._search_matches:
            return False
        self._search_index = (self._search_index + step) % len(self._search_matches)
        self._reveal_match()
        return True

    def prev_match(self) -> bool:
        return self.next_match(-1)

    def clear_search(self) -> None:
        self._search_query = ""
        self._search_matches = []
        self._search_by_line = {}
        self._search_index = -1
        self.update()

    def match_position(self) -> int:
        """1-based index of the current match, or 0 when there are none."""
        return (self._search_index + 1) if self._search_matches else 0

    def _match_kind(self, line: int, col: int) -> int:
        segs = self._search_by_line.get(line)
        if not segs:
            return 0
        current = None
        if 0 <= self._search_index < len(self._search_matches):
            current = self._search_matches[self._search_index]
        for s, e in segs:
            if s <= col < e:
                return 2 if current is not None and current[0] == line and current[1] == s else 1
        return 0

    def _reveal_match(self) -> None:
        if not (0 <= self._search_index < len(self._search_matches)):
            return
        line, _s, _e = self._search_matches[self._search_index]
        top = max(0, line - self.screen.lines // 2)
        top = min(top, len(self.screen.history))
        self.scroll_offset = max(0, len(self.screen.history) - top)
        self.scroll_changed.emit()
        self.update()

    # -- scrolling --------------------------------------------------------------------------------------
    def scroll_by(self, lines: int) -> None:
        new = max(0, min(len(self.screen.history), self.scroll_offset + lines))
        if new != self.scroll_offset:
            self._hide_popup()
            self.scroll_offset = new
            self.scroll_changed.emit()
            self.update()

    def _to_bottom(self) -> None:
        if self.scroll_offset:
            self.scroll_offset = 0
            self.scroll_changed.emit()
            self.update()

    def wheelEvent(self, e: QWheelEvent) -> None:
        steps = e.angleDelta().y() / 120
        if e.modifiers() & Qt.ControlModifier:
            self.zoom(1 if steps > 0 else -1)
            return
        if self.screen.in_alt:
            seq = ("\x1bOA" if DECCKM in self.screen.mode else "\x1b[A") if steps > 0 else \
                  ("\x1bOB" if DECCKM in self.screen.mode else "\x1b[B")
            self.send.emit(seq * int(abs(steps) * 3))
            return
        self.scroll_by(int(steps * 3))

    # -- keyboard -----------------------------------------------------------------------------------------
    def focusNextPrevChild(self, next: bool) -> bool:  # keep Tab inside the terminal
        return False

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        self._cursor_on = True
        self.update()

    def focusOutEvent(self, e) -> None:
        super().focusOutEvent(e)
        self._hide_popup()
        self.update()

    def keyPressEvent(self, e: QKeyEvent) -> None:
        key, mods = e.key(), e.modifiers()
        if key == Qt.Key_Control and self._hover_link:
            self._set_hover(self._hover_link, ctrl=True)
        if self.popup.isVisible() and not mods & (Qt.ControlModifier | Qt.AltModifier) and self._popup_key(key):
            e.accept()
            return
        ctrl_shift = (mods & Qt.ControlModifier) and (mods & Qt.ShiftModifier)
        if ctrl_shift and key == Qt.Key_C:
            self.copy_selection()
            return
        if (ctrl_shift and key == Qt.Key_V) or (mods & Qt.ShiftModifier and key == Qt.Key_Insert):
            self.paste()
            return
        if mods & Qt.ControlModifier and key == Qt.Key_Insert:
            self.copy_selection()
            return
        if mods & Qt.ShiftModifier and key in (Qt.Key_PageUp, Qt.Key_PageDown):
            self.scroll_by((self.screen.lines - 1) * (1 if key == Qt.Key_PageUp else -1))
            return
        if ctrl_shift and key in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom(1)
            return
        if ctrl_shift and key == Qt.Key_Minus:
            self.zoom(-1)
            return
        if ctrl_shift and key == Qt.Key_F:
            self.find_requested.emit()
            return
        if key == Qt.Key_F3 and not (mods & Qt.ControlModifier) and self._search_matches:
            self.next_match(-1 if (mods & Qt.ShiftModifier) else 1)
            return
        seq = key_to_sequence(key, e.text(), mods, DECCKM in self.screen.mode)
        if seq:
            self._to_bottom()
            if self._selection_range():
                self.clear_selection()
            self.send_input(seq)
            e.accept()
            return
        super().keyPressEvent(e)

    def inputMethodEvent(self, e) -> None:
        if e.commitString():
            self.send_input(e.commitString())
        e.accept()

    # -- autocomplete -------------------------------------------------------------------------------
    def send_input(self, data: str) -> None:
        """Everything the user types goes through here so the input tracker sees it."""
        self.tracker.on_send(data)
        self.send.emit(data)
        if self.tracker.anchor is None:
            self._hide_popup()
        elif self.suggestions_enabled:
            self._suggest_timer.start()

    def _popup_key(self, key: int) -> bool:
        """Keys the open suggestion popup consumes. Returns True if handled."""
        pop = self.popup
        if key == Qt.Key_Down:
            pop.move_selection(1)
            return True
        if key == Qt.Key_Up:
            if pop.selected is None:          # not navigating the popup: Up is shell history
                self._hide_popup(suppress=True)
                return False
            pop.move_selection(-1)
            return True
        if key == Qt.Key_Escape:
            self._hide_popup(suppress=True)
            return True
        if pop.selected is not None and key in (Qt.Key_Return, Qt.Key_Enter):
            self._accept_suggestion(pop.selected, run=True)
            return True
        if pop.selected is not None and key in (Qt.Key_Tab, Qt.Key_Right):
            self._accept_suggestion(pop.selected, run=False)
            return True
        return False

    def _accept_suggestion(self, index: int, run: bool) -> None:
        if not 0 <= index < len(self.popup.items):
            return
        command, prefix = self.popup.items[index].command, self.popup.prefix
        self._hide_popup()
        if not command.startswith(prefix):
            return
        self._to_bottom()
        suffix = command[len(prefix):]
        if has_controls(suffix) or "\n" in suffix or "\r" in suffix:
            return                            # suggestions are single-line text; never type control keys
        if suffix:
            self.send.emit(suffix)            # typed as-is; suggestions are single-line text
        if run:
            prompt = self.tracker.prompt
            self.tracker.reset()
            if should_record(command, prompt):
                self.command_entered.emit(command)
            self.send.emit("\r")
        else:
            self.tracker.suppressed = True    # don't pop up again until the next keystroke
        self.setFocus()

    def _hide_popup(self, suppress: bool = False) -> None:
        if hasattr(self, "popup"):
            self.popup.hide()
            self.popup.selected = None
            if suppress:
                self.tracker.suppressed = True

    def _refresh_suggestions(self) -> None:
        if not (self.suggestions_enabled and self.suggestion_provider and self.hasFocus()) \
                or self.scroll_offset or self._selection_range():
            self._hide_popup()
            return
        prefix = self.tracker.current_prefix()
        if not prefix or not prefix.strip():
            self._hide_popup()
            return
        try:
            items = [s for s in self.suggestion_provider(prefix) if s.command != prefix]
        except Exception:  # never let a suggestion lookup break typing
            log.exception("Suggestion lookup failed")
            items = []
        if not items:
            self._hide_popup()
            return
        self.popup.set_items(prefix, items)
        size = self.popup.ideal_size(max(200, self.width() - 16))
        cw, ch = self.cell_w, self.cell_h
        x = int(PAD_X + self.tracker.anchor[1] * cw)  # type: ignore[index]
        x = max(8, min(x, self.width() - 8 - size.width()))
        row = self.screen.cursor.y
        y = int(PAD_Y + (row + 1) * ch + 2)
        if y + size.height() > self.height() - 4:   # no room below the cursor: open above it
            y = max(4, int(PAD_Y + row * ch - 2 - size.height()))
        self.popup.setGeometry(x, y, size.width(), size.height())
        self.popup.show()
        self.popup.raise_()


class TerminalWidget(QWidget):
    """Terminal view plus a scrollbar bound to the scrollback position."""

    def __init__(self, parent: QWidget | None = None, **kwargs):
        super().__init__(parent)
        self.view = TerminalView(self, **kwargs)
        self.bar = QScrollBar(Qt.Vertical, self)
        self.bar.setObjectName("terminalScrollBar")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_find_bar())
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.view, 1)
        row.addWidget(self.bar)
        outer.addLayout(row, 1)
        self._sync = False
        self.view.scroll_changed.connect(self._update_bar)
        self.view.scheme_changed.connect(self._bar_background)
        self.view.find_requested.connect(self._toggle_find)
        self._bar_background(self.view._colors["background"].name())
        self.bar.valueChanged.connect(self._bar_moved)
        self.setFocusProxy(self.view)
        self._update_bar()

    def _build_find_bar(self) -> QFrame:
        bar = QFrame()
        self.find_bar = bar
        bar.setObjectName("TerminalFindBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)
        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("Find in terminal")
        self.find_input.setClearButtonEnabled(True)
        self.find_input.returnPressed.connect(self._find_next)
        self.find_input.textChanged.connect(self._on_find_text)
        self.find_input.installEventFilter(self)
        lay.addWidget(self.find_input, 1)
        self.find_count = QLabel("")
        self.find_count.setObjectName("muted")
        lay.addWidget(self.find_count)
        prev = QToolButton()
        prev.setText("↑")
        prev.setToolTip("Previous match (Shift+F3)")
        prev.setAutoRaise(True)
        prev.clicked.connect(self._find_prev)
        nxt = QToolButton()
        nxt.setText("↓")
        nxt.setToolTip("Next match (F3 / Enter)")
        nxt.setAutoRaise(True)
        nxt.clicked.connect(self._find_next)
        close = QToolButton()
        close.setText("✕")
        close.setToolTip("Close search (Esc)")
        close.setAutoRaise(True)
        close.clicked.connect(self.hide_find)
        for b in (prev, nxt, close):
            lay.addWidget(b)
        bar.hide()
        return bar

    def eventFilter(self, obj, ev) -> bool:
        if obj is self.find_input and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
            self.hide_find()
            return True
        return super().eventFilter(obj, ev)

    def _toggle_find(self) -> None:
        if self.find_bar.isHidden():
            self.find_bar.show()
            self.find_input.setFocus()
            self.find_input.selectAll()
            self._on_find_text(self.find_input.text())
        else:
            self.hide_find()

    def hide_find(self) -> None:
        self.view.clear_search()
        self.find_bar.hide()
        self.view.setFocus()

    def _on_find_text(self, text: str) -> None:
        self.view.search(text)
        self._update_find_count()

    def _find_next(self) -> None:
        if self.view.next_match(1):
            self._update_find_count()

    def _find_prev(self) -> None:
        if self.view.prev_match():
            self._update_find_count()

    def _update_find_count(self) -> None:
        total = len(self.view._search_matches)
        if total:
            self.find_count.setText(f"{self.view.match_position()}/{total}")
        else:
            self.find_count.setText("no matches" if self.find_input.text() else "")

    def _bar_background(self, color: str) -> None:
        fg = QColor(self.view._colors["foreground"])
        handle = f"rgba({fg.red()},{fg.green()},{fg.blue()},70)"
        hover = f"rgba({fg.red()},{fg.green()},{fg.blue()},130)"
        self.bar.setStyleSheet(
            f"QScrollBar:vertical {{ background: {color}; width: 10px; margin: 4px 2px 4px 0; border: none; }}"
            f"QScrollBar::handle:vertical {{ background: {handle}; border-radius: 4px; min-height: 36px; }}"
            f"QScrollBar::handle:vertical:hover {{ background: {hover}; }}"
            f"QScrollBar::handle:vertical:disabled {{ background: {color}; }}"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
            "QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }")

    def _update_bar(self) -> None:
        h = len(self.view.screen.history)
        self.bar.setEnabled(h > 0)
        self._sync = True
        self.bar.setRange(0, h)
        self.bar.setPageStep(self.view.screen.lines)
        self.bar.setValue(h - self.view.scroll_offset)
        self._sync = False

    def _bar_moved(self, value: int) -> None:
        if self._sync:
            return
        h = len(self.view.screen.history)
        self.view.scroll_offset = max(0, h - value)
        self.view.update()
