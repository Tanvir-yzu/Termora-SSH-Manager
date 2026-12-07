"""Registry, configuration storage, default uniqueness, migrations and 'no plaintext secrets'."""
from __future__ import annotations

import sqlite3

import pytest

from app.ai.errors import AIError, AIErrorKind
from app.ai.manager import KEEP
from app.ai.models import AIRequest, AIResponse, ChatMessage, ProviderConfig
from app.ai.providers.base import BaseProvider, ProviderSpec
from app.ai.registry import ProviderRegistry
from app.database.db import Database
from tests.ai.conftest import make_config
from tests.ai.fake_ai_server import GOOD_KEY


class EchoProvider(BaseProvider):
    spec = ProviderSpec("echo", "Echo (test)", "http://localhost:1", requires_api_key=False)

    def generate(self, request, cancel=None):
        return AIResponse(text=request.messages[-1].content.upper(), model=self.model, provider_type="echo")


def test_registry_builtins_and_extension():
    reg = ProviderRegistry()
    assert reg.types() == ["openai", "anthropic", "gemini", "deepseek", "openrouter", "ollama", "custom"]
    with pytest.raises(AIError) as e:
        reg.adapter_class("nope")
    assert e.value.kind == AIErrorKind.INVALID_CONFIG
    reg.register(EchoProvider)
    a = reg.create(ProviderConfig("e", "echo", model_id="m"))
    assert a.generate(AIRequest([ChatMessage("user", "hi")])).text == "HI"

    class Other(EchoProvider):
        pass
    with pytest.raises(ValueError):
        reg.register(Other)   # same type id, different class


def test_new_provider_works_through_service_without_changes(stack):
    repo, creds, manager, service, _ = stack
    manager.registry.register(EchoProvider)
    manager.save(ProviderConfig("echo", "echo", model_id="m", base_url="http://localhost:1"), api_key="")
    resp = service.execute(AIRequest([ChatMessage("user", "plugin")]), stream=True)
    assert resp.text == "PLUGIN" and resp.config_name == "echo"


def test_crud_unique_names_and_validation(stack, server):
    repo, creds, manager, *_ = stack
    a = manager.save(make_config(server, "openai", name="A"), api_key=GOOD_KEY)
    assert a.id and a.is_default, "first configuration becomes the default"
    with pytest.raises(AIError, match="already exists"):
        manager.save(make_config(server, "anthropic", name="A"), api_key=GOOD_KEY)
    with pytest.raises(AIError) as e:
        manager.save(make_config(server, "openai", name="NoKey"), api_key="")
    assert e.value.kind == AIErrorKind.CREDENTIAL
    assert repo.get_by_name("NoKey") is None
    ollama = manager.save(make_config(server, "ollama", name="Local"), api_key="")   # no key needed
    assert not manager.has_key(ollama)
    a.model_id = "other-model"
    manager.save(a)                                   # KEEP key
    assert repo.get(a.id).model_id == "other-model" and manager.has_key(a)
    with pytest.raises(AIError):
        manager.save(ProviderConfig("bad", "openai", model_id="m", base_url="http://api.example.com/v1"), api_key="k")


def test_single_default_and_fallback(stack, server):
    repo, _, manager, *_ = stack
    a = manager.save(make_config(server, "openai", name="A"), api_key=GOOD_KEY)
    b = manager.save(make_config(server, "anthropic", name="B", is_default=True), api_key=GOOD_KEY)
    c = manager.save(make_config(server, "deepseek", name="C"), api_key=GOOD_KEY)
    assert repo.default().id == b.id
    repo.set_default(c.id)
    assert [x.name for x in repo.list() if x.is_default] == ["C"]
    repo.set_fallback(a.id)
    with pytest.raises(AIError):
        repo.set_fallback(c.id if False else repo.default().id)
    assert repo.fallback().id == a.id
    # the database itself refuses a second default
    with pytest.raises(sqlite3.IntegrityError):
        repo.db._conn.execute("UPDATE ai_provider_configs SET is_default = 1 WHERE id = ?", (a.id,))
    manager.delete(c.id)
    assert repo.default() is not None, "deleting the default promotes another enabled config"
    assert not manager.credentials.exists(c.credential_ref), "key removed from Credential Manager"


def test_no_plaintext_secret_in_database(stack, server, tmp_path):
    repo, _, manager, *_ = stack
    secret = "sk-test-NEVER-IN-SQLITE-777"
    manager.save(make_config(server, "custom", name="Custom"), api_key=secret,
                 headers={"Authorization": "Bearer hdr-NEVER-IN-SQLITE-888"})
    repo.db._conn.execute("PRAGMA wal_checkpoint(FULL)")
    blob = (repo.db.path.read_bytes() if hasattr(repo.db.path, "read_bytes") else b"")
    dump = "\n".join(repo.db._conn.iterdump())
    assert "NEVER-IN-SQLITE" not in dump and b"NEVER-IN-SQLITE" not in blob
    cfg = repo.get_by_name("Custom")
    assert manager.credentials.get(cfg.credential_ref) == secret
    assert manager.custom_headers(cfg) == {"Authorization": "Bearer hdr-NEVER-IN-SQLITE-888"}
    assert "NEVER" not in repr(cfg)


def test_save_is_rolled_back_when_credential_store_fails(stack, server, monkeypatch):
    repo, creds, manager, *_ = stack

    def boom(*a, **k):
        raise AIError("Windows Credential Manager is not available.", AIErrorKind.CREDENTIAL)
    monkeypatch.setattr(creds, "save", boom)
    with pytest.raises(AIError):
        manager.save(make_config(server, "openai", name="X"), api_key=GOOD_KEY)
    assert repo.count() == 0


def test_migration_v5_and_downgrade(tmp_path):
    d = Database(tmp_path / "m.db")
    try:
        tables = {r[0] for r in d.query("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"ai_provider_configs", "ai_model_cache", "ai_request_log"} <= tables
        cols = {r[1] for r in d.query("PRAGMA table_info(ai_provider_configs)")}
        assert "credential_ref" in cols and not {"api_key", "key", "secret"} & cols
        d.downgrade(4)
        assert d.schema_version() == 4
        assert not {r[0] for r in d.query("SELECT name FROM sqlite_master WHERE name LIKE 'ai_%'")}
        d.migrate()
        assert d.schema_version() >= 5
    finally:
        d.close()


def test_resolve_errors_without_or_with_disabled_config(stack, server):
    repo, _, manager, service, _ = stack
    with pytest.raises(AIError, match="No AI provider is configured"):
        manager.resolve()
    assert not service.is_configured()
    a = manager.save(make_config(server, "openai", name="A"), api_key=GOOD_KEY)
    repo.set_enabled(a.id, False)
    with pytest.raises(AIError, match="disabled"):
        manager.resolve()


def test_keep_sentinel_for_test_with_saved_key(stack, server):
    _, _, manager, *_ = stack
    a = manager.save(make_config(server, "anthropic", name="Claude"), api_key=GOOD_KEY)
    assert manager.test(a, KEEP, KEEP).ok
    assert manager.repo.get(a.id).last_connection_status == "connected"
    assert manager.repo.get(a.id).last_connected_at
