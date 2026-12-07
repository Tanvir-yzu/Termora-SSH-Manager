"""Snippets: storage, migration from schema v1, validation and the terminal-page panel."""
from __future__ import annotations

import sqlite3

import pytest

from app.core.context import AppContext
from app.core.errors import ValidationError
from app.core.openssh import detect
from app.database.db import MIGRATIONS, SCHEMA_VERSION, Database
from app.models.models import Snippet
from app.repositories.repositories import SnippetRepository
from app.security.credentials import CredentialStore
from app.ui.components.snippets import preview, validate_snippet


def test_snippet_crud_and_search(db):
    repo = SnippetRepository(db)
    a = repo.create(Snippet(name="  Restart nginx ", command="sudo systemctl restart nginx"))
    repo.create(Snippet(name="disk", command="df -h"))
    repo.create(Snippet(name="pct", command="echo 100%_done"))
    assert a.id and a.name == "Restart nginx" and a.created_at
    assert [s.name for s in repo.list()] == ["disk", "pct", "Restart nginx"]
    assert [s.name for s in repo.list("NGINX")] == ["Restart nginx"]
    assert [s.name for s in repo.list("%")] == ["pct"]          # LIKE wildcards are literal
    assert [s.name for s in repo.list("_")] == ["pct"]
    a.command = "sudo nginx -t && sudo systemctl reload nginx"
    assert repo.update(a).command.startswith("sudo nginx -t")
    repo.delete(a.id)
    assert repo.get(a.id) is None and repo.count() == 2


def test_v1_database_upgrades_and_keeps_data(tmp_path):
    p = tmp_path / "old.db"
    conn = sqlite3.connect(p)
    conn.executescript(MIGRATIONS[0][1])
    conn.execute("INSERT INTO settings (key, value) VALUES ('theme', '\"light\"')")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    db = Database(p)
    try:
        assert db.schema_version() == SCHEMA_VERSION >= 2
        assert db.query_one("SELECT value FROM settings WHERE key='theme'")[0] == '"light"'
        SnippetRepository(db).create(Snippet(name="x", command="uptime"))
    finally:
        db.close()


def test_validate_snippet():
    assert validate_snippet(" ls ", "ls -la\r\n") == ("ls", "ls -la")
    for name, cmd in (("", "ls"), ("n", "   "), ("n" * 101, "ls"), ("n", "a\x00b")):
        with pytest.raises(ValidationError):
            validate_snippet(name, cmd)
    assert preview("\n  cd /srv\nmake\n") == "cd /srv   (+1 more lines)"


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    c = AppContext(tmp_path / "snip.db", credentials=CredentialStore("SnipTest"), openssh=detect(probe_version=False))
    yield c
    c.close()


class _FakeSession:
    def __init__(self):
        self.running = True
        self.sent: list[str] = []

    def write(self, text: str) -> None:
        self.sent.append(text)


def test_terminal_page_snippet_paste_and_run(qtbot, ctx):
    from app.models.models import AuthMethod, Server
    from app.terminal.terminal_widget import BRACKETED_PASTE
    from app.ui.main_window import MainWindow
    from app.ui.pages.terminal_page import TerminalTab

    w = MainWindow(ctx)
    qtbot.addWidget(w)
    page = w.pages["terminal"]
    snip = ctx.snippets.create(Snippet(name="multi", command="cd /srv\nls"))
    ctx.bus.snippets_changed.emit()
    assert page.snippets.list.count() == 1

    toasts = []
    ctx.bus.toast.connect(lambda m, lvl: toasts.append(lvl))
    assert page.use_snippet("uptime", True) is False          # no session yet
    assert toasts == ["warning"]

    server = ctx.servers.create(Server(name="s", host="example.com", username="u", auth_method=AuthMethod.AGENT))
    tab = TerminalTab(page, server)
    fake = _FakeSession()
    tab.session = fake                                         # _send writes to self.session
    page.add_session_tab(tab)

    page.snippets._apply(snip.id, False)                       # click = paste only
    assert fake.sent == ["cd /srv\rls"]
    fake.sent.clear()
    tab.term.view.screen.mode.add(BRACKETED_PASTE)
    page.snippets._apply(snip.id, True)                        # run = bracketed paste + Enter
    assert fake.sent == ["\x1b[200~cd /srv\rls\x1b[201~", "\r"]

    page.snippets.search.setText("zzz")
    assert page.snippets.list.isHidden() and "match" in page.snippets.empty.text()
    page.snippets.search.clear()
    page.snippets.delete(snip.id, ask=False)
    assert ctx.snippets.count() == 0 and page.snippets.list.count() == 0

    page.show_side(page.snippets)
    page.btn_snippets.click()                    # clicking the shown panel's button hides it
    assert ctx.settings.get("terminal_snippets_visible") is False and page.side.isHidden()
    fake.running = False
    w.shutdown()
