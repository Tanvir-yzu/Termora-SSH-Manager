"""Hybrid terminal engines: the existing Python engine and the optional native Rust engine.

See docs/HYBRID_ARCHITECTURE.md. Public entry point: :class:`TerminalEngineManager`.
"""
from app.terminal.engine.config import (
    ENGINE_AUTO,
    ENGINE_PYTHON,
    ENGINE_RUST,
    TerminalEngineConfig,
)
from app.terminal.engine.engine_interface import (
    BackendSession,
    EngineHealth,
    TerminalBackend,
)

__all__ = ["ENGINE_AUTO", "ENGINE_PYTHON", "ENGINE_RUST", "BackendSession", "EngineHealth", "TerminalBackend",
           "TerminalEngineConfig"]
