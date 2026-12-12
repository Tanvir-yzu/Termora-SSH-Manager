"""GUI integration: settings panel, provider dialog, responsiveness, AI page and the approval gate."""
from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QLineEdit

from app.ai.credentials import AICredentialManager
from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from tests.ai.conftest import make_config
from tests.ai.fake_ai_server import GOOD_KEY


class _FakeSession:
    def __init__(self):
        self.running = True
        self.sent: list[str] = []

    def write(self, text):
        self.sent.append(text)

    def close(self, wait=0):
        self.running = False


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring):
    ctx = AppContext(tmp_path / "gui.db", credentials=CredentialStore("AIGuiTest"),
                     openssh=detect(probe_version=False), ai_credentials=AICredentialManager("OSM-AI-GuiTest"))
    ctx.settings.set("confirm_on_close_sessions", False)
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1300, 850)
    w.show()
    yield w
    w.shutdown()
    ctx.close()


def test_app_starts_and_works_without_any_ai_provider(window):
    ctx = window.ctx
    assert not ctx.ai.is_configured()
    ai = window.pages["ai"]
    assert ai.assistant.stack.currentIndex() == 0, "empty state with setup help"
    panel = window.pages["settings"].ai_panel
    assert panel.providers.stack.currentWidget() is panel.providers.empty
    for key in window.pages:
        window.navigate(key)


def test_provider_dialog_saves_key_securely_and_masks_it(qtbot, window, server):
    from app.ui.dialogs.ai_provider_dialog import AIProviderDialog
    ctx = window.ctx
    d = AIProviderDialog(ctx, parent=window)
    qtbot.addWidget(d)
    d.name.setText("Claude work")
    d.ptype.setCurrentIndex(d.ptype.findData("anthropic"))
    assert d.key.echoMode() == QLineEdit.Password
    d._toggle_key()
    assert d.key.echoMode() == QLineEdit.Normal
    d._toggle_key()
    d.key.setText(GOOD_KEY)
    d.base_url.setText(server.base)
    d.model.lineEdit().setText("good-model")
    d._test()
    qtbot.waitUntil(lambda: "Connected" in d.result_title.text(), timeout=10000)
    d._save()
    assert d.result() == QDialog.Accepted and d.saved.is_default
    cfg = ctx.ai_repo.get_by_name("Claude work")
    assert ctx.ai_credentials.get(cfg.credential_ref) == GOOD_KEY
    # editing never shows the saved key
    e = AIProviderDialog(ctx, cfg, parent=window)
    qtbot.addWidget(e)
    assert e.key.text() == "" and GOOD_KEY not in e.key_hint.text() and "••••" in e.key_hint.text()
    e.model.lineEdit().setText("flaky")
    e._save()
    assert ctx.ai_credentials.get(cfg.credential_ref) == GOOD_KEY, "empty field keeps the saved key"
    assert ctx.ai_repo.get(cfg.id).model_id == "flaky"
    # Ollama: key optional, base URL label adapts
    o = AIProviderDialog(ctx, parent=window)
    qtbot.addWidget(o)
    o.ptype.setCurrentIndex(o.ptype.findData("ollama"))
    assert "optional" in o.key_label.text() and o.base_label.text() == "Server URL"
    assert not o.headers.isVisibleTo(o)


def test_connection_test_does_not_freeze_the_gui(qtbot, window, server):
    ctx = window.ctx
    cfg = ctx.ai_manager.save(make_config(server, "openai", name="Slow", model="slow"), api_key=GOOD_KEY)
    tab = window.pages["settings"].ai_panel.providers
    ctx.bus.ai_providers_changed.emit()
    ticks: list[float] = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
    timer.start(20)
    started = time.perf_counter()
    tab.test()
    assert time.perf_counter() - started < 0.5, "test() returned immediately"
    qtbot.waitUntil(lambda: ctx.ai_repo.get(cfg.id).last_connection_status == "connected", timeout=15000)
    timer.stop()
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert len(ticks) > 50 and max(gaps) < 0.5, f"event loop stalled (max gap {max(gaps):.2f}s)"
    assert "Connected" in tab.card_title.text()


def _open_fake_terminal(window):
    from app.models.models import AuthMethod, Server
    from app.ui.pages.terminal_page import TerminalTab
    page = window.pages["terminal"]
    s = window.ctx.servers.create(Server(name="vps", host="example.com", username="root", auth_method=AuthMethod.AGENT))
    tab = TerminalTab(page, s)
    fake = _FakeSession()
    tab.session = fake
    page.add_session_tab(tab)
    return tab, fake


