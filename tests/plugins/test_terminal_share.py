"""terminal.* plugin API: watch a terminal's output and type into it after the user allows it.

Real plugin processes; the terminal pane is a stand-in registered in ``ctx.terminals``."""
from __future__ import annotations

import pyte
import pytest

from app.terminal.screen import TerminalScreen
from app.terminal.share_registry import screen_to_ansi
from tests.plugins.test_api import log_lines, start, wait_log


class FakePane:
    def __init__(self, title="Local: bash"):
        self.title = title
        self.written: list[str] = []
        self.marker = ""
        self.running = True

    def share_info(self) -> dict:
        return {"title": self.title, "kind": "bash", "server": None, "cols": 100, "rows": 30,
                "running": self.running}

    def share_snapshot(self) -> str:
        return "\x1b[0muser@box:~$ "

    def share_write(self, text: str) -> bool:
        self.written.append(text)
        return True

    def share_marker(self, text: str) -> None:
        self.marker = text


@pytest.fixture
def pane(ctx):
    p = FakePane()
    p.id = ctx.terminals.register(p)
    return p


WATCHER = """
import json
import termora_plugin as tp
def activate(ctx):
    terms = ctx.terminals.list()
    ctx.log.info("LIST " + json.dumps(terms))
    tid = terms[0]["id"]
    info = ctx.terminals.watch(tid, lambda data, size: ctx.log.info("OUT " + json.dumps([data, size])),
                               lambda: ctx.log.info("CLOSED " + tid))
    ctx.log.info("SNAP " + json.dumps(info))
    MODE
"""


def test_terminal_calls_need_their_permissions(qtbot, manager, tmp_path, pane):
    code = """
import termora_plugin as tp
def activate(ctx):
    for name, call in (("list", lambda: ctx.terminals.list()),
                       ("watch", lambda: ctx.terminals.watch("t1", lambda d, s: None))):
        try:
            call()
            ctx.log.info("ALLOWED " + name)
        except tp.PermissionDenied as e:
            ctx.log.info("DENIED " + name)
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["read_terminal_screen"], grant=[])
    wait_log(qtbot, manager, p.id, "DENIED", n=2)
    assert not log_lines(manager, p.id, "ALLOWED")
    assert pane.marker == ""


def test_watch_streams_output_and_marks_the_pane(qtbot, manager, ctx, tmp_path, pane):
    import json
    p = start(qtbot, manager, tmp_path, WATCHER.replace("MODE", "pass"),
              permissions=["read_terminal_screen"], grant=["read_terminal_screen"])
    terms = json.loads(wait_log(qtbot, manager, p.id, "LIST ")[0][5:])
    assert terms == [{"id": pane.id, "title": "Local: bash", "kind": "bash", "server": None, "cols": 100,
                      "rows": 30, "running": True, "watching": False}]
    snap = json.loads(wait_log(qtbot, manager, p.id, "SNAP ")[0][5:])
    assert snap["snapshot"].endswith("user@box:~$ ") and snap["watching"] is True
    assert "watch only" in pane.marker
    ctx.terminals.output.emit(pane.id, "ls\r\n")
    ctx.terminals.output.emit(pane.id, "a.txt  b.txt\r\n")      # batched with the line above
    line = wait_log(qtbot, manager, p.id, "OUT ")[0]
    data, size = json.loads(line[4:])
    assert data == "ls\r\na.txt  b.txt\r\n" and size == {"cols": 100, "rows": 30, "seq": 1}
    assert snap["seq"] == 0
    ctx.terminals.output.emit("t999", "not watched")                # other terminals are not sent
    ctx.terminals.unregister(pane.id)
    wait_log(qtbot, manager, p.id, "CLOSED ")
    assert all("not watched" not in x for x in log_lines(manager, p.id, "OUT "))
    assert p.id not in manager.api.watch                              # the closed pane is forgotten


def test_typing_needs_the_users_ok_for_that_terminal(qtbot, manager, ctx, tmp_path, pane):
    answers = []
    manager.api.input_approver = lambda name, title, reason: (answers.append((name, title, reason)) or
                                                              len(answers) > 1)
    mode = """
    ctx.terminals.write(tid, "rm -rf /tmp/x\\r")                    # not allowed yet: dropped
    for attempt in (1, 2):
        try:
            ctx.terminals.request_input(tid, "Rahim wants to type")
            ctx.log.info("INPUT ok")
            break
        except tp.UserDenied:
            ctx.log.info("INPUT denied")
    ctx.terminals.write(tid, "echo hi\\r")
    ctx.log.info("WROTE")
"""
    p = start(qtbot, manager, tmp_path, WATCHER.replace("MODE", mode.strip()),
              permissions=["read_terminal_screen", "send_terminal_input"],
              grant=["read_terminal_screen", "send_terminal_input"])
    wait_log(qtbot, manager, p.id, "WROTE")
    qtbot.waitUntil(lambda: pane.written == ["echo hi\r"], timeout=10000)
    assert [x for x in log_lines(manager, p.id, "INPUT")] == ["INPUT denied", "INPUT ok"]
    assert answers[0] == ("Sample", "Local: bash", "Rahim wants to type")
    assert "can type" in pane.marker
    assert any("not allowed by the user" in e["message"] for e in manager.logger.entries(p.id))


def test_typing_is_denied_without_the_input_permission(qtbot, manager, tmp_path, pane):
    manager.api.input_approver = lambda *a: True
    mode = """
    try:
        ctx.terminals.request_input(tid)
    except tp.PermissionDenied:
        ctx.log.info("NOINPUT")
    ctx.terminals.write(tid, "id\\r")
