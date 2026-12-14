"""The Rust-emulator screen adapter: same behaviour the widget relies on from the pyte screen."""
from __future__ import annotations

import pytest

from app.terminal.engine.rust_backend import RustBackend
from app.terminal.screen import BRACKETED_PASTE, DECCKM

pytestmark = pytest.mark.skipif(not RustBackend().is_available(), reason="native engine not installed")


def screen(cols=20, rows=3, scrollback=100):
    from app.terminal.rust_screen import RustScreen

    return RustScreen(cols, rows, scrollback)


def test_scrollback_captures_scrolled_lines():
    s = screen()
    s.feed("one\r\ntwo\r\nthree\r\nfour\r\nfive")
    assert [s.line_text(i) for i in range(len(s.history))] == ["one", "two"]
    assert s.line_text(2) == "three" and s.total_lines == 5 and s.line_text(4) == "five"
    assert [r[0].data for r in s.history] == ["o", "t"]
    assert s.content_version > 0


def test_clear_scrollback_and_reset():
    s = screen(20, 2)
    s.feed("a\r\nb\r\nc\r\n")
    assert len(s.history)
    s.clear_history()
    assert len(s.history) == 0
    s.feed("xyz")
    s.reset()
    assert s.line_text(0) == "" and (s.cursor.x, s.cursor.y) == (0, 0)


def test_alternate_screen_restores_main_buffer():
    s = screen()
    s.feed("prompt$ ")
    s.feed("\x1b[?1049h")
    assert s.in_alt and s.line_text(len(s.history)) == ""
    s.feed("VIM CONTENT\r\n\r\n\r\n\r\n")
    assert len(s.history) == 0                     # the alternate screen never adds scrollback
    s.feed("\x1b[?1049l")
    assert not s.in_alt and s.buffer[0][0].data == "p"


def test_resize_keeps_cursor_line_visible():
    s = screen(20, 10)
    s.feed("\r\n".join(f"line{i}" for i in range(9)))
    s.resize(4, 15)
    assert s.lines == 4 and s.columns == 15
    assert s.line_text(len(s.history) + 3) == "line8"
    assert s.cursor.y == 3


def test_device_reports_go_to_pty():
    s = screen()
    sent = []
    s.on_write = sent.append
    s.feed("ab\x1b[6n")
    assert sent == ["\x1b[1;3R"]


def test_modes_title_and_bell():
    s = screen()
    titles, bells = [], []
    s.on_title, s.on_bell = titles.append, lambda: bells.append(1)
    s.feed("\x1b[?1h\x1b[?2004h\x1b]0;hello\x07\x07")
    assert DECCKM in s.mode and BRACKETED_PASTE in s.mode
    assert titles == ["hello"] and s.title == "hello" and bells == [1]
    s.feed("\x1b[?1l\x1b[?2004l")
    assert DECCKM not in s.mode and BRACKETED_PASTE not in s.mode


def test_cells_colors_and_wide_chars():
    s = screen(10, 2)
    s.feed("\x1b[1;31mR\x1b[0m世")
    row = s.buffer[0]
    assert (row[0].data, row[0].fg, row[0].bold) == ("R", "red", True)
    assert (row[1].data, row[2].data) == ("世", "")         # pyte convention for wide characters
    assert s.cursor.x == 3
    s.feed("\x1b[?25l")
    assert s.cursor.hidden


def test_line_break_hook_sees_row_before_newline():
    s = screen(20, 3)
    seen = []
    s.on_line_break = lambda: seen.append(s.line_text(len(s.history) + s.cursor.y))
    s.feed("$ ls\r\nfile\r\n")
    assert seen == ["$ ls"]


def test_share_snapshot_replays(qtbot):
    from app.terminal.share_registry import screen_to_ansi

    s = screen(20, 3)
    s.feed("\x1b[32mgreen\x1b[0m\r\nb\r\nc\r\nd")
    ansi = screen_to_ansi(s)
    copy = screen(20, 3)
    copy.feed(ansi)
    assert copy.line_text(len(copy.history) + 2) == "d" and "green" in ansi


def test_widget_renders_and_selects_with_rust_emulator(qtbot):
    from PySide6.QtGui import QGuiApplication

    from app.terminal.terminal_widget import TerminalView

    v = TerminalView(font_size=10, emulator="rust")
    qtbot.addWidget(v)
    assert v.emulator == "rust"
    v.resize(400, 200)
    v.show()
    v.feed("hello \x1b[31mworld\x1b[0m 世界\r\nsecond")
    v.grab()                                              # paints every visible row
    v._sel_anchor, v._sel_end = (0, 0), (0, 5)
    assert v.selected_text() == "hello"
    assert v.copy_selection() and QGuiApplication.clipboard().text() == "hello"
    assert v.search("second") == 1
    sent = []
    v.send.connect(sent.append)
    v.feed("\x1b[?2004h")
    QGuiApplication.clipboard().setText("ls")
    v.paste()
    assert sent[-1] == "\x1b[200~ls\x1b[201~"


def test_widget_falls_back_to_pyte_when_rust_cannot_load(qtbot, monkeypatch):
    import sys

    from app.terminal.terminal_widget import TerminalView

    monkeypatch.setitem(sys.modules, "termora_engine", None)       # import fails
    v = TerminalView(emulator="rust")
    qtbot.addWidget(v)
    assert v.emulator == "pyte"
