"""Unified AI service: retries, fallback, cancellation, streaming, concurrency, switching, usage."""
from __future__ import annotations

import threading

import pytest

from app.ai.errors import AIError, AIErrorKind
from app.ai.http import CancelToken
from app.ai.models import AIRequest, ChatMessage
from tests.ai.conftest import make_config
from tests.ai.fake_ai_server import GOOD_KEY

REQ = AIRequest([ChatMessage("user", "PRIVATE-PROMPT-TEXT please")], task="chat")


def save(manager, server, ptype, name, model="good-model", **kw):
    return manager.save(make_config(server, ptype, name=name, model=model, **kw),
                        api_key=None if ptype == "ollama" else (kw.pop("key", None) or GOOD_KEY) if ptype != "gemini"
                        else __import__("tests.ai.fake_ai_server", fromlist=["GEMINI_KEY"]).GEMINI_KEY)


def test_streaming_delivers_chunks_and_records_usage(stack, server):
    repo, _, manager, service, _ = stack
    save(manager, server, "openai", "A")
    chunks = []
    resp = service.execute(REQ, stream=True, on_chunk=chunks.append)
    assert len(chunks) >= 3 and "".join(chunks) == resp.text == "Hello from the fake provider."
    row = repo.recent_requests()[0]
    assert row["status"] == "ok" and row["input_tokens"] == 12 and row["output_tokens"] == 7
    assert row["task"] == "chat" and row["config_name"] == "A"
    dump = "\n".join(repo.db._conn.iterdump())
    assert "PRIVATE-PROMPT-TEXT" not in dump and "Hello from the fake" not in dump, "no prompt/response stored"


def test_temporary_failure_is_retried(stack, server):
    repo, _, manager, service, _ = stack
    save(manager, server, "anthropic", "Claude", model="flaky")
    notices = []
    resp = service.execute(REQ, stream=False, on_notice=notices.append)
    assert resp.text == "Hello from Claude." and notices and "retrying" in notices[0]
    assert repo.recent_requests()[0]["attempts"] == 2


def test_rate_limit_retries_then_fails(stack, server):
    repo, _, manager, service, opts = stack
    opts.retries = 2
    save(manager, server, "openai", "A", model="rate-limited")
    with pytest.raises(AIError) as e:
        service.execute(REQ, stream=False)
    assert e.value.kind == AIErrorKind.RATE_LIMITED
    assert repo.recent_requests()[0]["attempts"] == 3


@pytest.mark.parametrize("model,kind", [("no-such-model", AIErrorKind.INVALID_MODEL)])
def test_permanent_errors_are_not_retried(stack, server, model, kind):
    repo, _, manager, service, _ = stack
    save(manager, server, "openai", "A", model=model)
    with pytest.raises(AIError) as e:
        service.execute(REQ, stream=False)
    assert e.value.kind == kind and repo.recent_requests()[0]["attempts"] == 1


def test_auth_errors_are_not_retried_and_never_fall_back(stack, server):
    repo, _, manager, service, opts = stack
    opts.fallback_enabled = True
    a = manager.save(make_config(server, "openai", name="Bad"), api_key="sk-test-WRONG-0000000000000")
    b = save(manager, server, "anthropic", "Good")
    repo.set_default(a.id)
    repo.set_fallback(b.id)
    with pytest.raises(AIError) as e:
        service.execute(REQ, stream=False)
    assert e.value.kind == AIErrorKind.AUTH
    rows = repo.recent_requests()
    assert len(rows) == 1 and rows[0]["attempts"] == 1


def test_fallback_is_explicit_and_announced(stack, server):
    repo, _, manager, service, opts = stack
    primary = save(manager, server, "openai", "Primary", model="rate-limited")
    backup = save(manager, server, "anthropic", "Backup")
    repo.set_default(primary.id)
    repo.set_fallback(backup.id)
    opts.retries = 0
    with pytest.raises(AIError):                       # fallback configured but not enabled → no switch
        service.execute(REQ, stream=False)
    opts.fallback_enabled = True
    notices = []
    resp = service.execute(REQ, stream=True, on_notice=notices.append)
    assert resp.config_name == "Backup" and resp.fallback_from == "Primary"
    assert any("fallback" in n.lower() and "Backup" in n for n in notices)
    rows = repo.recent_requests()
    assert rows[0]["config_name"] == "Backup" and rows[0]["fallback_from"] == "Primary"
    assert rows[1]["config_name"] == "Primary" and rows[1]["status"] == "error"


