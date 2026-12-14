"""Both engines, same tests, real processes: lifecycle, I/O, Unicode, large output, resize, cleanup.

The Rust tests are skipped (not failed) when the native extension is not installed in this
environment; build it with ``scripts/build_rust_engine.ps1`` / ``.sh``.
"""
from __future__ import annotations

import os
import sys
import time

import pytest

from app.terminal.engine.python_backend import PythonBackend
from app.terminal.engine.rust_backend import RustBackend
from app.terminal.profiles import local_environment

WIN = sys.platform == "win32"
RUST = RustBackend()
ENGINES = [
    pytest.param(PythonBackend(), id="python"),
    pytest.param(RUST, id="rust", marks=pytest.mark.skipif(not RUST.is_available(),
                                                         reason=f"native engine not installed: {RUST.error}")),
]


def shell_c(cmd: str) -> list[str]:
    if WIN:
        return [os.environ.get("ComSpec", "cmd.exe"), "/d", "/c", cmd]
    return ["/bin/sh", "-c", cmd]


def interactive() -> list[str]:
    return [os.environ.get("ComSpec", "cmd.exe"), "/d", "/q"] if WIN else ["/bin/sh"]


NL = "\r" if WIN else "\n"


class Collector:
    def __init__(self, session):
        self.text = ""
        self.exit = "running"
        session.data_received.connect(self._data)
        session.exited.connect(self._exit)

    def _data(self, d):
        self.text += d

    def _exit(self, code):
        self.exit = code


def started(qtbot, backend, argv, cols=100, rows=30):
    s = backend.create_session(None, None)
    c = Collector(s)
    s.start(argv, local_environment(), cols, rows)
    return s, c


@pytest.mark.parametrize("backend", ENGINES)
def test_lifecycle_and_exit_code(qtbot, backend):
    s, c = started(qtbot, backend, shell_c("echo engine-lifecycle && exit 4"))
    assert s.pid and s.engine_name == backend.name
    qtbot.waitUntil(lambda: c.exit != "running", timeout=20000)
    assert "engine-lifecycle" in c.text and c.exit == 4
    assert not s.running
    s.close()


@pytest.mark.parametrize("backend", ENGINES)
def test_interactive_input_output(qtbot, backend):
    s, c = started(qtbot, backend, interactive())
    s.write(f"echo typed-{1 + 1}-ok{NL}")
    qtbot.waitUntil(lambda: "typed-2-ok" in c.text.replace("typed-{1 + 1}", ""), timeout=20000)
    s.write(f"exit{NL}")
    qtbot.waitUntil(lambda: c.exit != "running", timeout=20000)
    assert c.exit == 0
    s.close()


@pytest.mark.parametrize("backend", ENGINES)
def test_unicode(qtbot, backend):
    s, c = started(qtbot, backend, shell_c("echo grüße ✓ 日本 🎉"))
    qtbot.waitUntil(lambda: c.exit != "running", timeout=20000)
    assert "grüße ✓ 日本" in c.text
    s.close()


@pytest.mark.parametrize("backend", ENGINES)
def test_large_output(qtbot, backend, tmp_path):
    lines = 20000
    f = tmp_path / "big.txt"
    f.write_text("".join(f"row {i:06} {'x' * 40}\n" for i in range(lines)), encoding="ascii")
    cmd = f"type {f} & echo DONE-MARKER" if WIN else f"cat '{f}'; echo DONE-MARKER"
    s, c = started(qtbot, backend, shell_c(cmd))
    qtbot.waitUntil(lambda: c.exit != "running", timeout=60000)
    assert "DONE-MARKER" in c.text
    for i in (0, lines // 2, lines - 1):
        assert f"row {i:06}" in c.text
    s.close()


@pytest.mark.parametrize("backend", ENGINES)
def test_resize(qtbot, backend):
    s, c = started(qtbot, backend, interactive(), cols=100, rows=30)
    s.resize(91, 27)
    time.sleep(0.3)
    s.write(("mode con" if WIN else "stty size") + NL)
    if WIN:
        qtbot.waitUntil(lambda: "Columns:" in c.text, timeout=20000)
        cols = next(ln for ln in c.text.splitlines() if "Columns:" in ln)
        assert int(cols.split(":")[1].split()[0]) == 91
    else:
        qtbot.waitUntil(lambda: "27 91" in c.text, timeout=20000)
    s.close()


@pytest.mark.parametrize("backend", ENGINES)
def test_close_terminates_process(qtbot, backend):
    s, c = started(qtbot, backend, shell_c("ping -n 60 127.0.0.1" if WIN else "sleep 60"))
    pid = s.pid
    time.sleep(0.5)
    assert s.running
    t = time.monotonic()
    s.close(wait=5)
    assert time.monotonic() - t < 6
    assert not s.running
    assert _dead(pid)
    assert c.exit == "running"            # a deliberate close is not reported as a crash
    s.close()                             # idempotent


@pytest.mark.parametrize("backend", ENGINES)
def test_multiple_sessions(qtbot, backend):
    sessions = [started(qtbot, backend, shell_c(f"echo multi-{i}")) for i in range(5)]
    for i, (s, c) in enumerate(sessions):
        qtbot.waitUntil(lambda c=c: c.exit != "running", timeout=30000)
        assert f"multi-{i}" in c.text
    for s, _ in sessions:
        s.close()


def test_rust_unavailable_module_reports_reason():
    b = RustBackend(module_name="termora_engine_does_not_exist")
    assert not b.is_available()
    h = b.health_check()
    assert h.status == "unavailable" and "not installed" in h.detail


def test_rust_incompatible_version_is_refused(monkeypatch):
    import types

    fake = types.ModuleType("fake_engine")
    fake.__version__ = "7.0.0"
    monkeypatch.setitem(sys.modules, "fake_engine", fake)
    b = RustBackend(module_name="fake_engine")
    assert not b.is_available() and "not compatible" in b.error


def test_rust_can_be_disabled_by_environment(monkeypatch):
    monkeypatch.setenv("TERMORA_DISABLE_RUST_ENGINE", "1")
    assert not RustBackend().is_available()


@pytest.mark.parametrize("backend", ENGINES)
def test_deep_health_check(backend):
    h = backend.health_check(deep=True)
    assert h.available and h.healthy, h.detail
    assert "passed" in h.detail


def _dead(pid: int, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


def _alive(pid: int) -> bool:
    if WIN:
        import ctypes

        k = ctypes.WinDLL("kernel32")
        k.OpenProcess.restype = ctypes.c_void_p
        h = k.OpenProcess(0x00100000, False, pid)
        if not h:
            return False
        try:
            return k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 0x102
        finally:
            k.CloseHandle(ctypes.c_void_p(h))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:   # a zombie still "exists"; reap check via /proc state
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split()[2] != "Z"
    except OSError:
        return True
