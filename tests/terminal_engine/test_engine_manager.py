"""Engine selection (Python / Rust / Auto), fallback and the never-migrate rule."""
from __future__ import annotations

import pytest

from app.terminal.engine.engine_manager import TerminalEngineManager
from app.terminal.engine.terminal_adapter import EngineUnavailableError
from tests.terminal_engine.fakes import FakeBackend, FakeSettings


def manager(engine="auto", fallback=True, rust_enabled=True, **rust_kw) -> TerminalEngineManager:
    s = FakeSettings(terminal_engine=engine, terminal_engine_fallback=fallback, terminal_rust_enabled=rust_enabled)
    return TerminalEngineManager(s, {"python": FakeBackend("python"), "rust": FakeBackend("rust", **rust_kw)})


def test_python_selection():
    sel = manager("python").select()
    assert (sel.engine, sel.fallback, sel.error) == ("python", False, "")


def test_rust_selection():
    sel = manager("rust").select()
    assert (sel.engine, sel.fallback, sel.allow_fallback) == ("rust", False, True)
    assert manager("rust", fallback=False).select().allow_fallback is False


def test_auto_prefers_rust_when_available():
    assert manager("auto").select().engine == "rust"


@pytest.mark.parametrize("kw", [{"available": False}, {"healthy": False}])
def test_auto_uses_python_when_rust_unavailable_or_unhealthy(kw):
    sel = manager("auto", **kw).select()
    assert sel.engine == "python" and not sel.fallback and not sel.error
    assert "Auto mode" in sel.reason


def test_auto_respects_rust_master_switch():
    sel = manager("auto", rust_enabled=False).select()
    assert sel.engine == "python" and "turned off" in sel.reason


def test_rust_forced_but_missing_falls_back_when_enabled():
    sel = manager("rust", available=False).select()
    assert sel.engine == "python" and sel.fallback and "fallback" in sel.reason


def test_rust_forced_but_missing_without_fallback_is_an_error(qtbot):
    m = manager("rust", fallback=False, available=False)
    sel = m.select()
    assert sel.error and "unavailable" in sel.error
    s = m.create_session(None)
    with pytest.raises(EngineUnavailableError):
        s.start(["x"], {}, 80, 24)
    assert not s.running


def test_invalid_configuration_behaves_like_auto():
    m = TerminalEngineManager(FakeSettings(terminal_engine="warp-drive"),
                              {"python": FakeBackend("python"), "rust": FakeBackend("rust")})
    assert m.select().requested == "auto" and m.select().engine == "rust"


def test_failed_rust_start_falls_back_once_without_rerun(qtbot):
    m = manager("auto", fail_start=OSError("CreatePseudoConsole failed"))
    s = m.create_session(None)
    assert s.engine == "rust"
    with qtbot.waitSignal(s.engine_changed, timeout=1000):
        s.start(["shell"], {"A": "1"}, 100, 30, cwd="C:/")
    rust_sess = m.backends["rust"].sessions[0]
    py_sess = m.backends["python"].sessions[0]
    assert s.engine == "python" and s.is_fallback and "CreatePseudoConsole" in s.fallback_reason
    assert rust_sess.closed and rust_sess.started_with is None       # nothing ran on Rust
    assert py_sess.started_with == (["shell"], 100, 30, "C:/")       # started exactly once
    # Auto mode now avoids Rust for new sessions until a health check passes.
    assert m.select().engine == "python"
    assert m.health("rust").healthy is False
    m.refresh_health(deep=True)
    assert m.select().engine == "rust"


def test_failed_rust_start_without_fallback_raises(qtbot):
    m = manager("rust", fallback=False, fail_start=OSError("boom"))
    s = m.create_session(None)
    with pytest.raises(OSError):
        s.start(["shell"], {}, 80, 24)
    assert s.engine == "rust" and not s.is_fallback
    assert m.backends["python"].sessions == []


def test_python_start_failure_is_not_retried(qtbot):
    m = manager("python")
    m.backends["python"].fail_start = OSError("no pty")
    s = m.create_session(None)
    with pytest.raises(OSError):
        s.start(["shell"], {}, 80, 24)
    assert len(m.backends["python"].sessions) == 1 and m.backends["rust"].sessions == []


def test_changing_the_setting_never_migrates_open_sessions(qtbot):
    m = manager("rust")
    first = m.create_session(None)
    first.start(["a"], {}, 80, 24)
    m.settings.set("terminal_engine", "python")
    second = m.create_session(None)
    second.start(["b"], {}, 80, 24)
    assert (first.engine, second.engine) == ("rust", "python")
    assert first.running and m.backends["rust"].sessions[0].closed is False


def test_session_passthrough(qtbot):
    m = manager("python")
    s = m.create_session(None)
    s.start(["a"], {}, 80, 24)
    s.write("ls\r")
    assert m.backends["python"].sessions[0].writes == ["ls\r"]
    assert s.pid == 1234 and s.running
    s.close()
    assert not s.running


def test_signals_are_forwarded(qtbot):
    m = manager("python")
    s = m.create_session(None)
    inner = m.backends["python"].sessions[0]
    with qtbot.waitSignal(s.data_received, timeout=1000) as got:
        inner.data_received.emit("hello")
    assert got.args == ["hello"]
    with qtbot.waitSignal(s.exited, timeout=1000) as ex:
        inner.exited.emit(5)
    assert ex.args == [5]


def test_session_manager_counts_engines(qtbot):
    from app.terminal.session_manager import TerminalSessionManager

    m = manager("auto")
    sm = TerminalSessionManager(engines=m)
    a = sm.create(None)
    a.start(["x"], {}, 80, 24)
    m.settings.set("terminal_engine", "python")
    b = sm.create(None)
    b.start(["y"], {}, 80, 24)
    assert sm.engine_counts() == {"rust": 1, "python": 1}
    sm.shutdown_all()
    assert sm.sessions() == []