def test_ai_chat_streams_and_commands_need_approval(qtbot, window, server, monkeypatch):
    ctx = window.ctx
    ctx.ai_manager.save(make_config(server, "openai", name="GPT"), api_key=GOOD_KEY)
    ctx.bus.ai_providers_changed.emit()
    page = window.pages["ai"].assistant
    window.navigate("ai")
    assert page.stack.currentIndex() == 1
    page.input.setPlainText("hello")
    page.send()
    assert not page.btn_send.isEnabled() and page.btn_stop.isEnabled()
    qtbot.waitUntil(lambda: page.handle is None, timeout=10000)
    conv = page.conversations["chat"]
    assert conv[-1]["content"] == "Hello from the fake provider." and "GPT" in conv[-1]["meta"]
    assert "12 in / 7 out" in page.status.text()

    # an assistant answer with commands → suggested command rows
    conv.append({"role": "assistant", "content": "Try:\n```bash\n$ sudo systemctl restart nginx\n```\n"
                                                  "```bash\nrm -rf /\n```", "meta": "GPT"})
    page._render()
    assert page.cmd_box.isVisibleTo(page) and page.cmd_area.count() == 2
    tab, fake = _open_fake_terminal(window)
    from app.ui.dialogs import command_approval_dialog as cad

    seen = []

    def reject(self):
        seen.append(self.run_btn.isEnabled())
        return QDialog.Rejected
    monkeypatch.setattr(cad.CommandApprovalDialog, "exec", reject)
    assert page.run("rm -rf /") is False and fake.sent == []
    assert seen == [False], "dangerous command needs the extra acknowledgement"
    monkeypatch.setattr(cad.CommandApprovalDialog, "exec", lambda self: QDialog.Accepted)
    assert page.run("sudo systemctl restart nginx") is True
    assert fake.sent == ["sudo systemctl restart nginx", "\r"]
    ctx.settings.set("ai_command_execution", "disabled")
    fake.sent.clear()
    assert page.run("ls") is False and fake.sent == []
    # multi-line "insert" goes through the approval path, single-line insert does not execute
    ctx.settings.set("ai_command_execution", "ask")
    page.insert("uptime")
    assert fake.sent == ["uptime"]


def test_terminal_ask_ai_uses_debugger_and_stop_cancels(qtbot, window, server):
    ctx = window.ctx
    ctx.ai_manager.save(make_config(server, "anthropic", name="Claude", model="drip"), api_key=GOOD_KEY)
    ctx.bus.ai_providers_changed.emit()
    page = window.pages["ai"].assistant
    ctx.bus.ask_ai.emit("debugger", "Traceback (most recent call last):\n  File \"app.py\", line 3\nKeyError: 'x'")
    assert page.mode == "debugger" and "Python traceback" in page.status.text()
    qtbot.waitUntil(lambda: len(page.conversations["debugger"][-1]["content"]) > 3, timeout=10000)
    page.stop()
    content = page.conversations["debugger"][-1]["content"]
    qtbot.wait(600)
    assert page.conversations["debugger"][-1]["content"] == content, "no output after Stop"
    assert "(stopped)" in content and page.btn_send.isEnabled()


def test_empty_model_is_highlighted_and_models_are_offered(qtbot, window, server):
    """Reported case: the grey example text was mistaken for a value → 'Enter a model ID.'"""
    from app.ui.dialogs.ai_provider_dialog import AIProviderDialog
    d = AIProviderDialog(window.ctx, parent=window)
    qtbot.addWidget(d)
    d.name.setText("deep")
    d.ptype.setCurrentIndex(d.ptype.findData("deepseek"))
    assert d.model.lineEdit().placeholderText().startswith("Required")
    d.key.setText(GOOD_KEY)
    d.base_url.setText(server.base + "/deepseek")
    d._save()                                         # model empty
    assert d.result() != QDialog.Accepted and d.saved is None
    assert d.model.property("invalid") == "true"
    qtbot.waitUntil(lambda: d.model.count() > 0, timeout=10000)   # list fetched automatically
    d.model.hidePopup()
    assert d.model.currentText() == "", "nothing is picked silently"
    assert "Choose a model" in d.error.text()
    d.model.setCurrentIndex(d.model.findData("good-model"))
    d.model.lineEdit().setText("good-model")
    assert d.model.property("invalid") == "false" and not d.error.isVisibleTo(d)
    d._save()
    assert d.saved is not None and d.saved.model_id == "good-model"


def test_ai_insert_with_control_characters_needs_approval(qtbot, window, monkeypatch):
    """Ctrl-O (0x0f) runs the line in readline, so 'insert' must not type it (M1)."""
    from app.ui.dialogs import command_approval_dialog as cad
    page = window.pages["ai"].assistant
    tab, fake = _open_fake_terminal(window)
    window.ctx.settings.set("ai_command_execution", "ask")
    approved = []

    def reject(self):
        approved.append(False)
        return QDialog.Rejected
    monkeypatch.setattr(cad.CommandApprovalDialog, "exec", reject)
    for cmd in ("touch X" + chr(0x0f), "ls" + chr(0x1b) + "[201~", "ls" + chr(13) + "id"):
        page.insert(cmd)
    assert fake.sent == [] and len(approved) == 3, "every risky insert went to the approval dialog"
    monkeypatch.setattr(cad.CommandApprovalDialog, "exec", lambda self: QDialog.Accepted)
    page.insert("touch X" + chr(0x0f))
    assert fake.sent == ["touch X", chr(13)], "approved text is sent without the control character"


def test_terminal_output_is_not_sent_when_terminal_context_is_off(qtbot, window):
    """L6: 'Ask AI' and the error hint never pass terminal output on when the setting is off."""
    ctx = window.ctx
    page = window.pages["terminal"]
    tab, _fake = _open_fake_terminal(window)
    tab.term.view.feed("secret-output-42\r\n")
    toasts = []
    ctx.bus.toast.connect(lambda m, lvl: toasts.append((m, lvl)))
    ctx.settings.set("ai_include_terminal_context", False)
    tab._ask_ai()
    tab._output_since_enter = "Traceback: secret-output-42"
    tab._explain_last_error()
    assert page.assistant.input.toPlainText() == ""
    assert all(not c for c in page.assistant.conversations.values())
    assert toasts and all("turned off" in m for m, _lvl in toasts)
    ctx.settings.set("ai_include_terminal_context", True)
    tab._ask_ai()                       # allowed again (no provider here, so it lands in the input box)
    assert "secret-output-42" in page.assistant.input.toPlainText()