def test_cancellation_mid_stream_stops_output(stack, server):
    repo, _, manager, service, _ = stack
    save(manager, server, "openai", "A", model="drip")
    token = CancelToken()
    chunks = []

    def on_chunk(t):
        chunks.append(t)
        if len(chunks) == 3:
            token.cancel()
    with pytest.raises(AIError) as e:
        service.execute(REQ, stream=True, on_chunk=on_chunk, token=token)
    assert e.value.kind == AIErrorKind.CANCELLED and len(chunks) == 3, "no chunks after cancel"
    assert repo.recent_requests()[0]["error_kind"] == AIErrorKind.CANCELLED


@pytest.mark.parametrize("ptype", ["anthropic", "gemini", "ollama"])
def test_cancellation_while_waiting(stack, server, ptype):
    _, _, manager, service, _ = stack
    save(manager, server, ptype, "S", model="slow")
    token = CancelToken()
    threading.Timer(0.3, token.cancel).start()
    with pytest.raises(AIError) as e:
        service.execute(REQ, stream=True, token=token)
    assert e.value.kind == AIErrorKind.CANCELLED


def test_switching_default_provider_without_restart(stack, server):
    repo, _, manager, service, _ = stack
    a = save(manager, server, "openai", "OpenAI")
    b = save(manager, server, "gemini", "Gemini")
    assert service.execute(REQ).config_name == "OpenAI"
    repo.set_default(b.id)
    assert service.execute(REQ).text == "Hello from Gemini."
    assert service.execute(REQ, config_id=a.id).config_name == "OpenAI"     # explicit override per request


def test_cost_estimates_vs_reported(stack, server):
    repo, _, manager, service, _ = stack
    priced = save(manager, server, "openai", "Priced", input_price_per_mtok=1.0, output_price_per_mtok=2.0)
    unpriced = save(manager, server, "deepseek", "Unpriced")
    router = save(manager, server, "openrouter", "Router")
    service.execute(REQ, config_id=priced.id, stream=False)
    service.execute(REQ, config_id=unpriced.id, stream=False)
    service.execute(REQ, config_id=router.id, stream=False)
    by = {r["config_name"]: r for r in repo.usage_summary(None)}
    assert by["Priced"]["estimated_cost"] == pytest.approx((12 * 1 + 7 * 2) / 1e6)
    assert by["Priced"]["reported_cost"] is None
    assert by["Unpriced"]["estimated_cost"] is None, "no price → no invented cost"
    assert by["Router"]["reported_cost"] == pytest.approx(0.000123)


def test_concurrent_requests_via_qt_service(qtbot, stack, server):
    repo, _, manager, service, _ = stack
    save(manager, server, "openai", "A")
    done, chunks = [], []
    handles = [service.submit([ChatMessage("user", f"q{i}")], on_chunk=chunks.append, on_done=done.append)
               for i in range(6)]
    qtbot.waitUntil(lambda: len(done) == 6, timeout=15000)
    assert all(r.text == "Hello from the fake provider." for r in done)
    assert service.active_requests() == 0 and all(not h.active for h in handles)
    assert len({r.request_id for r in done}) == 6


def test_cancel_via_handle_suppresses_callbacks(qtbot, stack, server):
    _, _, manager, service, _ = stack
    save(manager, server, "openai", "A", model="drip")
    got_done, got_err, chunks = [], [], []
    h = service.submit([ChatMessage("user", "x")], on_chunk=chunks.append, on_done=got_done.append,
                       on_error=got_err.append)
    qtbot.waitUntil(lambda: len(chunks) >= 2, timeout=10000)
    h.cancel()
    n = len(chunks)
    qtbot.wait(800)
    assert not got_done and not got_err and len(chunks) <= n + 1
    assert service.active_requests() == 0


def test_disabled_provider_is_not_used(stack, server):
    repo, _, manager, service, _ = stack
    a = save(manager, server, "openai", "A")
    repo.set_enabled(a.id, False)
    with pytest.raises(AIError, match="disabled"):
        service.execute(REQ)
