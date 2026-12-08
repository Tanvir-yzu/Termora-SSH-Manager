from __future__ import annotations

import pyte
import pytest
from PySide6.QtCore import Qt

from app.terminal.screen import BRACKETED_PASTE, DECCKM, TerminalScreen
from app.terminal.terminal_widget import TerminalView, key_to_sequence


def feed(screen: TerminalScreen, text: str) -> None:
    pyte.Stream(screen).feed(text)


def test_scrollback_captures_scrolled_lines():
    s = TerminalScreen(20, 3, scrollback=100)
    feed(s, "one\r\ntwo\r\nthree\r\nfour\r\nfive")
    assert [s.line_text(i) for i in range(len(s.history))] == ["one", "two"]
    assert s.display[0].rstrip() == "three" and s.display[2].rstrip() == "five"
    assert s.total_lines == 5 and s.line_text(4) == "five"


def test_clear_scrollback_sequence():
    s = TerminalScreen(20, 2)
    feed(s, "a\r\nb\r\nc\r\n")
    assert s.history
    feed(s, "\x1b[3J")
    assert not s.history


def test_alternate_screen_restores_main_buffer():
    s = TerminalScreen(20, 3)
    feed(s, "prompt$ ")
    feed(s, "\x1b[?1049h")
    assert s.in_alt and s.display[0].strip() == ""
    feed(s, "VIM CONTENT\r\n\r\n\r\n\r\n")
    assert not s.history  # alternate screen never pollutes scrollback
    feed(s, "\x1b[?1049l")
    assert not s.in_alt and s.display[0].startswith("prompt$")


def test_resize_keeps_cursor_line_visible():
    s = TerminalScreen(20, 10)
    feed(s, "\r\n".join(f"line{i}" for i in range(9)))
    s.resize(4, 15)
    assert s.lines == 4 and s.columns == 15
    assert s.display[-1].rstrip() == "line8"
    assert s.display[0].rstrip() == "line5"
    assert [s.line_text(i) for i in range(len(s.history))] == [f"line{i}" for i in range(5)]


def test_device_attribute_reply_goes_to_pty():
    s = TerminalScreen(20, 3)
    sent = []
    s.on_write = sent.append
    feed(s, "\x1b[c\x1b[6n")
    assert sent and sent[0].startswith("\x1b[?") and any(x.endswith("R") for x in sent)


def test_modes_tracked():
    s = TerminalScreen(20, 3)
    feed(s, "\x1b[?1h\x1b[?2004h")
    assert DECCKM in s.mode and BRACKETED_PASTE in s.mode


@pytest.mark.parametrize("key,text,mods,app,expected", [
    (Qt.Key_Up, "", Qt.NoModifier, False, "\x1b[A"),
    (Qt.Key_Up, "", Qt.NoModifier, True, "\x1bOA"),
    (Qt.Key_Left, "", Qt.ControlModifier, False, "\x1b[1;5D"),
    (Qt.Key_Return, "\r", Qt.NoModifier, False, "\r"),
    (Qt.Key_Backspace, "\x08", Qt.NoModifier, False, "\x7f"),
    (Qt.Key_C, "\x03", Qt.ControlModifier, False, "\x03"),
    (Qt.Key_D, "\x04", Qt.ControlModifier, False, "\x04"),
    (Qt.Key_Delete, "", Qt.NoModifier, False, "\x1b[3~"),
    (Qt.Key_F1, "", Qt.NoModifier, False, "\x1bOP"),
    (Qt.Key_F5, "", Qt.NoModifier, False, "\x1b[15~"),
    (Qt.Key_X, "x", Qt.AltModifier, False, "\x1bx"),
    (Qt.Key_Tab, "\t", Qt.NoModifier, False, "\t"),
    (Qt.Key_A, "a", Qt.NoModifier, False, "a"),
])
def test_key_mapping(key, text, mods, app, expected):
    assert key_to_sequence(key, text, mods, app) == expected


