"""Pasted / suggested / snippet text can never carry control characters into a terminal (M1)."""
from __future__ import annotations

import json

import pytest

from app.terminal.paste_guard import has_controls, strip_controls
from app.terminal.terminal_widget import BRACKETED_PASTE, TerminalView

BREAKOUT = "ls \x1b[20\x1b[201~1~; touch X\x0f"


def test_strip_controls_removes_c0_del_and_c1_but_keeps_tab_and_newlines():
    out = strip_controls(BREAKOUT)
    assert "\x1b" not in out and "\x0f" not in out and "[201~" not in out.replace("[20[201~1~", "")
    assert out == "ls [20[201~1~; touch X"
    assert strip_controls("a\tb\r\nc\rd\x7fe\x9bf\x85g\x00h") == "a\tb\nc\ndefgh"


def test_has_controls_treats_cr_as_newline():
    assert not has_controls("cd /srv\r\nls\tx\n")
    for bad in ("\x1b", "\x0f", "\x03", "\x7f", "\x9b", "a\x00"):
        assert has_controls("echo " + bad)


@pytest.mark.parametrize("bracketed", [False, True])
def test_paste_text_cannot_break_out(qtbot, bracketed):
    v = TerminalView(font_size=10)
    qtbot.addWidget(v)
    sent = []
    v.send.connect(sent.append)
    if bracketed:
        v.screen.mode.add(BRACKETED_PASTE)
    v.paste_text(BREAKOUT)
    out = sent[-1]
    body = out[len("\x1b[200~"):-len("\x1b[201~")] if bracketed else out
    assert "\x1b" not in body and "\x0f" not in body
    if bracketed:
        assert out.startswith("\x1b[200~") and out.endswith("\x1b[201~") and out.count("\x1b") == 2


def test_paste_of_only_controls_sends_nothing(qtbot):
    v = TerminalView(font_size=10)
    qtbot.addWidget(v)
    sent = []
    v.send.connect(sent.append)
    v.paste_text("\x1b\x0f\x03")
    assert sent == []


def test_suggestion_with_controls_is_not_typed(qtbot):
    from app.terminal.autocomplete import Suggestion
    v = TerminalView(font_size=10)
    qtbot.addWidget(v)
    sent = []
    v.send.connect(sent.append)
    v.popup.prefix = "ls"
    v.popup.items = [Suggestion("ls -la\x0f", "history"), Suggestion("ls -la\nrm x", "history"),
                     Suggestion("ls -lh", "history")]
    v._accept_suggestion(0, run=True)
    v._accept_suggestion(1, run=True)
    assert sent == []
    v._accept_suggestion(2, run=False)
    assert sent == [" -lh"]


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    c = AppContext(tmp_path / "pg.db", credentials=CredentialStore("PasteGuardTest"), openssh=detect(probe_version=False))
    yield c
    c.close()


class _FakeSession:
    def __init__(self):
        self.running = True
        self.sent: list[str] = []

    def write(self, text: str) -> None:
        self.sent.append(text)


def test_use_snippet_refuses_controls_and_import_rejects_them(qtbot, ctx, tmp_path):
    from app.models.models import AuthMethod, Server
    from app.ui.main_window import MainWindow
    from app.ui.pages.terminal_page import TerminalTab
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    page = w.pages["terminal"]
    server = ctx.servers.create(Server(name="s", host="example.com", username="u", auth_method=AuthMethod.AGENT))
    tab = TerminalTab(page, server)
    fake = _FakeSession()
    tab.session = fake
    page.add_session_tab(tab)
    toasts = []
    ctx.bus.toast.connect(lambda m, lvl: toasts.append((m, lvl)))

    assert page.use_snippet(BREAKOUT, True) is False
    assert fake.sent == [] and toasts[-1][1] == "error" and "control characters" in toasts[-1][0]
    assert page.use_snippet("cd /srv\r\nls", False) is True      # line breaks are fine
    assert fake.sent == ["cd /srv\rls"]

    f = tmp_path / "snips.json"
    f.write_text(json.dumps([{"name": "ok", "command": "uptime"}, {"name": "bad", "command": BREAKOUT},
                             {"name": "bad2\x1b", "command": "ls"}]), encoding="utf-8")
    page.snippets.import_json(str(f))
    assert [s.name for s in ctx.snippets.list()] == ["ok"]
    assert toasts[-1][1] == "warning" and "skipped 2" in toasts[-1][0]
    fake.running = False
    w.shutdown()
