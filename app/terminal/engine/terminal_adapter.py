"""The session object a terminal pane talks to, whatever engine runs underneath.

:class:`EngineSession` exposes the same API as the original ``PtySession`` (so the pane code did not
have to change) and adds:

* ``engine``          – the engine actually running this pane ("python" / "rust")
* ``selection``       – why it was chosen (:class:`EngineSelection`)
* ``fallback_reason`` – set when the Rust engine failed to *start* and the Python engine took over
* ``engine_changed``  – emitted when that happens, so the pane can show it

A fallback only ever happens while starting: the Rust spawn raised, so nothing ran and nothing can
be run twice. A session that dies later is reported as ended, never restarted on another engine.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject, Signal

from app.terminal.engine.config import ENGINE_PYTHON, ENGINE_RUST
from app.terminal.engine.engine_interface import BackendSession

log = logging.getLogger(__name__)


class EngineUnavailableError(RuntimeError):
    pass


class EngineSession(QObject):
    data_received = Signal(str)
    exited = Signal(object)
    engine_changed = Signal(object)      # self

    def __init__(self, manager, parent: QObject | None = None, job=None):
        super().__init__(parent)
        self._manager = manager
        self._job = job
        self.selection = manager.select()
        self.fallback_reason = "" if not self.selection.fallback else self.selection.reason
        self._inner: BackendSession | None = None
        if not self.selection.error:
            self._attach(manager.backend(self.selection.engine).create_session(self, job))

    # -- plumbing ------------------------------------------------------------------------------------------
    def _attach(self, inner: BackendSession) -> None:
        self._inner = inner
        inner.data_received.connect(self.data_received)
        inner.exited.connect(self.exited)

    def _detach(self) -> None:
        inner, self._inner = self._inner, None
        if inner is None:
            return
        for sig, target in ((inner.data_received, self.data_received), (inner.exited, self.exited)):
            try:
                sig.disconnect(target)
            except (RuntimeError, TypeError):
                pass
        try:
            inner.close(wait=1)
        except Exception as e:  # noqa: BLE001
            log.debug("closing failed engine session: %s", e)
        inner.deleteLater()

    # -- info ----------------------------------------------------------------------------------------------
    @property
    def engine(self) -> str:
        return self._inner.engine_name if self._inner is not None else self.selection.engine

    @property
    def is_fallback(self) -> bool:
        return bool(self.fallback_reason)

    @property
    def pid(self) -> int | None:
        return getattr(self._inner, "pid", None)

    @property
    def in_job(self) -> bool:
        return bool(getattr(self._inner, "in_job", False))

    @property
    def running(self) -> bool:
        return self._inner is not None and self._inner.running

    # -- API -----------------------------------------------------------------------------------------------
    def start(self, args: list[str], env: dict[str, str], cols: int, rows: int, cwd: str | None = None) -> None:
        if self._inner is None:
            raise EngineUnavailableError(self.selection.error or "No terminal engine is available.")
        from app.terminal.engine.native_ssh import NativeSshSession
        if isinstance(self._inner, NativeSshSession):        # this pane used native SSH before
            self._detach()
            self._attach(self._manager.backend(self.engine).create_session(self, self._job))
        try:
            self._inner.start(args, env, cols, rows, cwd=cwd)
            return
        except Exception as e:
            if self.engine != ENGINE_RUST or not self.selection.allow_fallback:
                raise
            reason = str(e) or type(e).__name__
        # The Rust spawn failed, so nothing was started: switching engines cannot run anything twice.
        self._manager.note_failure(ENGINE_RUST, reason)
        self._detach()
        self._attach(self._manager.backend(ENGINE_PYTHON).create_session(self, self._job))
        self.fallback_reason = f"The Rust engine could not start this session ({reason}). Using the Python engine."
        self.engine_changed.emit(self)
        self._inner.start(args, env, cols, rows, cwd=cwd)

    def use_session(self, inner: BackendSession) -> None:
        """Replace the (not yet started) backend session, e.g. with a native SSH session on the same
        engine. The pane keeps its signal connections because they go through this facade."""
        if self.running:
            raise RuntimeError("cannot replace a running session")
        self._detach()
        inner.setParent(self)
        self._attach(inner)

    def write(self, text: str) -> None:
        if self._inner is not None:
            self._inner.write(text)

    def resize(self, cols: int, rows: int) -> None:
        if self._inner is not None:
            self._inner.resize(cols, rows)

    def close(self, wait: float = 3.0) -> None:
        if self._inner is not None:
            self._inner.close(wait)
