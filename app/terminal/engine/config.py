"""Terminal engine settings: load, validate and save through the existing settings store.

Stored as flat keys in the ``settings`` table (the same JSON key/value store every other setting
uses), so nothing else in the database is touched and older installs simply get the defaults::

    terminal_engine           "auto" | "python" | "rust"
    terminal_engine_fallback  bool   use the Python engine if the Rust engine cannot start a session
    terminal_rust_enabled     bool   master switch; False hides Rust from Auto mode as well
    terminal_default_profile  str    the default shell (existing key, shared with the rest of the app)
    terminal_native_ssh       bool   experimental: SSH panes on the Rust engine use the native client

Invalid or corrupted values (wrong type, unknown engine name) are replaced by the defaults and
logged; they are never allowed to break terminal start-up. No secrets are stored here.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

ENGINE_AUTO = "auto"
ENGINE_PYTHON = "python"
ENGINE_RUST = "rust"
ENGINES = (ENGINE_AUTO, ENGINE_PYTHON, ENGINE_RUST)
FALLBACK_ENGINE = ENGINE_PYTHON      # the only fallback there is: the existing, always-present engine

KEY_ENGINE = "terminal_engine"
KEY_FALLBACK = "terminal_engine_fallback"
KEY_RUST_ENABLED = "terminal_rust_enabled"
KEY_DEFAULT_SHELL = "terminal_default_profile"
KEY_NATIVE_SSH = "terminal_native_ssh"

DEFAULTS: dict[str, Any] = {
    KEY_ENGINE: ENGINE_AUTO,
    KEY_FALLBACK: True,
    KEY_RUST_ENABLED: True,
    KEY_NATIVE_SSH: False,
}


@dataclass(frozen=True)
class TerminalEngineConfig:
    engine: str = ENGINE_AUTO
    fallback_enabled: bool = True
    rust_engine_enabled: bool = True
    default_shell: str = "powershell"
    native_ssh: bool = False

    @property
    def fallback_engine(self) -> str:
        return FALLBACK_ENGINE

    def as_dict(self) -> dict[str, Any]:
        return {"terminal": {"engine": self.engine, "default_shell": self.default_shell,
                             "fallback_enabled": self.fallback_enabled, "fallback_engine": FALLBACK_ENGINE,
                             "rust_engine_enabled": self.rust_engine_enabled, "native_ssh": self.native_ssh}}


def _as_bool(value: Any, default: bool, key: str) -> tuple[bool, bool]:
    """(value, was_valid). Accepts real booleans and the 0/1 ints older JSON writers produced."""
    if isinstance(value, bool):
        return value, True
    if isinstance(value, int) and value in (0, 1):
        return bool(value), True
    log.warning("Invalid value for %s (%r); using %r", key, value, default)
    return default, False


def validate(raw: dict[str, Any]) -> tuple[TerminalEngineConfig, list[str]]:
    """Build a config from raw stored values. Returns the config and the keys that had to be reset."""
    bad: list[str] = []
    engine = raw.get(KEY_ENGINE, DEFAULTS[KEY_ENGINE])
    if not isinstance(engine, str) or engine.strip().lower() not in ENGINES:
        log.warning("Invalid terminal engine %r; using %r", engine, ENGINE_AUTO)
        engine = ENGINE_AUTO
        bad.append(KEY_ENGINE)
    else:
        engine = engine.strip().lower()
    fallback, ok = _as_bool(raw.get(KEY_FALLBACK, DEFAULTS[KEY_FALLBACK]), True, KEY_FALLBACK)
    if not ok:
        bad.append(KEY_FALLBACK)
    rust_on, ok = _as_bool(raw.get(KEY_RUST_ENABLED, DEFAULTS[KEY_RUST_ENABLED]), True, KEY_RUST_ENABLED)
    if not ok:
        bad.append(KEY_RUST_ENABLED)
    native, ok = _as_bool(raw.get(KEY_NATIVE_SSH, DEFAULTS[KEY_NATIVE_SSH]), False, KEY_NATIVE_SSH)
    if not ok:
        bad.append(KEY_NATIVE_SSH)
    shell = raw.get(KEY_DEFAULT_SHELL)
    if not isinstance(shell, str) or not shell:
        shell = "powershell"
    return TerminalEngineConfig(engine, fallback, rust_on, shell, native), bad


def load(settings) -> TerminalEngineConfig:
    """Read and validate; corrupted keys are rewritten with their defaults so the problem is logged once."""
    raw = {k: settings.get(k) for k in (KEY_ENGINE, KEY_FALLBACK, KEY_RUST_ENABLED, KEY_DEFAULT_SHELL, KEY_NATIVE_SSH)}
    cfg, bad = validate(raw)
    for key in bad:
        try:
            settings.set(key, DEFAULTS[key])
        except Exception as e:  # noqa: BLE001 - a read-only database must not break terminals
            log.debug("Could not repair setting %s: %s", key, e)
    return cfg


def save(settings, cfg: TerminalEngineConfig) -> None:
    """Persist only the engine keys (never touches unrelated settings)."""
    checked, bad = validate({KEY_ENGINE: cfg.engine, KEY_FALLBACK: cfg.fallback_enabled,
                             KEY_RUST_ENABLED: cfg.rust_engine_enabled, KEY_DEFAULT_SHELL: cfg.default_shell,
                             KEY_NATIVE_SSH: cfg.native_ssh})
    if bad:
        raise ValueError(f"invalid terminal engine settings: {', '.join(bad)}")
    settings.set(KEY_ENGINE, checked.engine)
    settings.set(KEY_FALLBACK, checked.fallback_enabled)
    settings.set(KEY_RUST_ENABLED, checked.rust_engine_enabled)
    settings.set(KEY_DEFAULT_SHELL, checked.default_shell)
    settings.set(KEY_NATIVE_SSH, checked.native_ssh)
