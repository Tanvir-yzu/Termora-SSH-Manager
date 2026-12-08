"""Start Termora from Explorer / Win+R / a console: launch rules, single instance, Explorer registry."""
from __future__ import annotations

import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from app.core.launch import LaunchRequest, parse_launch

APP = Path(r"C:\Program Files\Termora")
WIN = Path(r"C:\Windows")


def test_started_from_a_folder_opens_a_terminal_there(tmp_path):
    assert parse_launch([], str(tmp_path), APP, WIN) == LaunchRequest(None, str(tmp_path.resolve()))


def test_normal_start_does_not(tmp_path):
    app_dir = tmp_path / "Termora"
    app_dir.mkdir()
    assert parse_launch([], str(app_dir), app_dir, WIN) is None                 # Start-menu shortcut
    assert parse_launch([], r"C:\Windows\System32", APP, WIN) is None         # launched by Windows itself
    assert parse_launch(["--no-terminal"], str(tmp_path), APP, WIN) is None
    assert parse_launch(["--smoke-test"], str(tmp_path), APP, WIN) is None     # internal flags never open one


def test_explicit_options(tmp_path):
    other = tmp_path / "with space"
    other.mkdir()
    assert parse_launch(["--powershell"], str(tmp_path), APP, WIN) == LaunchRequest("powershell", str(tmp_path))
    assert parse_launch(["--cmd", "--dir", str(other)], "C:\\", APP, WIN) == LaunchRequest("cmd", str(other.resolve()))
    assert parse_launch([f"--dir={other}"], "C:\\", APP, WIN).directory == str(other.resolve())
    assert parse_launch([str(other)], "C:\\", APP, WIN).directory == str(other.resolve())       # "Open in Termora"
    assert parse_launch(["with space"], str(tmp_path), APP, WIN).directory == str(other.resolve())  # relative
    missing = parse_launch(["--dir", str(tmp_path / "nope")], str(tmp_path), APP, WIN)
    assert missing.directory == str(tmp_path)                                  # falls back to the current folder


def test_main_window_opens_cmd_in_folder(qtbot, tmp_path, memory_keyring):
    from app.core.context import AppContext
    from app.core.openssh import detect
    from app.security.credentials import CredentialStore
    from app.ui.main_window import MainWindow
    ctx = AppContext(tmp_path / "l.db", credentials=CredentialStore("LaunchTest"), openssh=detect(probe_version=False))
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.show()
    try:
        folder = tmp_path / "project"
        folder.mkdir()
        w.handle_remote_request({"action": "open_terminal", "shell": None, "dir": str(folder)})
        pane = w.pages["terminal"].current_tab()
        assert pane.profile.kind == "cmd" and pane.profile.cwd == str(folder)       # default: CMD
        # long temp paths wrap in the terminal, so compare without line breaks
        def screen() -> str:
            s = pane.term.view.screen
            return "".join(s.line_text(i) for i in range(s.total_lines)).lower()
        if sys.platform == "win32":
            qtbot.waitUntil(lambda: pane.running and (str(folder) + ">").lower() in screen(), timeout=15000)
        else:                               # prompts differ between shells: ask the shell where it is
            qtbot.waitUntil(lambda: pane.running, timeout=15000)
            pane.session.write("echo TERMORA_CWD=$(pwd)\r")
            qtbot.waitUntil(lambda: f"termora_cwd={folder}".lower() in screen(), timeout=15000)
        if sys.platform == "win32":
            ctx.settings.set("launcher_shell", "powershell")
            w.handle_remote_request({"action": "open_terminal", "shell": None, "dir": str(folder)})
            assert w.pages["terminal"].current_tab().profile.kind == "powershell"
        n = w.pages["terminal"].tabs.count()
        for bad in ({"action": "open_terminal", "shell": ["x"], "dir": "C:\\"}, {"action": "open_terminal", "dir": 5},
                    {"action": "rm -rf"}, {}):
            w.handle_remote_request(bad)                 # ignored (just brings the window forward)
        assert w.pages["terminal"].tabs.count() == n
    finally:
        w.shutdown()
        ctx.close()


SECOND = textwrap.dedent(r'''
    import sys
    sys.path.insert(0, sys.argv[1])
    from PySide6.QtCore import QCoreApplication
    app = QCoreApplication([])
    from app.core.single_instance import send_to_running
    ok = send_to_running(sys.argv[2], {"action": "open_terminal", "shell": "cmd", "dir": sys.argv[3]})
    sys.exit(0 if ok else 7)
''')


def test_second_instance_hands_request_to_running_one(qtbot, tmp_path):
    from app.core.single_instance import InstanceServer, send_to_running, server_name
    name = server_name(str(tmp_path)) + uuid.uuid4().hex[:6]
    assert not send_to_running(name, {"action": "activate"}, timeout_ms=300), "nothing running yet"
    server = InstanceServer()
    assert server.listen(name)
    got = []
    server.received.connect(got.append)
    script = tmp_path / "second.py"
    script.write_text(SECOND, encoding="utf-8")
    root = str(Path(__file__).resolve().parents[1])
    proc = subprocess.Popen([sys.executable, str(script), root, name, str(tmp_path)],
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    qtbot.waitUntil(lambda: bool(got) and proc.poll() is not None, timeout=15000)
    assert proc.returncode == 0
    assert got == [{"action": "open_terminal", "shell": "cmd", "dir": str(tmp_path)}]
    server.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_explorer_registry_entries():
    import winreg

    from app.core import shell_integration as si
    base = rf"Software\TermoraTest-{uuid.uuid4().hex[:8]}"
    app_key = base + r"\App Paths\termora.exe"
    menu = (base + r"\Directory\Background\shell\Termora", base + r"\Directory\shell\Termora")
    exe = r"C:\Program Files\Termora\Termora.exe"
    try:
        assert si.app_path_target(app_key) is None and si.context_menu_target(menu) is None
        si.register_app_path(exe, app_key)
        assert si.app_path_target(app_key) == exe
        si.register_context_menu(exe, menu)
        assert si.context_menu_target(menu) == exe
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, menu[0] + r"\command") as k:
            assert winreg.QueryValueEx(k, "")[0] == f'"{exe}" --dir "%V"'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, menu[1] + r"\command") as k:
            assert winreg.QueryValueEx(k, "")[0] == f'"{exe}" --dir "%1"'
        si.unregister_app_path(app_key)
        si.unregister_context_menu(menu)
        assert si.app_path_target(app_key) is None and si.context_menu_target(menu) is None
    finally:
        si._delete_tree(base)


def test_active_explorer_tab_is_picked_from_window_title():
    from app.core.explorer_folder import pick_active_tab
    tabs = [(100, "dist_release", r"D:\Programming\OpenSSH Manager\dist_release"),
            (100, "DBMS_2025", r"D:\Programming\DBMS_2025"),
            (200, "Downloads", r"C:\Users\me\Downloads")]
    assert pick_active_tab(100, "DBMS_2025 - File Explorer", tabs) == r"D:\Programming\DBMS_2025"
    assert pick_active_tab(100, "dist_release - File Explorer", tabs) == r"D:\Programming\OpenSSH Manager\dist_release"
    assert pick_active_tab(100, "DBMS_2025 and 1 more tab - File Explorer", tabs) == r"D:\Programming\DBMS_2025"
    assert pick_active_tab(200, "Downloads - File Explorer", tabs) == r"C:\Users\me\Downloads"   # single tab
    assert pick_active_tab(100, "Something else - File Explorer", tabs) is None                 # never guess
    assert pick_active_tab(300, "x", tabs) is None
