"""Background task execution for the GUI.

``run_task`` executes a callable in ``QThreadPool`` and delivers the result
back on the GUI thread. Callers get a ``TaskHandle`` that can cancel the work
(cooperatively via a ``threading.Event``) and suppress late callbacks, which
prevents callbacks into widgets that were already closed.
"""
from __future__ import annotations

import inspect
import logging
import threading
import traceback
from typing import Any, Callable

import shiboken6
from PySide6.QtCore import QCoreApplication, QObject, QRunnable, QThreadPool, Signal

log = logging.getLogger(__name__)


class _Signals(QObject):
    finished = Signal(object)
    failed = Signal(object)
    progress = Signal(object)


class TaskHandle:
    def __init__(self) -> None:
        self.cancel_event = threading.Event()
        self.done = threading.Event()
        self._suppressed = False

    def cancel(self) -> None:
        self.cancel_event.set()
        self._suppressed = True

    @property
    def active(self) -> bool:
        return not self.done.is_set()


class _Runnable(QRunnable):
    def __init__(self, fn: Callable[..., Any], args: tuple, kwargs: dict, signals: _Signals,
                 handle: TaskHandle):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.signals, self.handle = signals, handle
        self.setAutoDelete(True)

    def run(self) -> None:  # executes in a worker thread
        # Always emit: delivery is queued to the GUI thread, where callbacks check
        # suppression and the signals object is released (never destroy a
        # GUI-thread QObject from this worker thread).
        try:
            result = self.fn(*self.args, **self.kwargs)
        except BaseException as e:  # noqa: BLE001 - forwarded to the UI
            if not getattr(e, "user_message", None):
                log.error("Background task failed: %s\n%s", e, traceback.format_exc())
            self.handle.done.set()
            self.signals.failed.emit(e)
        else:
            self.handle.done.set()
            self.signals.finished.emit(result)


_live: set[_Signals] = set()  # keeps signal objects alive until delivery


def pool() -> QThreadPool:
    p = QThreadPool.globalInstance()
    if p.maxThreadCount() < 8:
        p.setMaxThreadCount(8)
    return p


def run_task(fn: Callable[..., Any], *args: Any,
             on_done: Callable[[Any], None] | None = None,
             on_error: Callable[[BaseException], None] | None = None,
             on_progress: Callable[[Any], None] | None = None,
             context: QObject | None = None,
             **kwargs: Any) -> TaskHandle:
    """Run ``fn(*args, **kwargs)`` in the thread pool.

    If ``fn`` accepts ``cancel_event`` / ``progress`` keyword arguments they are
    injected automatically. ``context``: callbacks are bound to this QObject's
    lifetime (they are not delivered after it is destroyed).
    """
    handle = TaskHandle()
    # Parented to the application: Python refcounting (which may drop to zero in
    # the worker thread) can then never destroy this GUI-thread QObject; it is
    # deleted with deleteLater() on the GUI thread after delivery.
    signals = _Signals(QCoreApplication.instance())
    _live.add(signals)
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    if "cancel_event" in params and "cancel_event" not in kwargs:
        kwargs["cancel_event"] = handle.cancel_event
    if "progress" in params and "progress" not in kwargs:
        kwargs["progress"] = signals.progress.emit

    def deliver(cb: Callable[[Any], None] | None) -> Callable[[Any], None]:
        def slot(value: Any) -> None:
            if cb is None or handle._suppressed:
                return
            if context is not None and not shiboken6.isValid(context):
                return
            cb(value)
        return slot

    signals.finished.connect(deliver(on_done))
    signals.failed.connect(deliver(on_error))
    if on_progress:
        signals.progress.connect(deliver(on_progress))
    # Connected last, so it runs after the callbacks, on the GUI thread.
    def release(_v: Any = None) -> None:
        if signals in _live:
            _live.discard(signals)
            signals.deleteLater()

    signals.finished.connect(release)
    signals.failed.connect(release)
    pool().start(_Runnable(fn, args, kwargs, signals, handle))
    return handle
