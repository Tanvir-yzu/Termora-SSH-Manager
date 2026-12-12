"""Opt-in checks against the real GitHub (TERMORA_NETWORK_TESTS=1). Read-only, anonymous.

* a real release asset is downloaded through the API asset endpoint and GitHub's real redirect chain
  (api.github.com → release-assets / objects.githubusercontent.com), with the production host allow-list,
  and its SHA-256 matches GitHub's own digest;
* release lookup on Termora's own repository (its installer is larger than the plugin limit → refused);
* the configured registry: if it exists, its catalog validates; if not, the error is a clean "not found".
"""
from __future__ import annotations

import hashlib
import os

import pytest

from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.errors import (
    NotFoundError,
    RateLimitedError,
    TooLargeError,
)
from app.services.plugin_store.github_client import GitHubClient
from app.services.plugin_store.registry_config import default_config
from app.services.plugin_store.release_client import ReleaseClient

pytestmark = pytest.mark.skipif(os.environ.get("TERMORA_NETWORK_TESTS") != "1",
                                reason="set TERMORA_NETWORK_TESTS=1 to run checks against github.com")


@pytest.fixture
def client():
    return GitHubClient(default_config(), timeout=30)


def _rate_limited(fn):
    try:
        return fn()
    except RateLimitedError as e:
        pytest.skip(f"GitHub rate limit: {e}")


def test_real_release_asset_download(client, tmp_path):
    reg = client.registry
    rel = _rate_limited(lambda: client.get_json(f"{reg.api_base}/repos/cli/cli/releases/latest",
                                                hosts=reg.download_hosts))
    asset = next(a for a in rel["assets"] if a["name"].endswith("checksums.txt"))
    url = reg.release_asset_url("cli", "cli", asset["id"])
    size, digest = _rate_limited(lambda: client.download(url, tmp_path / "a.txt", hosts=reg.download_hosts,
                                                         max_bytes=1024 * 1024))
    assert size == asset["size"]
    assert digest == hashlib.sha256((tmp_path / "a.txt").read_bytes()).hexdigest()
    if asset.get("digest"):
        assert asset["digest"] == f"sha256:{digest}"


def test_real_release_lookup_enforces_size_limit(client):
    entry = cs.validate_entry({
        "id": "com.termora.installer", "name": "Installer", "description": "x", "version": "1.0.0",
        "author": "Termora", "publisher": {"name": "Termora", "github": "Tanvir-yzu"},
        "repository": "https://github.com/Tanvir-yzu/Termora-SSH-Manager",
        "release": {"tag": "v001", "asset": "Termora-Setup-1.0.0.zip", "sha256": "0" * 64}, "category": "other",
        "tags": [], "icon": "", "screenshots": [], "changelog": "", "license": "MIT", "min_termora_version": "1.0.0",
        "api_version": 1, "platforms": ["windows"], "permissions": [], "hooks": [], "dependencies": [],
        "verification": "reviewed", "channel": "official"})
    rc = ReleaseClient(client, 20 * 1024 * 1024)
    from app.services.plugin_store.errors import IntegrityError
    with pytest.raises(IntegrityError, match="no asset named"):        # the release exists; no such ZIP asset
        _rate_limited(lambda: rc.resolve(entry))
    entry.asset_name = "Termora-Setup-1.0.0.exe"
    with pytest.raises(TooLargeError):
        _rate_limited(lambda: rc.resolve(entry))


def test_configured_registry(client):
    reg = client.registry
    try:
        r = _rate_limited(lambda: client.get(reg.contents_api_url, hosts=reg.catalog_hosts,
                                             accept="application/vnd.github.raw+json"))
    except NotFoundError:
        pytest.skip(f"{reg.slug} does not exist yet (see docs/PLUGIN_REGISTRY_SETUP.md)")
    cat = cs.validate_catalog(r.json(), official_owners=reg.official_owners, strict=True)
    assert cat.schema_version == 1