def test_view_selection_copy_and_bracketed_paste(qtbot):
    from PySide6.QtGui import QGuiApplication
    v = TerminalView(font_size=10)
    qtbot.addWidget(v)
    v.resize(400, 200)
    v.feed("hello world\r\nsecond")
    v._sel_anchor, v._sel_end = (0, 0), (0, 5)
    assert v.selected_text() == "hello"
    assert v.copy_selection() and QGuiApplication.clipboard().text() == "hello"
    sent = []
    v.send.connect(sent.append)
    QGuiApplication.clipboard().setText("ls\nexit")
    v.paste()
    assert sent[-1] == "ls\rexit"
    v.feed("\x1b[?2004h")
    v.paste()
    assert sent[-1] == "\x1b[200~ls\rexit\x1b[201~"


def test_view_resize_emits_grid(qtbot):
    v = TerminalView(font_size=10)
    qtbot.addWidget(v)
    sizes = []
    v.size_changed.connect(lambda c, r: sizes.append((c, r)))
    v.resize(800, 400)
    v.show()
    qtbot.waitUntil(lambda: bool(sizes), timeout=2000)
    c, r = sizes[-1]
    assert (v.screen.columns, v.screen.lines) == (c, r) and c > 40


@pytest.mark.parametrize("text, expected", [
    ("  -> Local:   http://localhost:5173/", ["http://localhost:5173/"]),
    ("see https://example.com/a?b=1&c=2.", ["https://example.com/a?b=1&c=2"]),
    ("(docs: https://example.com/x)", ["https://example.com/x"]),
    ("https://en.wikipedia.org/wiki/Foo_(bar)", ["https://en.wikipedia.org/wiki/Foo_(bar)"]),
    ("two http://a.test and HTTPS://b.test/p", ["http://a.test", "HTTPS://b.test/p"]),
    ("no links: file:///etc/passwd ms-settings:x ftp://x http://", []),
])
def test_find_links(text, expected):
    from app.terminal.terminal_widget import find_links
    links = find_links(text)
    assert [u for _s, _e, u in links] == expected
    assert all(text[s:e] == u for s, e, u in links)


def test_view_ctrl_click_opens_link(qtbot, monkeypatch):
    from PySide6.QtCore import QPoint
    from app.terminal import terminal_widget as tw
    opened = []
    monkeypatch.setattr(tw.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()) or True)
    v = TerminalView(font_size=10)
    qtbot.addWidget(v)
    v.resize(800, 300)
    v.show()
    qtbot.waitExposed(v)
    v._apply_resize()
    v.feed("  \x1b[1;32m->\x1b[0m Local:   \x1b[36mhttp://localhost:\x1b[1m5173\x1b[22m/\x1b[0m\r\nplain line")
    col = "".join(c.data for c in v.screen.line(0)).index("http") + 3
    pos = QPoint(int(tw.PAD_X + col * v.cell_w + 2), int(tw.PAD_Y + v.cell_h / 2))
    assert v.link_at(pos)[3] == "http://localhost:5173/"
    assert v.link_at(QPoint(int(tw.PAD_X + 2), int(tw.PAD_Y + v.cell_h * 1.5))) is None   # "plain line"
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    QApplication.sendEvent(v, QMouseEvent(QEvent.MouseMove, QPointF(pos), v.mapToGlobal(QPointF(pos)),
                                          Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    assert v._hover_link is not None and "Ctrl+click" in v.toolTip()
    qtbot.mouseClick(v, Qt.LeftButton, pos=pos)                  # a plain click selects, it does not open
    assert opened == []
    qtbot.mouseClick(v, Qt.LeftButton, Qt.ControlModifier, pos=pos)
    assert opened == ["http://localhost:5173/"]
    assert not v.open_link("file:///C:/Windows/System32/calc.exe") and len(opened) == 1
