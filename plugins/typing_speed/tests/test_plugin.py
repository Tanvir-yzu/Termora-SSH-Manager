import json
import time
from pathlib import Path

import pytest

from fake_termora import FakeTermora
from conftest import PLUGIN_DIR


def make_plugin(granted=None):
    return FakeTermora(PLUGIN_DIR, granted=granted).activate()


def test_manifest_and_activation():
    manifest = json.loads((PLUGIN_DIR / "termora-plugin.json").read_text(encoding="utf-8"))
    assert manifest["api_version"] == 1
    assert manifest["id"] == "com.tanvir.typing_speed"
    t = make_plugin()
    assert "main" in t.panels
    assert t.find("main", "start")["label"] == "START CHALLENGE"
    assert t.warnings == []


def test_full_typing_flow_shows_result():
    t = make_plugin()
    t.click("main", "start", difficulty="easy")
    passage = t.find("main", "passage")["text"]
    assert passage
    time.sleep(0.03)
    t.click("main", "submit", typed=passage)
    assert "ACCURACY: 100.0%" in t.find("main", "metrics")["text"]
    tabs = t.find("main", "history")["tabs"]
    assert len(tabs) == 1
    assert tabs[0]["status"] == "ok"
    assert t.warnings == []


def test_enter_in_input_submits():
    t = make_plugin()
    t.click("main", "start")
    passage = t.find("main", "passage")["text"]
    t.click("main", "typed", event="submit", typed=passage)
    assert "ACCURACY: 100.0%" in t.find("main", "metrics")["text"]
    assert t.warnings == []


def test_submit_without_start_is_rejected():
    t = make_plugin()
    t.click("main", "submit", typed="hello")
    assert "No active challenge" in t.find("main", "status")["text"]
    assert t.warnings == []


def test_reset_clears_active_game():
    t = make_plugin()
    t.click("main", "start")
    t.click("main", "reset")
    assert t.find("main", "passage")["text"] == "Press START to load a passage."
    t.click("main", "submit", typed="anything")
    assert "No active challenge" in t.find("main", "status")["text"]
    assert t.warnings == []


def test_missing_sidebar_permission_does_not_crash():
    t = FakeTermora(PLUGIN_DIR, granted=[]).activate()
    assert "main" not in t.panels
    assert any(level == "warning" for level, _ in t.logs)
    assert t.warnings == []


def test_score_calculation():
    module = make_plugin()._module
    result = module.score_attempt("one two three", "one two", 30)
    assert result["wpm"] == 4.0
    assert result["accuracy"] == round(7 / 13 * 100, 1)
    assert result["correct_words"] == 2


def test_shutdown_stops_active_state():
    t = make_plugin()
    t.click("main", "start")
    t.shutdown()
    t.click("main", "submit", typed="text")
    assert "No active challenge" in t.find("main", "status")["text"]
    assert t.warnings == []
