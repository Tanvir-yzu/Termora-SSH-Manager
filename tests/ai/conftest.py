"""Shared fixtures for AI tests. No real provider account or API key is ever used."""
from __future__ import annotations

import pytest

from app.ai.credentials import AICredentialManager
from app.ai.manager import ProviderManager
from app.ai.models import ProviderConfig
from app.ai.repository import AIProviderRepository
from app.ai.service import AIService, ServiceOptions
from app.database.db import Database
from tests.ai.fake_ai_server import GEMINI_KEY, GOOD_KEY, FakeAIServer


@pytest.fixture(scope="module")
def server():
    s = FakeAIServer().start()
    yield s
    s.stop()


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "ai.db")
    yield d
    d.close()


@pytest.fixture
def stack(db, memory_keyring):
    """(repo, credentials, manager, service with mutable options)."""
    repo = AIProviderRepository(db)
    creds = AICredentialManager("OpenSSHManager-AI-Test")
    manager = ProviderManager(repo, creds)
    opts = ServiceOptions(retries=2, fallback_enabled=False)
    service = AIService(manager, repo, lambda: opts)
    service._sleep = lambda token, seconds: token.event.wait(min(seconds, 0.01))   # fast backoff in tests
    return repo, creds, manager, service, opts


def base_url(server, ptype: str) -> str:
    return {"openai": server.base + "/v1", "deepseek": server.base + "/deepseek", "openrouter": server.base + "/or",
            "custom": server.base + "/v1", "anthropic": server.base, "gemini": server.base + "/v1beta",
            "ollama": server.base}[ptype]


def key_for(ptype: str) -> str | None:
    return {"gemini": GEMINI_KEY, "ollama": None}.get(ptype, GOOD_KEY)


def model_for(ptype: str, model: str = "good-model") -> str:
    if ptype == "ollama" and model == "good-model":
        return "llama3.2"
    return model


def make_config(server, ptype: str, name: str | None = None, model: str = "good-model", **kw) -> ProviderConfig:
    return ProviderConfig(name or f"{ptype}-cfg", ptype, model_id=model_for(ptype, model),
                          base_url=base_url(server, ptype), timeout=kw.pop("timeout", 10), **kw)


ALL_TYPES = ["openai", "anthropic", "gemini", "deepseek", "openrouter", "ollama", "custom"]
