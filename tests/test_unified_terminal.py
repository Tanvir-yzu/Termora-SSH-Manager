"""Unified terminal: local CMD/PowerShell sessions, split panes, isolation and process cleanup.

These tests start real cmd.exe / powershell.exe processes through ConPTY.
"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import textwrap
import time

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.terminal.profiles import (
    TerminalProfile,
    available_local_profiles,
    format_exit_code,
    local_command,
    local_environment,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows ConPTY")

SYNCHRONIZE = 0x00100000


def process_alive(pid: int) -> bool:
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(SYNCHRONIZE, False, pid)
    if not h:
        return False
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102   # WAIT_TIMEOUT -> still running
    finally:
        k.CloseHandle(ctypes.c_void_p(h))


def wait_dead(pid: int, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not process_alive(pid):
            return True
        time.sleep(0.1)
    return False


# ----------------------------------------------------------------------------------------- profiles

def test_profiles_and_clean_environment():
    kinds = [p.kind for p in available_local_profiles()]
    assert "cmd" in kinds and "powershell" in kinds
    assert local_command("cmd")[0].lower().endswith("cmd.exe")
    assert local_command("powershell")[-1] == "-NoLogo"
    env = local_environment({"PATH": "C:\\x", "OSM_ASKPASS_KEY": "server:1", "OSM_ASKPASS_SERVICE": "s",
                             "SSH_ASKPASS": "helper", "SSH_ASKPASS_REQUIRE": "force", "_MEIPASS2": "x",
                             "USERPROFILE": "C:\\Users\\me"})
    assert env["PATH"] == "C:\\x" and env["USERPROFILE"] == "C:\\Users\\me"
    assert not {k for k in env if k.startswith(("OSM_", "SSH_ASKPASS", "_MEI"))}
    assert TerminalProfile("cmd").history_scope == "local:cmd"
    assert TerminalProfile("ssh", 7).history_scope == 7
    assert format_exit_code(3221225786) == "0xC000013A" and format_exit_code(1) == "1"
    assert format_exit_code(-1073741510) == "0xC000013A"


def test_local_and_server_history_are_separate(tmp_path):
    from app.database.db import Database
    from app.models.models import AuthMethod, Server
    from app.repositories.repositories import CommandHistoryRepository, ServerRepository

    db = Database(tmp_path / "h.db")
    try:
        sid = ServerRepository(db).create(Server(name="a", host="h", username="u", auth_method=AuthMethod.AGENT)).id
        repo = CommandHistoryRepository(db)
        repo.record("local:powershell", "Get-ChildItem -Force")
        repo.record("local:cmd", "dir /a")
        repo.record(sid, "df -h")
        assert repo.suggest("local:powershell", "Get") == ["Get-ChildItem -Force"]
        assert repo.suggest("local:cmd", "d") == ["dir /a"]
        assert repo.suggest(sid, "d") == ["df -h"]
        assert repo.count() == 3 and repo.count("local:cmd") == 1
        repo.clear("local:cmd")
        assert repo.count() == 2
        with pytest.raises(ValueError):
            repo.record("bogus", "x")
    finally:
        db.close()


# ----------------------------------------------------------------------------------------- GUI

@pytest.fixture
def window(qtbot, tmp_path, memory_keyring, monkeypatch):
    monkeypatch.setenv("OSM_ASKPASS_KEY", "server:42")    # must never reach a local shell
    ctx = AppContext(tmp_path / "t.db", credentials=CredentialStore("UnifiedTest"), openssh=detect(probe_version=False))
    ctx.settings.set("confirm_on_close_sessions", False)
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1300, 800)
    w.show()
    yield w
    w.shutdown()
    ctx.close()


def screen_text(pane) -> str:
    v = pane.term.view
    return "\n".join(v.screen.line_text(i) for i in range(v.screen.total_lines))


def run(qtbot, pane, command: str, expect: str, timeout: int = 15000) -> None:
    pane.term.view.send_input(command + "\r")
    qtbot.waitUntil(lambda: expect in screen_text(pane), timeout=timeout)


def test_local_cmd_session_io_resize_and_isolation(qtbot, window):
    page = window.pages["terminal"]
    pane = page.open_local("cmd")
    qtbot.waitUntil(lambda: pane.running and ">" in screen_text(pane), timeout=15000)
    assert pane.state == "connected" and pane.title == "CMD" and pane.session.in_job
    run(qtbot, pane, "echo UNIFIED_%USERNAME:~0,0%OK", "UNIFIED_OK")
    # Local shells never see the app's private askpass variables.
    run(qtbot, pane, "echo KEY=[%OSM_ASKPASS_KEY%]", "KEY=[%OSM_ASKPASS_KEY%]")
    # UTF-8 / Unicode output survives the pseudo console.
    run(qtbot, pane, "echo grüße ✓ 日本", "grüße ✓ 日本")
    # The PTY follows the widget size.
    view = pane.term.view
    view._apply_resize()
    run(qtbot, pane, "mode con", "Columns:")
    cols_line = next(line for line in screen_text(pane).splitlines() if "Columns:" in line)
    assert int(cols_line.split(":")[1]) == view.screen.columns
    assert page.active_count() == 1 and window.nav_buttons["terminal"].text().startswith("Terminal")


def test_split_panes_are_independent_and_cleaned_up(qtbot, window):
    from PySide6.QtCore import Qt

    page = window.pages["terminal"]
    first = page.open_local("powershell")
    qtbot.waitUntil(lambda: first.running and "PS " in screen_text(first), timeout=20000)
    second = page.split_pane(first, Qt.Horizontal)
    third = page.split_pane(second, Qt.Vertical)
    qtbot.waitUntil(lambda: second.running and third.running, timeout=20000)
    area = page.current_area()
    assert area.sessions() == [first, second, third]
    assert len({first.session.pid, second.session.pid, third.session.pid}) == 3
    assert area.active is third and page.tabs.tabText(0).endswith("⧉3")
    # Input goes only to the pane it was typed in.
    qtbot.waitUntil(lambda: "PS " in screen_text(third), timeout=20000)
    run(qtbot, third, "Write-Output ONLY_IN_THIRD", "ONLY_IN_THIRD", timeout=20000)
    assert "ONLY_IN_THIRD" not in screen_text(first)
    # Keyboard focus navigation between panes.
    area._on_focus(third)       # same as clicking the pane; independent of OS window focus
    assert area.focus_neighbour("left") and area.active is first
    # Closing a pane kills exactly its process.
    pid2 = second.session.pid
    page.close_pane(second, ask=False)
    assert wait_dead(pid2)
    assert area.sessions() == [first, third] and process_alive(first.session.pid)
    # Closing the tab kills the rest.
    pids = [first.session.pid, third.session.pid]
    page.close_tab(page.tabs.indexOf(area))
    assert all(wait_dead(p) for p in pids)
    assert page.tabs.count() == 0 and page.active_count() == 0


def test_exit_and_restart_local_session(qtbot, window):
    page = window.pages["terminal"]
    pane = page.open_local("cmd")
    qtbot.waitUntil(lambda: pane.running and ">" in screen_text(pane), timeout=15000)
    old_pid = pane.session.pid
    pane.term.view.send_input("exit 3\r")
    qtbot.waitUntil(lambda: not pane.running and pane.state == "error", timeout=10000)
    assert "exited (code 3)" in screen_text(pane)
    pane.term.view.send_input("\r")                       # Enter restarts the shell
    qtbot.waitUntil(lambda: pane.running, timeout=15000)
    assert pane.session.pid != old_pid and not process_alive(old_pid)


ORPHAN_CHILD = textwrap.dedent(r'''
    import sys, time
    sys.path.insert(0, sys.argv[1])
    from winpty import PtyProcess
    from app.terminal.jobs import session_job
    proc = PtyProcess.spawn(["cmd.exe", "/c", "ping -n 120 127.0.0.1"])
    assert session_job().assign(proc.pid)
    print(proc.pid, flush=True)
    time.sleep(120)
''')


def test_terminal_processes_die_when_the_app_crashes(tmp_path):
    """Hard-kill the 'application' (no cleanup code runs): the job must take its shells with it."""
    import pathlib
    script = tmp_path / "child.py"
    script.write_text(ORPHAN_CHILD, encoding="utf-8")
    root = str(pathlib.Path(__file__).resolve().parents[1])
    app = subprocess.Popen([sys.executable, str(script), root], stdout=subprocess.PIPE, text=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        pid = int(app.stdout.readline().strip())
        assert process_alive(pid)
        app.kill()                                       # TerminateProcess: simulates a crash
        app.wait(10)
        assert wait_dead(pid), "terminal child survived the application"
    finally:
        if app.poll() is None:
            app.kill()
