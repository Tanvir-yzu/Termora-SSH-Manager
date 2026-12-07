"""Every provider adapter against the local fake API server (real HTTP, no real accounts)."""
from __future__ import annotations

import pytest

from app.ai.errors import AIErrorKind
from app.ai.models import AIRequest, ChatMessage
from app.ai.registry import ProviderRegistry
from tests.ai.conftest import ALL_TYPES, key_for, make_config
from tests.ai.fake_ai_server import GOOD_KEY

REQ = AIRequest([ChatMessage("system", "Be brief."), ChatMessage("user", "Hi"),
                 ChatMessage("assistant", "Hello"), ChatMessage("user", "Again")])
REG = ProviderRegistry()


def adapter(server, ptype, key="default", **kw):
    return REG.create(make_config(server, ptype, **kw), key_for(ptype) if key == "default" else key)


@pytest.mark.parametrize("ptype", ALL_TYPES)
def test_generate_stream_models_and_test(server, ptype):
    a = adapter(server, ptype)
    a.validate_config()
    r = a.generate(REQ)
    assert r.text.startswith("Hello from") and r.provider_type == ptype
    assert r.usage.input_tokens and r.usage.output_tokens and r.usage.total_tokens == \
        r.usage.input_tokens + r.usage.output_tokens
    events = list(a.stream(REQ))
    assert len([e for e in events if e.text]) >= 3, "streamed in several chunks"
    assert "".join(e.text for e in events).startswith("Hello from")
    assert events[-1].done
    models = [m.id for m in a.list_models()]
    assert models and all(m for m in models)
    res = a.test_connection()
    assert res.ok and res.status == "connected" and res.latency_ms is not None and res.summary


@pytest.mark.parametrize("ptype", [t for t in ALL_TYPES if t != "ollama"])
def test_invalid_api_key(server, ptype):
    a = adapter(server, ptype, key="sk-test-WRONG-key-000000000000" if ptype != "gemini" else "AIzaWRONGWRONGWRONGWRONGWRONGWRONGWRONG")
    res = a.test_connection()
    assert not res.ok and res.status == AIErrorKind.AUTH and res.label == "Authentication Failed"
    assert "WRONG" not in res.message            # never echo the key


@pytest.mark.parametrize("ptype", ALL_TYPES)
def test_invalid_model(server, ptype):
    res = adapter(server, ptype, model="no-such-model").test_connection()
    assert not res.ok and res.status == AIErrorKind.INVALID_MODEL, res.message


def test_missing_key_is_reported_before_any_request(server):
    res = adapter(server, "openai", key=None).test_connection()
    assert res.status == AIErrorKind.CREDENTIAL


def test_wrong_base_path_is_invalid_endpoint(server):
    a = REG.create(make_config(server, "openai"), GOOD_KEY)
    a.config.base_url = server.base + "/nope"
    assert a.test_connection().status in (AIErrorKind.INVALID_ENDPOINT, AIErrorKind.INVALID_MODEL)


def test_request_shapes(server):
    adapter(server, "openai").generate(REQ)
    body = server.last()["body"]
    assert "max_completion_tokens" in body and "max_tokens" not in body
    adapter(server, "deepseek").generate(REQ)
    assert "max_tokens" in server.last()["body"]
    adapter(server, "anthropic").generate(REQ)
    last = server.last()
    assert last["body"]["system"] == "Be brief." and [m["role"] for m in last["body"]["messages"]] == \
        ["user", "assistant", "user"]
    assert last["headers"]["anthropic-version"] == "2023-06-01" and "authorization" not in last["headers"]
    adapter(server, "gemini").generate(REQ)
    last = server.last()
    assert "key=" not in last["path"] and last["body"]["systemInstruction"]["parts"][0]["text"] == "Be brief."
    assert [c["role"] for c in last["body"]["contents"]] == ["user", "model", "user"]
    adapter(server, "ollama").generate(REQ)
    last = server.last()
    assert "authorization" not in last["headers"] and last["body"]["options"]["num_predict"]


def test_openrouter_reports_cost_and_prices(server):
    a = adapter(server, "openrouter")
    assert a.generate(REQ).usage.reported_cost == pytest.approx(0.000123)
    m = {x.id: x for x in a.list_models()}["good-model"]
    assert m.input_price_per_mtok == pytest.approx(1.0) and m.output_price_per_mtok == pytest.approx(2.0)


def test_custom_headers_and_stream_without_usage(server):
    a = REG.create(make_config(server, "custom"), GOOD_KEY, {"X-Org-Id": "org-42"})
    events = list(a.stream(REQ))
    assert server.last()["headers"]["x-org-id"] == "org-42"
    assert "stream_options" not in server.last()["body"]           # unknown servers may reject it
    assert not events[-1].usage.available                          # unavailable, not invented


def test_ollama_reports_missing_model_with_pull_hint(server):
    res = adapter(server, "ollama", model="mistral").test_connection()
    assert res.status == AIErrorKind.INVALID_MODEL and "ollama pull mistral" in res.message


def test_gemini_discovery_filters_non_chat_models(server):
    ids = [m.id for m in adapter(server, "gemini").list_models()]
    assert "embedder" not in ids and "good-model" in ids
