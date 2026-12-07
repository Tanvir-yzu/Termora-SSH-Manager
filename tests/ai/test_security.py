"""Endpoint validation, TLS, redirects, timeouts, credentials and secret redaction."""
from __future__ import annotations

import logging
import socket

import keyring
import pytest

from app.ai.credentials import AICredentialManager
from app.ai.endpoint import check_resolved, parse_endpoint, parse_headers_text, validate_headers
from app.ai.errors import AIError, AIErrorKind
from app.ai.http import SecureHttpClient, _opener
from app.ai.models import AIRequest, ChatMessage, ProviderConfig
from app.ai.redaction import mask_key, redact_secrets, register_secret
from app.ai.registry import ProviderRegistry
from app.core.logging_setup import RedactingFormatter, redact
from tests.ai.conftest import make_config
from tests.ai.fake_ai_server import GOOD_KEY


def fake_resolver(addr):
    return lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, port))]


# -- endpoint rules ----------------------------------------------------------------------------------
@pytest.mark.parametrize("url", ["ftp://x.example", "file:///etc/passwd", "https://user:pw@api.example.com",
                                 "https://api.example.com/v1#frag", "https://api.example.com/v1?key=1",
                                 "https://169.254.169.254/latest", "http://[fe80::1]/", "https://exa mple.com",
                                 "", "https://", "javascript:alert(1)"])
def test_malformed_or_forbidden_urls_rejected(url):
    with pytest.raises(AIError) as e:
        parse_endpoint(url)
    assert e.value.kind in (AIErrorKind.INVALID_ENDPOINT, AIErrorKind.INVALID_CONFIG)


def test_https_required_for_remote_http_allowed_for_loopback():
    ep = parse_endpoint("http://api.example.com/v1")
    with pytest.raises(AIError, match="https"):
        check_resolved(ep, False, fake_resolver("93.184.216.34"))
    assert check_resolved(parse_endpoint("https://api.example.com/v1"), False, fake_resolver("93.184.216.34"))
    assert check_resolved(parse_endpoint("http://localhost:11434"), False, fake_resolver("127.0.0.1"))
    assert parse_endpoint("http://127.0.0.1:11434").is_loopback and parse_endpoint("http://[::1]:8080").is_loopback


def test_private_network_needs_explicit_opt_in_and_metadata_never():
    ep = parse_endpoint("http://ollama.lan:11434")
    with pytest.raises(AIError, match="private network"):
        check_resolved(ep, False, fake_resolver("192.168.1.20"))
    assert check_resolved(ep, True, fake_resolver("192.168.1.20")) == ["192.168.1.20"]
    with pytest.raises(AIError, match="metadata"):
        check_resolved(parse_endpoint("https://innocent.example.com"), True, fake_resolver("169.254.169.254"))


def test_dns_rebinding_to_internal_address_is_refused():
    with pytest.raises(AIError):
        check_resolved(parse_endpoint("https://api.example.com"), False, fake_resolver("10.0.0.5"))


def test_header_validation_blocks_injection():
    assert validate_headers({"X-Org": "a b"}) == {"X-Org": "a b"}
    for bad in ({"X-Evil": "a\r\nHost: other"}, {"Bad Name": "x"}, {"Host": "evil"}, {"Content-Length": "1"},
                {"X-A": "v\x00"}):
        with pytest.raises(AIError):
            validate_headers(bad)
    assert parse_headers_text("# comment\nX-One: 1\n\nX-Two: two words") == {"X-One": "1", "X-Two": "two words"}
    with pytest.raises(AIError):
        parse_headers_text("no colon here")


# -- transport -----------------------------------------------------------------------------------------
def test_tls_verification_cannot_be_disabled():
    import urllib.request
    opener = _opener(False)
    https = next(h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler))
    ctx = https._context
    import ssl
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_redirects_are_refused(server):
    client = SecureHttpClient(server.base + "/redirect")
    with pytest.raises(AIError) as e:
        client.request_json("GET", "/x")
    assert e.value.kind == AIErrorKind.INVALID_ENDPOINT and "redirect" in e.value.user_message


