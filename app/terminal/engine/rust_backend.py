"""The Rust terminal engine: the optional native extension module ``termora_engine``.

The extension is built from ``rust_engine/`` with maturin (see docs/RUST_ENGINE_SETUP.md) and
shipped inside the packaged app; when it is missing or incompatible this backend reports itself
unavailable and the engine manager uses the Python engine instead.

Threads per session: one Python reader thread here (blocked inside ``read()`` with the GIL released)
plus the native reader/writer/waiter threads inside the extension.
"""
from __future__ import annotations

import importlib
import logging
import os
import sys
import threading
from types import ModuleType

from PySide6.QtCore import QObject

from app.core.logging_setup import redact
from app.terminal.engine.engine_interface import (
    BackendSession,
    EngineHealth,
    TerminalBackend,
)
from app.terminal.jobs import ProcessJob, session_job

log = logging.getLogger(__name__)

MODULE_NAME = "termora_engine"
#: Extension versions this Python code was written against (major, minor). Others are refused.
COMPATIBLE = {(0, 1)}
DISABLE_ENV = "TERMORA_DISABLE_RUST_ENGINE"     # "1" = behave as if the extension were missing
_READ_TIMEOUT_MS = 100


def parse_version(text: str) -> tuple[int, int] | None:
    try:
        major, minor = text.split(".")[:2]
        return int(major), int(minor)
    except (ValueError, AttributeError):
        return None


class RustPtySession(BackendSession):
    engine_name = "rust"

    def __init__(self, module: ModuleType, parent: QObject | None = None, job: ProcessJob | None = None):
        super().__init__(parent)
        self._mod = module
        self._job = job
        self._native = None
        self._reader_thread: threading.Thread | None = None
        self._closing = False
        self.pid: int | None = None
        self.in_job = False

    @property
    def running(self) -> bool:
        native = self._native
        return native is not None and native.is_alive()

    def start(self, args: list[str], env: dict[str, str], cols: int, rows: int, cwd: str | None = None) -> None:
        if self.running:
            raise RuntimeError("session already running")
        self._closing = False
        log.info("Rust PTY start: %s", redact(" ".join(args)))
        native = self._mod.PtySession(list(args), env=dict(env), cwd=cwd, cols=max(10, int(cols)),
                                      rows=max(2, int(rows)))
        self._native = native
        self.pid = native.pid
        self.in_job = (self._job or session_job()).assign(self.pid) if self.pid else False
        if not self.in_job and sys.platform == "win32":
            log.warning("Terminal process %s could not be added to the cleanup job", self.pid)
        self._reader_thread = threading.Thread(target=self._reader, args=(native,), daemon=True,
                                               name="rust-pty-reader")
        self._reader_thread.start()

    def _reader(self, native) -> None:
        try:
            while True:
                data = native.read(_READ_TIMEOUT_MS)
                if data is None:
                    break
                if data:
                    self.data_received.emit(data)
            native.wait(2000)
            code = native.exit_code
        except Exception as e:  # noqa: BLE001 - report the end of the session; never restart it
            log.warning("Rust terminal session failed: %s", e)
            code = None
        if not self._closing and native is self._native:
            self.exited.emit(code)

    def write(self, text: str) -> None:
        native = self._native
        if native is None or not text:
            return
        try:
            native.write(text)
        except self._mod.SessionClosed:
            pass                      # the child already exited; `exited` is on its way
        except Exception as e:  # noqa: BLE001
            log.debug("Rust PTY write failed: %s", e)

    def resize(self, cols: int, rows: int) -> None:
        native = self._native
        if native is not None and native.is_alive():
            try:
                native.resize(max(10, int(cols)), max(2, int(rows)))
            except Exception as e:  # noqa: BLE001
                log.debug("Rust PTY resize failed: %s", e)

    def close(self, wait: float = 3.0) -> None:
        self._closing = True
        native, self._native = self._native, None
        if native is not None:
            try:
                native.close(int(wait * 1000))
            except Exception as e:  # noqa: BLE001
                log.debug("Rust PTY close failed: %s", e)
        t, self._reader_thread = self._reader_thread, None
        if t is not None and t is not threading.current_thread():
            t.join(wait)


class RustBackend(TerminalBackend):
    name = "rust"
    display_name = "Rust Engine"

    def __init__(self, module_name: str = MODULE_NAME) -> None:
        self._module_name = module_name
        self._module: ModuleType | None = None
        self._error = ""
        self._loaded = False

    def _load(self) -> ModuleType | None:
        if self._loaded:
            return self._module
        self._loaded = True
        if os.environ.get(DISABLE_ENV) == "1":
            self._error = f"Disabled by {DISABLE_ENV}=1."
            return None
        try:
            mod = importlib.import_module(self._module_name)
        except ImportError as e:
            self._error = f"The native engine is not installed ({e})."
            return None
        except Exception as e:  # noqa: BLE001 - a broken DLL must not take the app down
            self._error = f"The native engine failed to load: {e}"
            return None
        ver = parse_version(getattr(mod, "__version__", ""))
        if ver not in COMPATIBLE:
            self._error = (f"Native engine version {getattr(mod, '__version__', '?')} is not compatible with "
                           f"this Termora build (expects {', '.join(f'{a}.{b}.x' for a, b in sorted(COMPATIBLE))}).")
            return None
        self._module = mod
        self._error = ""
        return mod

    @property
    def error(self) -> str:
        self._load()
        return self._error

    def is_available(self) -> bool:
        return self._load() is not None

    def get_version(self) -> str:
        mod = self._load()
        return str(getattr(mod, "__version__", "")) if mod else ""

    def health_check(self, deep: bool = False) -> EngineHealth:
        mod = self._load()
        if mod is None:
            return EngineHealth(self.name, False, False, "", self._error)
        try:
            facts = dict(mod.health_check())
        except Exception as e:  # noqa: BLE001
            return EngineHealth(self.name, True, False, self.get_version(), f"Health check failed: {e}")
        health = EngineHealth(self.name, True, True, self.get_version(),
                              "Native high-performance terminal backend.", facts)
        if deep:
            from app.terminal.engine.selftest import run_rust_self_test
            passed, detail = run_rust_self_test(mod)
            health.healthy = passed
            health.detail = detail
        return health

    def create_session(self, parent: QObject | None, job: ProcessJob | None) -> BackendSession:
        mod = self._load()
        if mod is None:
            raise RuntimeError(self._error or "Rust engine unavailable")
        return RustPtySession(mod, parent, job)
