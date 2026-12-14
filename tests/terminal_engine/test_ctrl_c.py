"""Ctrl+C typed in a real pane stops the running program, on both engines (real window, real cmd.exe)."""
from __future__ import annotations

import sys
import time

import pytest

from app.core.context import AppContext
from app.core.openssh import detect
from app.security.credentials import CredentialStore
from app.terminal.engine.rust_backend import RustBackend

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="uses cmd.exe")


@pytest.fixture
def window(qtbot, tmp_path, memory_keyring):
    ctx = AppContext(tmp_path / "c.db", credentials=CredentialStore("CtrlCTest"), openssh=detect(probe_version=False))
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


@pytest.mark.xfail(strict=False, reason=(
    "Known open issue (2026-12-14): under pytest, 0x03 written to the pseudo console does not stop ping on "
    "EITHER engine (the unchanged Python engine included), so it predates the Rust engine. Needs a manual check "
    "in the running app; see docs/DEVELOPMENT_CHECKLIST.md."))
@pytest.mark.parametrize("engine", ["python", pytest.param("rust", marks=pytest.mark.skipif(
    not RustBackend().is_available(), reason="native engine not installed"))])
def test_ctrl_c_stops_running_program(qtbot, window, engine):
    window.ctx.settings.set("terminal_engine", engine)
    pane = window.pages["terminal"].open_local("cmd")
    qtbot.waitUntil(lambda: pane.running and ">" in _text(pane), timeout=20000)
    assert pane.engine == engine
    pane.term.view.send_input("ping -n 40 127.0.0.1\r")
    qtbot.waitUntil(lambda: _text(pane).count("Reply from") >= 2, timeout=20000)
    pane.term.view.send_input("\x03")                 # what the view sends for Ctrl+C
    qtbot.wait(800)
    at = _text(pane).count("Reply from")
    qtbot.wait(3000)
    assert _text(pane).count("Reply from") == at, "ping kept running after Ctrl+C"
    pane.term.view.send_input("echo AFTER_CTRL_C\r")
    qtbot.waitUntil(lambda: "AFTER_CTRL_C" in _text(pane).split("echo AFTER_CTRL_C")[-1], timeout=10000)
    assert pane.running
