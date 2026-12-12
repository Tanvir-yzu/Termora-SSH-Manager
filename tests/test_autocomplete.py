"""Terminal command suggestions: input tracking on the screen, privacy rules, storage, popup keys."""
from __future__ import annotations

import pyte
import pytest

from app.database.db import Database
from app.models.models import AuthMethod, Server
from app.repositories.repositories import CommandHistoryRepository, ServerRepository
from app.terminal.autocomplete import InputTracker, Suggestion, should_record
from app.terminal.screen import TerminalScreen

PROMPT = "[root@mail ~]# "


class Shell:
    """Minimal echoing 'remote shell' feeding a pyte screen, driven through InputTracker."""

    def __init__(self):
        self.screen = TerminalScreen(80, 24, 100)
        self.stream = pyte.Stream(self.screen)
        self.recorded: list[str] = []
        self.tracker = InputTracker(self.screen, self.recorded.append)
        self.echo = True
        self.out(PROMPT)

    def out(self, text: str) -> None:
        self.stream.feed(text)

    def send(self, data: str) -> None:
        self.tracker.on_send(data)
        if data == "\r":
            self.out("\r\n" + PROMPT)
        elif data == "\x7f":
            self.out("\b \b")
        elif self.echo and not data.startswith("\x1b"):
            self.out(data)

    def type(self, text: str) -> None:
        for ch in text:
            self.send(ch)


def test_tracker_reads_typed_input_and_records_on_enter():
    sh = Shell()
    sh.type("cd /etc/ngin")
    assert sh.tracker.current_prefix() == "cd /etc/ngin"
    sh.send("\x7f")
    assert sh.tracker.current_prefix() == "cd /etc/ngi"
    sh.out("nx/")          # e.g. shell Tab completion printed the rest
    assert sh.tracker.current_prefix() == "cd /etc/nginx/"
    sh.send("\r")
    assert sh.recorded == ["cd /etc/nginx/"]
    assert sh.tracker.anchor is None


def test_tracker_waits_for_late_echo_before_recording():
    """Fast typing / slow link: Enter is pressed before any of the echo has arrived."""
    sh = Shell()
    for ch in "systemctl restart nginx":
        sh.tracker.on_send(ch)                   # keystrokes sent, nothing echoed yet
    sh.tracker.on_send("\r")
    assert sh.recorded == [] and sh.tracker.pending is not None
    sh.out("systemctl restart nginx\r\n")       # echo + newline arrive together
    assert sh.recorded == ["systemctl restart nginx"]
    sh.out(PROMPT)
    sh.out("\r\nmore output\r\n")               # later line breaks don't record anything else
    assert sh.recorded == ["systemctl restart nginx"]


def test_tracker_records_command_that_clears_or_opens_full_screen_app():
    sh = Shell()
    sh.type("vim notes.txt")
    sh.tracker.on_send("\r")
    sh.out("\x1b[?1049h\x1b[H\x1b[2J")          # vim starts before any newline is echoed
    sh.out("\x1b[?1049l")
    sh.out("\r\n" + PROMPT)
    sh.type("clear")
    sh.tracker.on_send("\r")
    sh.out("\x1b[H\x1b[2J\x1b[3J" + PROMPT)
    assert sh.recorded == ["vim notes.txt", "clear"]


def test_tracker_never_records_passwords_or_ignored_lines():
    sh = Shell()
    sh.type("sudo -i")
    sh.send("\r")
    sh.out("\r\n[sudo] password for root: ")
    sh.echo = False                       # password prompts do not echo
    sh.type("hunter2")
    sh.send("\r")
    sh.echo = True
    sh.out("\r\nPassword: ")              # a prompt that does echo is still skipped
    sh.type("secret-token")
    sh.send("\r")
    sh.type(" export API_KEY=abc")        # leading space -> ignored like HISTCONTROL=ignorespace
    sh.send("\r")
    assert sh.recorded == ["sudo -i"]


def test_tracker_alt_screen_ctrl_c_and_history_keys():
    sh = Shell()
    sh.type("ls")
    sh.send("\x03")                        # Ctrl+C abandons the line
    assert sh.tracker.anchor is None
    sh.send("\x1b[A")                      # Up: shell history recall -> no popup until typing
    sh.out("git status")
    assert sh.tracker.current_line() == "git status" and sh.tracker.current_prefix() is None
    sh.type("x")
    assert sh.tracker.current_prefix() == "git statusx"
    sh.send("\r")
    sh.out("\x1b[?1049h")                  # vim
    sh.type("ihello")
    assert sh.tracker.current_prefix() is None
    sh.send("\r")
    assert sh.recorded == ["git statusx"]


def test_tracker_ignores_input_before_prompt_and_redrawn_lines():
    sh = Shell()
    sh.send("\r")
    sh.out("\r\n")                         # cursor at column 0, prompt not printed yet
    sh.type("whoami")
    sh.send("\r")
    sh.type("cd /tmp")
    sh.out("\r(reverse-i-search)`': ")      # Ctrl+R redraws the line -> stop trusting it
    assert sh.tracker.current_prefix() is None
    assert sh.recorded == []


def test_should_record():
    assert should_record("ls -la", "$ ")
    assert not should_record("x", "$ ")
    assert not should_record(" ls", "$ ")
    assert not should_record("ls\x1b[A", "$ ")
    assert not should_record("abc", "Enter passphrase for key: ")
    assert not should_record("a" * 1001, "$ ")


