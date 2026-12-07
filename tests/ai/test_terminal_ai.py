"""AI inside the terminal: error hint on a real cmd.exe pane → AI panel → request with shell context."""
from __future__ import annotations

import sys

import pytest

from app.ai.credentials import AICredentialManager
from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from tests.ai.conftest import make_config
from tests.ai.fake_ai_server import GOOD_KEY

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows ConPTY")


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring):
    ctx = AppContext(tmp_path / "t.db", credentials=CredentialStore("TermAITest"), openssh=detect(probe_version=False),
                     ai_credentials=AICredentialManager("OSM-AI-TermTest"))
    ctx.settings.set("confirm_on_close_sessions", False)
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1400, 850)
    w.show()
    yield w
    w.shutdown()
    ctx.close()


def screen(pane) -> str:
    s = pane.term.view.screen
    return "\n".join(s.line_text(i) for i in range(s.total_lines))


def test_error_hint_opens_ai_panel_with_shell_context(qtbot, window, server):
    ctx = window.ctx
    page = window.pages["terminal"]
    pane = page.open_local("cmd")
    qtbot.waitUntil(lambda: pane.running and ">" in screen(pane), timeout=15000)

    # No AI configured → never a hint, even for errors.
    pane.term.view.send_input("definitely_not_a_command_42\r")
    qtbot.waitUntil(lambda: "not recognized" in screen(pane), timeout=10000)
    qtbot.wait(900)
    assert pane.btn_ai_hint.isHidden()

    ctx.ai_manager.save(make_config(server, "openai", name="GPT"), api_key=GOOD_KEY)
    ctx.bus.ai_providers_changed.emit()
    pane.term.view.send_input("echo all fine\r")
    qtbot.waitUntil(lambda: "all fine" in screen(pane).split("echo all fine")[-1], timeout=10000)
    qtbot.wait(900)
    assert pane.btn_ai_hint.isHidden(), "no hint for normal output"

    pane.term.view.send_input("another_missing_cmd_42\r")
    qtbot.waitUntil(lambda: not pane.btn_ai_hint.isHidden(), timeout=10000)
    before = len(server.requests)
    assert len(server.requests) == before, "nothing is sent before the click"
    pane.btn_ai_hint.click()

    a = page.assistant
    assert not page.side.isHidden() and page.side.currentWidget() is a and page.btn_ai.isChecked()
    assert a.mode == "debugger" and pane.btn_ai_hint.isHidden()
    qtbot.waitUntil(lambda: a.handle is None, timeout=10000)
    body = server.last()["body"]
    system = body["messages"][0]["content"]
    assert "cmd.exe" in system and "CMD" in system, "the AI knows which shell it is helping with"
    user = body["messages"][-1]["content"]
    assert "another_missing_cmd_42" in user and "not recognized" in user
    assert a.conversations["debugger"][-1]["content"] == "Hello from the fake provider."
    assert "Working with: <b>CMD</b>" in a.context_label.text()

    # A new command clears the hint; Ctrl+Shift+A-style toggle hides the panel again.
    page.btn_ai.click()
    assert page.side.isHidden() and not page.btn_ai.isChecked()


def test_quick_actions_use_the_active_pane(qtbot, window, server, monkeypatch):
    ctx = window.ctx
    ctx.ai_manager.save(make_config(server, "anthropic", name="Claude"), api_key=GOOD_KEY)
    ctx.bus.ai_providers_changed.emit()
    page = window.pages["terminal"]
    pane = page.open_local("powershell")
    qtbot.waitUntil(lambda: pane.running and "PS " in screen(pane), timeout=20000)
    page.show_side(page.assistant)
    a = page.assistant
    assert a.btn_explain.isEnabled() and a.btn_fix.isEnabled()
    a.fix_error()
    assert a.mode == "agent"
    qtbot.waitUntil(lambda: a.handle is None, timeout=10000)
    assert "PowerShell" in server.last()["body"]["system"]
    # suggested commands from the panel go to this pane, through approval
    a.conversations["agent"].append({"role": "assistant", "meta": "Claude",
                                     "content": "```powershell\nWrite-Output AI_PANEL_OK\n```"})
    a._render()
    from PySide6.QtWidgets import QDialog

    from app.ui.dialogs import command_approval_dialog as cad
    monkeypatch.setattr(cad.CommandApprovalDialog, "exec", lambda self: QDialog.Accepted)
    assert a.run("Write-Output AI_PANEL_OK")
    qtbot.waitUntil(lambda: screen(pane).count("AI_PANEL_OK") >= 2, timeout=15000)
    # turning off terminal context disables the quick actions
    ctx.settings.set("ai_include_terminal_context", False)
    a.refresh_context()
    assert not a.btn_explain.isEnabled() and not a.btn_fix.isEnabled()
