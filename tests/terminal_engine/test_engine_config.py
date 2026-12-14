"""Terminal engine settings: defaults, validation, repair of corrupted values, isolation."""
from __future__ import annotations

import pytest

from app.terminal.engine import config as cfgmod
from app.terminal.engine.config import TerminalEngineConfig


class FakeSettings(dict):
    def get(self, key, default=None):  # noqa: D401 - dict.get signature
        return super().get(key, default)

    def set(self, key, value):
        self[key] = value


def test_defaults_when_nothing_is_stored():
    cfg = cfgmod.load(FakeSettings())
    assert (cfg.engine, cfg.fallback_enabled, cfg.rust_engine_enabled) == ("auto", True, True)
    assert cfg.fallback_engine == "python"
    assert cfg.as_dict()["terminal"]["engine"] == "auto"


def test_repository_defaults_match(tmp_path):
    from app.database.db import Database
    from app.repositories.repositories import SettingsRepository

    repo = SettingsRepository(Database(tmp_path / "s.db"))
    cfg = cfgmod.load(repo)
    assert cfg == TerminalEngineConfig("auto", True, True, repo.get("terminal_default_profile"))


@pytest.mark.parametrize("value", [5, None, "", "turbo", ["rust"], {"x": 1}])
def test_invalid_engine_is_reset_and_repaired(value):
    s = FakeSettings(terminal_engine=value)
    assert cfgmod.load(s).engine == "auto"
    assert s["terminal_engine"] == "auto"          # the corrupted value is rewritten once


def test_engine_name_is_normalised():
    assert cfgmod.load(FakeSettings(terminal_engine=" RUST ")).engine == "rust"


@pytest.mark.parametrize("value, expected", [(True, True), (False, False), (0, False), (1, True)])
def test_bool_values(value, expected):
    assert cfgmod.load(FakeSettings(terminal_engine_fallback=value)).fallback_enabled is expected


@pytest.mark.parametrize("value", ["yes", 2, None, [True]])
def test_invalid_bool_is_reset(value):
    s = FakeSettings(terminal_rust_enabled=value)
    assert cfgmod.load(s).rust_engine_enabled is True
    assert s["terminal_rust_enabled"] is True


def test_save_writes_only_engine_keys():
    s = FakeSettings(theme="light", ai_max_retries=7)
    cfgmod.save(s, TerminalEngineConfig("python", False, True, "cmd"))
    assert s == {"theme": "light", "ai_max_retries": 7, "terminal_engine": "python",
                 "terminal_engine_fallback": False, "terminal_rust_enabled": True,
                 "terminal_default_profile": "cmd"}


def test_save_rejects_invalid():
    with pytest.raises(ValueError):
        cfgmod.save(FakeSettings(), TerminalEngineConfig("fast", True, True, "cmd"))


def test_persists_across_restart(tmp_path):
    from app.database.db import Database
    from app.repositories.repositories import SettingsRepository

    db = Database(tmp_path / "p.db")
    cfgmod.save(SettingsRepository(db), TerminalEngineConfig("rust", False, True, "cmd"))
    db.close()
    again = cfgmod.load(SettingsRepository(Database(tmp_path / "p.db")))
    assert (again.engine, again.fallback_enabled, again.default_shell) == ("rust", False, "cmd")
