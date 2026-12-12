"""Catalog signature interface (L9). The ed25519 check itself is a TODO stub that must never report "valid"."""
from __future__ import annotations

import base64

import pytest

from app.services.plugin_store import signature as sg
from app.services.plugin_store.errors import InvalidDataError
from app.services.plugin_store.registry_config import CATALOG_SIGNING_PUBLIC_KEY
from app.services.plugin_store.signature import SignatureStatus, check_catalog_signature
from tests.plugin_store.conftest import make_entry
from tests.plugin_store.test_github import catalog_client, db  # noqa: F401 - fixtures

KEY = base64.b64encode(b"k" * 32).decode()
SIG = base64.b64encode(b"s" * 64)
DATA = b'{"schema_version": 1}'


def test_no_key_configured_means_unchecked():
    assert CATALOG_SIGNING_PUBLIC_KEY == "", "update these tests when a real signing key is configured"
    assert check_catalog_signature(DATA, None, "") is SignatureStatus.UNCHECKED
    assert check_catalog_signature(DATA, SIG, "") is SignatureStatus.UNCHECKED
    assert SignatureStatus.UNCHECKED.accepted


def test_stub_never_reports_a_valid_signature():
    with pytest.raises(sg.SignatureUnavailable, match="TODO"):
        sg.ed25519_verify(b"k" * 32, b"s" * 64, DATA)
    status = check_catalog_signature(DATA, SIG, KEY)
    assert status is SignatureStatus.UNAVAILABLE and not status.accepted


@pytest.mark.parametrize("sig,key,expected", [
    (None, KEY, SignatureStatus.MISSING),
    (b"not base64 !!", KEY, SignatureStatus.INVALID),
    (base64.b64encode(b"short"), KEY, SignatureStatus.INVALID),
    (b"A" * 5000, KEY, SignatureStatus.INVALID),
    (SIG, "bad key", SignatureStatus.INVALID),
    (SIG, base64.b64encode(b"k" * 31).decode(), SignatureStatus.INVALID),
])
def test_missing_or_malformed_signatures_are_refused(sig, key, expected):
    status = check_catalog_signature(DATA, sig, key)
    assert status is expected and not status.accepted


def test_verifier_result_is_respected(monkeypatch):
    seen = []
    monkeypatch.setattr(sg, "ed25519_verify", lambda k, s, d: seen.append((k, s, d)) or True)
    assert check_catalog_signature(DATA, SIG, KEY) is SignatureStatus.VALID
    assert seen == [(b"k" * 32, b"s" * 64, DATA)]
    monkeypatch.setattr(sg, "ed25519_verify", lambda k, s, d: False)
    assert check_catalog_signature(DATA, SIG, KEY) is SignatureStatus.INVALID


def test_catalog_without_key_is_used_and_marked_unchecked(fake_github, catalog_client):  # noqa: F811
    cc, source, _repo = catalog_client
    fake_github.catalog["plugins"] = [make_entry()]
    r = cc.fetch(source)
    assert r.signature == "unchecked" and [e.id for e in r.catalog.entries] == ["com.termora.sample"]


def test_with_a_key_an_unsigned_catalog_is_refused_and_the_cache_kept(fake_github, catalog_client):  # noqa: F811
    cc, source, repo = catalog_client
    fake_github.catalog["plugins"] = [make_entry()]
    cc.fetch(source)                                         # cached while no key was configured
    cc.signing_key = KEY
    fake_github.catalog["plugins"].append(make_entry("com.termora.other"))
    r = cc.fetch(repo.source(source.id), force=True)
    assert r.offline and r.via == "cache" and "not signed" in r.error
    assert [e.id for e in r.catalog.entries] == ["com.termora.sample"], "the unsigned new catalog was not used"


def test_with_a_key_and_no_cache_the_store_reports_the_error(fake_github, catalog_client):  # noqa: F811
    cc, source, _repo = catalog_client
    cc.signing_key = KEY
    fake_github.catalog["plugins"] = [make_entry()]
    with pytest.raises(InvalidDataError, match="not signed"):
        cc.fetch(source)
