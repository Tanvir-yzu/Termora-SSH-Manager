from __future__ import annotations

import gc
import threading
import time

from PySide6.QtCore import QObject

from app.workers import tasks
from app.workers.tasks import run_task


def test_task_result_delivered_and_signals_released(qtbot):
    before = set(tasks._live)
    results = []
    run_task(lambda: 42, on_done=results.append)
    qtbot.waitUntil(lambda: results == [42], timeout=3000)
    qtbot.waitUntil(lambda: not (tasks._live - before), timeout=3000)


def test_task_error_delivered(qtbot):
    errors = []

    def boom():
        raise ValueError("nope")
    run_task(boom, on_error=errors.append)
    qtbot.waitUntil(lambda: len(errors) == 1, timeout=3000)
    assert isinstance(errors[0], ValueError)


def test_cancel_event_injected_and_callbacks_suppressed(qtbot):
    seen = {}
    done = []
    started = threading.Event()

    def work(cancel_event=None):
        seen["ev"] = cancel_event
        started.set()
        cancel_event.wait(3)
        return "late"

    h = run_task(work, on_done=done.append)
    started.wait(3)
    h.cancel()
    qtbot.waitUntil(lambda: h.done.is_set(), timeout=4000)
    qtbot.wait(100)
    assert seen["ev"] is h.cancel_event and done == []


def test_progress_and_context_lifetime(qtbot):
    progress, done = [], []

    def work(progress=None):
        for i in range(3):
            progress(i)
        return "ok"

    run_task(work, on_progress=progress.append, on_done=done.append)
    qtbot.waitUntil(lambda: done == ["ok"], timeout=3000)
    assert progress == [0, 1, 2]

    ctx = QObject()
    late = []
    gate = threading.Event()
    run_task(lambda: gate.wait(3) or "x", on_done=late.append, context=ctx)
    ctx.deleteLater()
    qtbot.wait(50)
    gate.set()
    qtbot.wait(300)
    assert late == []  # not delivered to a destroyed receiver


def test_many_tasks_no_crash(qtbot):
    """Regression: signal objects used to be destroyed from worker threads."""
    before = set(tasks._live)
    out = []
    for i in range(200):
        run_task(lambda i=i: (time.sleep(0.001), i)[1], on_done=out.append)
    gc.collect()
    qtbot.waitUntil(lambda: len(out) == 200, timeout=15000)
    gc.collect()
    qtbot.waitUntil(lambda: not (tasks._live - before), timeout=3000)
