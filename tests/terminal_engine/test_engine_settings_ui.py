"""Settings → Terminal → Engine panel, and engine switching in the real application window."""
from __future__ import annotations

import sys

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.terminal.engine.engine_manager import TerminalEngineManager
from app.terminal.engine.rust_backend import RustBackend
from app.ui.components.terminal_engine_settings import TerminalEngineSettings
from tests.terminal_engine.fakes import FakeBackend

RUST_OK = RustBackend().is_available()


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    c = AppContext(tmp_path / "ui.db", credentials=CredentialStore("EngineUiTest"), openssh=detect(probe_version=False))
    yield c
    c.close()


def make_panel(qtbot, ctx, engines=None):
    p = TerminalEngineSettings(ctx, None, engines=engines)
    qtbot.addWidget(p)
    p.resize(900, 700)
    return p


def test_cards_default_and_apply_state(qtbot, ctx):
    p = make_panel(qtbot, ctx)
    assert set(p.cards) == {"python", "rust", "auto"}
    assert p.selected_engine() == "auto" and p.cards["auto"].property("selected") is True
    assert not p.btn_apply.isEnabled() and p.dirty_label.text() == ""
    assert p.fallback.isChecked() and p.rust_enabled.isChecked()
    assert p.default_shell.count() >= 1


def test_select_apply_persist_and_reset(qtbot, ctx):
    p = make_panel(qtbot, ctx)
    p.cards["python"].radio.click()
    assert p.btn_apply.isEnabled() and p.dirty_label.text() == "Unsaved changes"
    assert ctx.settings.get("terminal_engine") == "auto"           # nothing saved before Apply
    p.fallback.setChecked(False)
    with qtbot.waitSignal(ctx.bus.toast, timeout=1000):
        assert p.apply()
    assert ctx.settings.get("terminal_engine") == "python" and ctx.settings.get("terminal_engine_fallback") is False
    assert not p.btn_apply.isEnabled()
    # A fresh panel (e.g. after a restart) shows the saved values.
    again = make_panel(qtbot, ctx)
    assert again.selected_engine() == "python" and not again.fallback.isChecked()
    # Reset puts the defaults in the form; Apply saves them.
    again.reset_to_defaults()
    assert again.selected_engine() == "auto" and again.fallback.isChecked() and again.is_dirty()
    again.apply()
    assert ctx.settings.get("terminal_engine") == "auto"


def test_clicking_a_card_selects_it(qtbot, ctx):
    from PySide6.QtCore import Qt

    p = make_panel(qtbot, ctx)
    p.show()
    qtbot.mouseClick(p.cards["rust"], Qt.LeftButton)
    assert p.selected_engine() == "rust" and p.cards["rust"].property("selected") is True
    assert p.cards["auto"].property("selected") is False


def test_status_display_after_health_check(qtbot, ctx):
    p = make_panel(qtbot, ctx)
    p.refresh_health()
    qtbot.waitUntil(lambda: not p._checking, timeout=30000)
    assert p.cards["python"].pill.text() == "Healthy"
    assert p.cards["python"].version.text().startswith("Version ")
    if RUST_OK:
        assert p.cards["rust"].pill.text() == "Healthy" and "passed" in p.cards["rust"].detail.text()
        assert p.cards["auto"].pill.text() == "Uses Rust"
    else:
        assert p.cards["rust"].pill.text() == "Unavailable"
        assert p.cards["auto"].pill.text() == "Uses Python"


def test_error_notification_when_rust_forced_but_missing(qtbot, ctx):
    engines = TerminalEngineManager(ctx.settings, {"python": FakeBackend("python"),
                                                  "rust": FakeBackend("rust", available=False)})
    p = make_panel(qtbot, ctx, engines)
    p.cards["rust"].radio.click()
    assert p.warning_label.isVisibleTo(p) and "fallback" in p.warning_label.text().lower()
    assert "Python" in p.selected_label.text()
    p.fallback.setChecked(False)
    assert "will not start" in p.selected_label.text()
    assert "unavailable" in p.warning_label.text()
    p._show_health({})
    assert p.cards["rust"].pill.text() == "Unavailable" and p.cards["rust"].version.text() == "Not installed"


