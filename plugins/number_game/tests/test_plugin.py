import json
import random
from pathlib import Path

from fake_termora import FakeTermora

PLUGIN_DIR = Path(__file__).resolve().parents[1]


def activate_game(monkeypatch, granted=None, settings=None):
    random.seed(7)
    t = FakeTermora(PLUGIN_DIR, granted=granted, settings=settings)
    t.activate()
    return t


def test_manifest_and_activation(monkeypatch):
    manifest = json.loads((PLUGIN_DIR / "termora-plugin.json").read_text(encoding="utf-8"))
    assert manifest["api_version"] == 1
    assert manifest["id"] == "com.tanvir.number_game"
    t = activate_game(monkeypatch)
    assert t.find("game", "guess_btn").props["label"] == "Guess"
    assert t.warnings == []


def test_guess_flow_and_win(monkeypatch):
    t = activate_game(monkeypatch)
    # The activated instance is retained by the registered callback closure.
    callback = t.panel_obj.handlers[("guess_btn", "click")]
    game = callback.__closure__[0].cell_contents
    secret = game.secret
    t.click("game", "guess_btn", guess=str(secret - 1 if secret > 1 else secret + 1))
    t.click("game", "guess_btn", guess=str(secret))
    status = t.find("game", "status").props
    assert status["level"] == "success"
    assert "Correct" in status["text"]
    assert t.find("game", "score").props["text"].startswith("Attempts:")
    assert t.warnings == []


def test_invalid_input_is_rejected(monkeypatch):
    t = activate_game(monkeypatch)
    t.click("game", "guess_btn", guess="not-a-number")
    assert "valid whole number" in t.find("game", "status").props["text"]
    assert t.warnings == []


def test_out_of_range_is_rejected(monkeypatch):
    t = activate_game(monkeypatch)
    t.click("game", "guess_btn", guess="101")
    assert "from 1 to 100" in t.find("game", "status").props["text"]
    assert t.warnings == []


def test_new_game_resets_attempts(monkeypatch):
    t = activate_game(monkeypatch)
    t.click("game", "guess_btn", guess="1")
    t.click("game", "new_game")
    assert t.find("game", "score").props["text"] == "Attempts: 0"
    assert "New game started" in t.find("game", "status").props["text"]
    assert t.warnings == []


def test_missing_sidebar_permission_does_not_crash(monkeypatch):
    t = FakeTermora(PLUGIN_DIR, granted=[])
    t.activate()
    assert any("register_sidebar" in msg for _, msg in t.logs)
    assert t.warnings == []


def test_custom_maximum_setting(monkeypatch):
    t = activate_game(monkeypatch, settings={"max_number": 25})
    callback = t.panel_obj.handlers[("guess_btn", "click")]
    game = callback.__closure__[0].cell_contents
    assert game.maximum == 25
    assert t.warnings == []
