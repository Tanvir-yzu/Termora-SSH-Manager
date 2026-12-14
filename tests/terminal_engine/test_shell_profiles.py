"""Shell profiles added with the hybrid engine: Termora Shell and the optional Bash/Zsh/Fish/Nushell."""
from __future__ import annotations

import sys

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.terminal import profiles
from app.terminal.profiles import (
    LOCAL_KINDS,
    LOCAL_TITLES,
    available_local_profiles,
    local_command,
)


def test_every_kind_has_a_title_and_unavailable_shells_are_hidden(monkeypatch):
    assert set(LOCAL_KINDS) <= set(LOCAL_TITLES)
    monkeypatch.setattr(profiles, "termora_shell_executable", lambda: None)
    monkeypatch.setattr(profiles, "_extra_shell", lambda kind: None)
    kinds = [p.kind for p in available_local_profiles()]
    assert not {"termora", "bash", "zsh", "fish", "nu"} & set(kinds)


def test_termora_shell_override(monkeypatch, tmp_path):
    exe = tmp_path / ("termora-shell.exe" if sys.platform == "win32" else "termora-shell")
    exe.write_bytes(b"")
    monkeypatch.setenv(profiles.TERMORA_SHELL_ENV, str(exe))
    assert local_command("termora") == [str(exe)]
    monkeypatch.setenv(profiles.TERMORA_SHELL_ENV, str(tmp_path / "missing"))
    assert profiles.termora_shell_executable() is None


def test_termora_shell_found_in_pyinstaller_bundle(monkeypatch, tmp_path):
    """Packaged builds: PyInstaller 6 puts termora-shell in _internal (sys._MEIPASS), not next to the exe."""
    monkeypatch.delenv(profiles.TERMORA_SHELL_ENV, raising=False)
    bundle = tmp_path / "_internal"
    bundle.mkdir()
    exe = bundle / ("termora-shell.exe" if sys.platform == "win32" else "termora-shell")
    exe.write_bytes(b"")
    import config
    monkeypatch.setattr(config, "app_base_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    assert profiles.termora_shell_executable() == str(exe)


def test_commands_for_extra_shells(monkeypatch):
    monkeypatch.setattr(profiles, "_extra_shell", lambda kind: f"/x/{kind}")
    assert local_command("bash") == ["/x/bash", "--login", "-i"]
    assert local_command("fish") == ["/x/fish", "-l"]


def test_local_environment_sets_shell_history(monkeypatch):
    monkeypatch.delenv("TERMORA_SHELL_HISTORY", raising=False)
    env = profiles.local_environment({"PATH": "x"})
    assert env["TERMORA_SHELL_HISTORY"].endswith("termora_shell_history")


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring):
    ctx = AppContext(tmp_path / "s.db", credentials=CredentialStore("ShellTest"), openssh=detect(probe_version=False))
    ctx.settings.set("confirm_on_close_sessions", False)
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1200, 800)
    w.show()
    yield w
    w.shutdown()
    ctx.close()


def _text(pane) -> str:
    v = pane.term.view
    return "\n".join(v.screen.line_text(i) for i in range(v.screen.total_lines))


@pytest.mark.skipif(profiles.termora_shell_executable() is None, reason="termora-shell is not built")
def test_termora_shell_pane(qtbot, window):
    page = window.pages["terminal"]
    page._fill_new_menu()                                   # every installed shell has a menu entry
    assert any(a.text() == "Termora Shell" for a in page.new_menu.actions())
    pane = page.open_local("termora")
    qtbot.waitUntil(lambda: pane.running and "Termora Shell" in _text(pane), timeout=20000)
    assert pane.title == "Termora Shell"
    pane.term.view.send_input("mkdir -p tsh_gui && cd tsh_gui && pwd\r")
    qtbot.waitUntil(lambda: "tsh_gui" in _text(pane).split("pwd")[-1], timeout=15000)
    pane.term.view.send_input("echo $TERM_PROGRAM-ok\r")
    qtbot.waitUntil(lambda: "Termora-ok" in _text(pane), timeout=15000)
    pane.term.view.send_input("cd .. && rm -r tsh_gui && exit 5\r")
    qtbot.waitUntil(lambda: pane.state in ("error", "disconnected"), timeout=15000)
    assert "code 5" in _text(pane)


@pytest.mark.skipif(profiles.local_executable("bash") is None, reason="bash not installed")
def test_bash_pane(qtbot, window):
    pane = window.pages["terminal"].open_local("bash")
    qtbot.waitUntil(lambda: pane.running, timeout=20000)
    pane.term.view.send_input("echo BASH_$((40+2))\r")
    qtbot.waitUntil(lambda: "BASH_42" in _text(pane), timeout=30000)