def test_rust_master_switch_changes_auto(qtbot, ctx):
    engines = TerminalEngineManager(ctx.settings, {"python": FakeBackend("python"), "rust": FakeBackend("rust")})
    p = make_panel(qtbot, ctx, engines)
    assert p.cards["auto"].pill.text() == "Uses Rust"
    p.rust_enabled.setChecked(False)
    assert p.cards["auto"].pill.text() == "Uses Python"


def test_narrow_layout_stacks_cards(qtbot, ctx):
    p = make_panel(qtbot, ctx)
    p.show()
    p.resize(420, 800)
    qtbot.waitUntil(lambda: p._columns == 1, timeout=2000)
    p.resize(1000, 800)
    qtbot.waitUntil(lambda: p._columns == 3, timeout=2000)


# ------------------------------------------------------------------------------- real window, real shells
@pytest.fixture
def window(qtbot, tmp_path, memory_keyring):
    ctx = AppContext(tmp_path / "w.db", credentials=CredentialStore("EngineWinTest"), openssh=detect(probe_version=False))
    ctx.settings.set("confirm_on_close_sessions", False)
    from app.ui.main_window import MainWindow
    w = MainWindow(ctx)
    qtbot.addWidget(w)
    w.resize(1300, 800)
    w.show()
    yield w
    w.shutdown()
    ctx.close()


def _text(pane) -> str:
    v = pane.term.view
    return "\n".join(v.screen.line_text(i) for i in range(v.screen.total_lines))


@pytest.mark.skipif(sys.platform != "win32", reason="uses cmd.exe")
@pytest.mark.skipif(not RUST_OK, reason="native engine not installed")
def test_switching_engine_applies_to_new_sessions_only(qtbot, window):
    settings_page = window.pages["settings"]
    panel = settings_page.terminal_engine
    term = window.pages["terminal"]
    panel.cards["rust"].radio.click()
    panel.apply()
    first = term.open_local("cmd")
    qtbot.waitUntil(lambda: first.running and ">" in _text(first), timeout=20000)
    assert first.engine == "rust" and first.engine_label.text() == "Rust"
    first.term.view.send_input("echo ON-RUST\r")
    qtbot.waitUntil(lambda: "ON-RUST" in _text(first).split("echo ON-RUST")[-1], timeout=15000)

    panel.cards["python"].radio.click()
    panel.apply()
    second = term.open_local("cmd")
    qtbot.waitUntil(lambda: second.running and ">" in _text(second), timeout=20000)
    assert second.engine == "python" and second.engine_label.text() == "Python"
    # The open Rust pane was not migrated and still works.
    assert first.engine == "rust" and first.running
    first.term.view.send_input("echo STILL-RUST\r")
    qtbot.waitUntil(lambda: "STILL-RUST" in _text(first).split("echo STILL-RUST")[-1], timeout=15000)
    panel._update_sessions()
    assert "1 Python" in panel.sessions_label.text() and "1 Rust" in panel.sessions_label.text()
    # Restarting a pane keeps its engine.
    first.term.view.send_input("exit\r")
    qtbot.waitUntil(lambda: first.state in ("disconnected", "error"), timeout=15000)   # `exited` delivered
    first.term.view.send_input("\r")
    qtbot.waitUntil(lambda: first.running, timeout=20000)
    assert first.engine == "rust"


@pytest.mark.skipif(sys.platform != "win32", reason="uses cmd.exe")
def test_fallback_is_visible_in_the_pane(qtbot, window, monkeypatch):
    """Rust 'installed' but its spawn fails: the pane starts on Python and says so."""
    from tests.terminal_engine.fakes import FakeBackend as _FB

    engines = window.ctx.terminal_engines
    monkeypatch.setitem(engines.backends, "rust", _FB("rust", fail_start=OSError("simulated ConPTY failure")))
    engines._health.clear()
    window.ctx.settings.set("terminal_engine", "rust")
    pane = window.pages["terminal"].open_local("cmd")
    qtbot.waitUntil(lambda: pane.running and ">" in _text(pane), timeout=20000)
    assert pane.engine == "python" and pane.engine_label.text() == "Python (fallback)"
    assert "simulated ConPTY failure" in pane.engine_label.toolTip()
    assert "could not start this session" in _text(pane)