@pytest.fixture
def repo_db(tmp_path):
    db = Database(tmp_path / "h.db")
    servers = ServerRepository(db)
    a = servers.create(Server(name="a", host="a.example", username="u", auth_method=AuthMethod.AGENT))
    b = servers.create(Server(name="b", host="b.example", username="u", auth_method=AuthMethod.AGENT))
    yield db, CommandHistoryRepository(db), a.id, b.id
    db.close()


def test_history_suggest_ranks_this_server_first(repo_db):
    db, repo, a, b = repo_db
    repo.record(b, "cd /opt/other")
    repo.record(a, "cd /etc/nginx/conf.d")
    repo.record(a, "cd /opt/CodeOn_SMS_Gateway")
    repo.record(a, "cat /etc/hosts")
    repo.record(a, "cd /etc/nginx/conf.d")         # used again -> most recent
    assert repo.suggest(a, "cd") == ["cd /etc/nginx/conf.d", "cd /opt/CodeOn_SMS_Gateway", "cd /opt/other"]
    assert repo.suggest(a, "CD") == []              # case-sensitive like the shell
    assert repo.suggest(a, "cd /opt/CodeOn_") == ["cd /opt/CodeOn_SMS_Gateway"]  # '_' is literal
    assert repo.suggest(a, "cat /etc/hosts") == []  # exact match is not suggested
    assert db.query_one("SELECT use_count FROM command_history WHERE command='cd /etc/nginx/conf.d'")[0] == 2
    db.execute("DELETE FROM servers WHERE id = ?", (b,))   # cascade
    assert repo.count() == 3
    repo.clear(a)
    assert repo.count() == 0


def test_history_is_capped_per_server(repo_db, monkeypatch):
    _db, repo, a, _b = repo_db
    monkeypatch.setattr(CommandHistoryRepository, "MAX_PER_SERVER", 5)
    for i in range(8):
        repo.record(a, f"echo {i}")
    assert repo.count(a) == 5
    assert repo.suggest(a, "echo ", limit=10) == [f"echo {i}" for i in (7, 6, 5, 4, 3)]


# ------------------------------------------------------------------------------------- widget

def test_view_popup_navigation_and_run(qtbot):
    from PySide6.QtCore import Qt

    from app.terminal.terminal_widget import TerminalView

    view = TerminalView()
    qtbot.addWidget(view)
    view.resize(800, 400)
    view.show()
    view.setFocus()
    qtbot.waitUntil(view.hasFocus)
    sent: list[str] = []
    entered: list[str] = []
    history = ["cd /opt/CodeOn_SMS_Gateway", "cd /etc/nginx/conf.d", "cd /etc/ssl/cloudflare"]
    view.suggestion_provider = lambda p: [Suggestion(c) for c in history if c.startswith(p)]
    view.send.connect(lambda d: (sent.append(d), view.feed(d) if not d.startswith("\x1b") and d != "\r" else None))
    view.command_entered.connect(entered.append)
    view.feed(PROMPT)

    qtbot.keyClicks(view, "cd /e")
    qtbot.waitUntil(view.popup.isVisible, timeout=2000)
    assert [i.command for i in view.popup.items] == history[1:]
    assert view.popup.prefix == "cd /e"
    # Popup sits under the typed text, inside the terminal.
    assert view.popup.geometry().top() > 0 and view.rect().contains(view.popup.geometry())

    qtbot.keyClick(view, Qt.Key_Down)
    qtbot.keyClick(view, Qt.Key_Down)
    assert view.popup.selected == 1
    qtbot.keyClick(view, Qt.Key_Return)              # run the selected suggestion
    assert not view.popup.isVisible()
    assert sent[-2:] == ["tc/ssl/cloudflare", "\r"]
    assert entered == ["cd /etc/ssl/cloudflare"]

    view.feed("\r\n" + PROMPT)
    qtbot.keyClicks(view, "cd")
    qtbot.waitUntil(view.popup.isVisible, timeout=2000)
    qtbot.keyClick(view, Qt.Key_Escape)              # Esc closes and is not sent to the shell
    assert not view.popup.isVisible() and "\x1b" not in sent
    qtbot.keyClick(view, Qt.Key_Up)                   # popup closed: Up goes to the shell
    assert sent[-1] in ("\x1b[A", "\x1bOA")

    view.suggestions_enabled = False
    qtbot.keyClicks(view, " /")
    qtbot.wait(100)
    assert not view.popup.isVisible()


# ------------------------------------------------------------------------- L7: secrets never reach history
def test_history_redacts_and_skips_commands_with_secrets(repo_db):
    db, repo, a, _b = repo_db
    for cmd in ("mysql -u root -pS3cret mydb", "sshpass -phunter2 ssh host", "curl -d password=abc https://x",
                "export GITHUB_TOKEN=ghp_abc", "curl -H 'Authorization: Bearer xyz' https://api",
                "app --password hunter2", "API_TOKEN=abc ./deploy.sh"):
        repo.record(a, cmd)
    for ok in ("find . -print", "ssh -p22 host", "mysql -u root -p mydb", "ls -la"):
        repo.record(a, ok)
    stored = [r["command"] for r in db.query("SELECT command FROM command_history")]
    assert sorted(stored) == sorted(["find . -print", "ssh -p22 host", "mysql -u root -p mydb", "ls -la"])
    assert not any(s in " ".join(stored) for s in ("S3cret", "hunter2", "ghp_abc", "xyz", "abc"))


def test_history_keeps_the_redacted_form_of_a_passphrase_flag(repo_db):
    db, repo, a, _b = repo_db
    repo.record(a, "ssh-keygen -t ed25519 -N mypassphrase -f k")
    stored = [r["command"] for r in db.query("SELECT command FROM command_history")]
    assert stored == ["ssh-keygen -t ed25519 -N [REDACTED] -f k"]