"""
    p = start(qtbot, manager, tmp_path, WATCHER.replace("MODE", mode.strip()),
              permissions=["read_terminal_screen", "send_terminal_input"], grant=["read_terminal_screen"])
    wait_log(qtbot, manager, p.id, "NOINPUT")
    qtbot.wait(300)
    assert pane.written == []


def test_stopping_the_plugin_ends_the_share(qtbot, manager, tmp_path, pane):
    p = start(qtbot, manager, tmp_path, WATCHER.replace("MODE", "pass"),
              permissions=["read_terminal_screen"], grant=["read_terminal_screen"])
    wait_log(qtbot, manager, p.id, "SNAP ")
    assert pane.marker
    manager.stop_sync(p.id)
    qtbot.waitUntil(lambda: pane.marker == "", timeout=10000)
    assert p.id not in manager.api.watch


def test_snapshot_replays_to_the_same_screen():
    src = TerminalScreen(40, 6)
    stream = pyte.Stream(src)
    stream.feed("one\r\n\x1b[1;31mred\x1b[0m two\r\n\x1b[38;5;123mx\x1b[38;2;1;2;3my\x1b[0m\r\n$ ab")
    stream.feed("\x1b[2D")                                           # cursor back inside the line
    dst = pyte.Screen(40, 6)
    pyte.Stream(dst).feed(screen_to_ansi(src))
    assert dst.display == src.display
    assert (dst.cursor.x, dst.cursor.y) == (src.cursor.x, src.cursor.y)
    assert dst.buffer[1][0].fg == "red" and dst.buffer[1][0].bold
    assert dst.buffer[2][0].fg == src.buffer[2][0].fg and dst.buffer[2][1].fg == "010203"


# ------------------------------------------------------------------------------ real terminal pane
def test_real_pane_is_watched_and_typed_into(qtbot, tmp_path, memory_keyring):
    """End to end: a real local shell pane in the main window, a real plugin process watching it and typing."""
    import json
    import sys

    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    from app.ui.main_window import MainWindow
    from tests.plugins.conftest import make_plugin

    ctx = AppContext(tmp_path / "w.db", credentials=CredentialStore("ShareTest"), openssh=detect(probe_version=False))
    ctx.settings.set("confirm_on_close_sessions", False)
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1200, 800)
    w.show()
    try:
        page = w.pages["terminal"]
        w.navigate("terminal")
        if sys.platform == "win32":
            shell_kind = "powershell"
            type_command = 'Write-Output ("SHARE_OK_" + (40+2))'
        else:
            shell_kind = "cmd"
            type_command = 'echo SHARE_$((40+2)) | sed s/_/_OK_/'
        pane = page.open_local(shell_kind)
        assert pane is not None
        qtbot.waitUntil(lambda: pane.running and pane.term.view.screen.display != [""] * pane.term.view.screen.lines,
                        timeout=15000)
        pm = w.plugins
        pm.api.input_approver = lambda *a: True
        code = f"""
import json
import termora_plugin as tp
def activate(ctx):
    tid = ctx.terminals.list()[0]["id"]
    seen = []
    def out(data, size):
        seen.append(data)
        if "SHARE_" + "OK_42" in "".join(seen):
            ctx.log.info("GOT " + json.dumps(size))
    info = ctx.terminals.watch(tid, out)
    ctx.log.info("SNAP " + str(len(info["snapshot"])))
    ctx.terminals.request_input(tid, "test")
    ctx.terminals.write(tid, {type_command!r} + "\\r")
"""
        folder = make_plugin(tmp_path / "src" / "share", plugin_id="com.test.share", code=code,
                             permissions=["read_terminal_screen", "send_terminal_input"])
        p = pm.install_bundled(folder)
        pm.set_permissions(p.id, {"read_terminal_screen": True, "send_terminal_input": True})
        pm.set_enabled(p.id, True)
        qtbot.waitUntil(lambda: pm.state(p.id)[0] == "running", timeout=30000)
        size = json.loads(wait_log(qtbot, pm, p.id, "GOT ", timeout=20000)[0][4:])
        assert {k: size[k] for k in ("cols", "rows")} == {"cols": pane.term.view.screen.columns,
                                                          "rows": pane.term.view.screen.lines}
        assert pane.share_label.isVisible() and "can type" in pane.share_label.text()
        assert any("SHARE_OK_42" in pane.term.view.screen.line_text(i)
                   for i in range(pane.term.view.screen.total_lines))
        pm.stop_sync(p.id)
        qtbot.waitUntil(lambda: not pane.share_label.isVisible(), timeout=10000)
    finally:
        w.shutdown()
        ctx.close()


def test_watching_again_gives_a_fresh_snapshot_and_sequence(qtbot, manager, ctx, tmp_path, pane):
    mode = """
    def again(data, size):
        info2 = ctx.terminals.watch(tid, again)
        ctx.log.info("AGAIN " + json.dumps([size["seq"], info2["seq"]]))
    ctx.terminals.watch(tid, again)
"""
    p = start(qtbot, manager, tmp_path, WATCHER.replace("MODE", mode.strip()),
              permissions=["read_terminal_screen"], grant=["read_terminal_screen"])
    wait_log(qtbot, manager, p.id, "SNAP ")
    qtbot.wait(200)
    ctx.terminals.output.emit(pane.id, "first")
    import json
    seq_out, seq_snap = json.loads(wait_log(qtbot, manager, p.id, "AGAIN ")[0][6:])
    assert seq_out == 1 and seq_snap == 1                     # the snapshot already covers chunk 1
    assert len(manager.api.watch[p.id]) == 1                  # still one watch, not two