def test_timeout_and_network_errors(server):
    a = ProviderRegistry().create(make_config(server, "openai", model="slow", timeout=1), GOOD_KEY)
    with pytest.raises(AIError) as e:
        a.generate(AIRequest([ChatMessage("user", "x")]))
    assert e.value.kind == AIErrorKind.TIMEOUT and e.value.retryable
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()   # nothing listens there now
    dead = ProviderRegistry().create(ProviderConfig("dead", "openai", model_id="m", base_url=f"http://127.0.0.1:{port}/v1"),
                                     GOOD_KEY)
    res = dead.test_connection()
    assert res.status == AIErrorKind.NETWORK and res.label == "Network Error"


def test_rate_limit_is_classified(server):
    res = ProviderRegistry().create(make_config(server, "anthropic", model="rate-limited"), GOOD_KEY).test_connection()
    assert res.status == AIErrorKind.RATE_LIMITED and res.label == "Rate Limited"


# -- credentials ---------------------------------------------------------------------------------------
def test_credential_lifecycle(memory_keyring):
    cm = AICredentialManager("OSM-AI-Test")
    ref = "ai-provider:abc"
    assert cm.get(ref) is None and not cm.exists(ref)
    cm.save(ref, "sk-test-first-key-123456")
    assert cm.get(ref) == "sk-test-first-key-123456" and cm.exists(ref)
    cm.rotate(ref, "sk-test-second-key-654321")
    assert cm.get(ref) == "sk-test-second-key-654321"
    cm.delete(ref)
    cm.delete(ref)              # idempotent
    assert cm.get(ref) is None
    with pytest.raises(AIError):
        cm.save(ref, "")
    with pytest.raises(AIError):
        cm.save(ref, "line1\nline2")
    cm.save_headers("ai-headers:abc", {"Authorization": "Bearer tok-123456789", "X-Org": "x"})
    assert cm.get_headers("ai-headers:abc")["X-Org"] == "x"
    assert redact_secrets("sent tok-123456789") == "sent [REDACTED]"
    assert "X-Org" in redact_secrets("X-Org x") and redact_secrets("value x") == "value x"   # non-secret header kept


def test_insecure_keyring_backend_is_refused():
    from keyring.backends import fail
    previous = keyring.get_keyring()
    keyring.set_keyring(fail.Keyring())
    try:
        with pytest.raises(AIError) as e:
            AICredentialManager("OSM-AI-Test").save("ai-provider:x", "sk-test-xyz-123456")
        assert e.value.kind == AIErrorKind.CREDENTIAL and "not saved" in e.value.user_message
    finally:
        keyring.set_keyring(previous)


# -- redaction -----------------------------------------------------------------------------------------
def test_secret_redaction_everywhere(caplog):
    key = "sk-test-SUPER-SECRET-value-999"
    register_secret(key)
    for text in (f"key={key}", f"Authorization: Bearer {key}", f"failed for {key}", f"x-api-key: {key}",
                 "AIzaSyD0123456789012345678901234567890", "sk-ant-api03-abcdefghijklmnopqrstuvwxyz"):
        out = redact(text)
        assert key not in out and "0123456789012345678901234567890" not in out and "abcdefghijklmnop" not in out
    # tracebacks (exc_text) are redacted by the formatter too
    fmt = RedactingFormatter("%(message)s")
    try:
        raise RuntimeError(f"boom {key}")
    except RuntimeError:
        rec = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", None, __import__("sys").exc_info())
    assert key not in fmt.format(rec)
    err = AIError(f"Provider said: invalid key {key}", AIErrorKind.AUTH)
    assert key not in err.user_message
    assert mask_key(key) == "••••••••-999" and mask_key("short") == "••••••••"
