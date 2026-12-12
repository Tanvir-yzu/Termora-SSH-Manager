"""Typing Speed Challenge — a retro terminal typing test.
Permissions: register_sidebar.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any

import termora_plugin as tp

ui = tp.ui

PASSAGES = {
    "easy": [
        "small steps make strong habits and clear goals help us move forward",
        "practice every day and progress will follow with patience and focus",
        "write clean code solve small problems and keep learning something new",
    ],
    "medium": [
        "A reliable system is built through careful testing, clear logs, and steady improvements.",
        "Great developers turn complicated problems into small steps they can understand.",
        "The terminal is a powerful workspace where curiosity meets practical engineering.",
    ],
    "hard": [
        "Concurrency requires discipline: protect shared state, handle failures, and keep callbacks responsive.",
        "Good software balances readability, performance, security, and maintainability without unnecessary complexity.",
        "Measure what matters, validate every assumption, and make each improvement observable.",
    ],
}


def _safe_text(value: Any, limit: int = 1000) -> str:
    if not isinstance(value, str):
        return ""
    return value[:limit].replace("\x00", "")


def score_attempt(target: str, typed: str, elapsed_seconds: float) -> dict[str, float | int]:
    """Return WPM, character accuracy, elapsed seconds and matching characters."""
    target = _safe_text(target)
    typed = _safe_text(typed)
    elapsed = max(float(elapsed_seconds), 0.01)
    matches = sum(1 for a, b in zip(target, typed) if a == b)
    accuracy = (matches / max(len(target), len(typed), 1)) * 100.0
    correct_words = sum(
        1 for a, b in zip(target.split(), typed.split()) if a == b
    )
    minutes = elapsed / 60.0
    wpm = correct_words / minutes
    return {
        "wpm": round(wpm, 1),
        "accuracy": round(accuracy, 1),
        "elapsed": round(elapsed, 1),
        "matches": matches,
        "correct_words": correct_words,
    }


class TypingChallenge:
    def __init__(self, ctx: tp.PluginContext) -> None:
        self.ctx = ctx
        self.panel = ctx.panel("main")
        self.difficulty = "easy"
        self.target = ""
        self.started_at: float | None = None
        self.active = False
        self.last_result: dict[str, Any] | None = None
        self.lock = threading.Lock()

    def render(self) -> None:
        self.panel.render(ui.column(
            ui.heading("TYPING SPEED CHALLENGE // v1.0", id="title"),
            ui.text("RETRO TERMINAL MODE  |  TYPE THE PASSAGE EXACTLY", style="muted"),
            ui.divider(),
            ui.row(
                ui.text("DIFFICULTY", style="mono"),
                ui.select("difficulty", ["easy", "medium", "hard"],
                          value=self.difficulty, label="Level"),
            ),
            ui.text("TARGET BUFFER", style="mono"),
            ui.text("Press START to load a passage.", id="passage", style="mono"),
            ui.row(
                ui.button("start", "START CHALLENGE", style="primary"),
                ui.button("reset", "RESET", style="ghost"),
            ),
            ui.divider(),
            ui.text("INPUT // type the full passage, then press Enter", style="mono"),
            ui.input("typed", label="Your text", value="", placeholder="Type here and press Enter..."),
            ui.button("submit", "SUBMIT RESULT", style="primary"),
            ui.status("status", text="SYSTEM READY. Awaiting start.", level="info"),
            ui.text("WPM: --   ACCURACY: --   TIME: --", id="metrics", style="mono"),
            ui.outputs("history", tabs=[]),
        ))

    def start(self, values: dict[str, Any] | None = None) -> None:
        values = values or {}
        selected = values.get("difficulty", self.difficulty)
        if selected in ("easy", "medium", "hard"):
            self.difficulty = selected
        with self.lock:
            self.target = random.choice(PASSAGES[self.difficulty])
            self.started_at = time.monotonic()
            self.active = True
            self.last_result = None
        self.panel.update("difficulty", value=self.difficulty)
        self.panel.update("passage", text=self.target)
        self.panel.update("typed", value="")
        self.panel.update("metrics", text="WPM: --   ACCURACY: --   TIME: RUNNING")
        self.panel.update("history", tabs=[])
        self.panel.update("status", text="TIMER STARTED. Type the passage and submit.", level="running")

    def submit(self, values: dict[str, Any]) -> None:
        with self.lock:
            if not self.active or self.started_at is None or not self.target:
                self.panel.update("status", text="No active challenge. Press START first.", level="warning")
                return
            typed = _safe_text(values.get("typed", ""), 1000)
            elapsed = time.monotonic() - self.started_at
            target = self.target
            self.active = False
        result = score_attempt(target, typed, elapsed)
        self.last_result = result
        metrics = (
            f"WPM: {result['wpm']}   ACCURACY: {result['accuracy']}%   "
            f"TIME: {result['elapsed']}s"
        )
        summary = (
            f"RESULT: {result['wpm']} WPM | {result['accuracy']}% accuracy | "
            f"{result['elapsed']} seconds\n"
            f"Matching characters: {result['matches']}/{max(len(target), len(typed))}\n"
            f"Correct words: {result['correct_words']}/{len(target.split())}"
        )
        self.panel.update("metrics", text=metrics)
        self.panel.update("history", tabs=[{
            "id": "result", "title": "Latest result", "text": summary, "status": "ok"
        }])
        level = "success" if result["accuracy"] >= 95 else "warning"
        self.panel.update("status", text="CHALLENGE COMPLETE. Start again to improve your score.", level=level)

    def reset(self, values: dict[str, Any] | None = None) -> None:
        with self.lock:
            self.active = False
            self.started_at = None
            self.target = ""
            self.last_result = None
        self.panel.update("passage", text="Press START to load a passage.")
        self.panel.update("typed", value="")
        self.panel.update("metrics", text="WPM: --   ACCURACY: --   TIME: --")
        self.panel.update("history", tabs=[])
        self.panel.update("status", text="RESET COMPLETE. Awaiting start.", level="info")

    def shutdown(self) -> None:
        with self.lock:
            self.active = False


def activate(ctx: tp.PluginContext) -> None:
    app = TypingChallenge(ctx)
    try:
        app.render()
    except tp.PermissionDenied:
        ctx.log.warning("Grant register_sidebar to use Typing Speed Challenge.")
        return

    @app.panel.on("start", event="click")
    def _start(values: dict) -> None:
        app.start(values)

    @app.panel.on("submit", event="click")
    def _submit(values: dict) -> None:
        app.submit(values)

    @app.panel.on("typed", event="submit")
    def _typed_submit(values: dict) -> None:
        app.submit(values)

    @app.panel.on("reset", event="click")
    def _reset(values: dict) -> None:
        app.reset(values)

    @ctx.on_shutdown
    def _shutdown() -> None:
        app.shutdown()
