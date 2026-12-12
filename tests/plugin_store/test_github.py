"""GitHub client, catalog client and release client against a local fake GitHub."""
from __future__ import annotations

import threading

import pytest

from app.core.errors import ValidationError
from app.database.db import Database
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.cache_manager import CacheManager
from app.services.plugin_store.catalog_client import CatalogClient
from app.services.plugin_store.errors import (
    CancelledError,
    IntegrityError,
    InvalidDataError,
    NetworkError,
    NotFoundError,
    RateLimitedError,
    StoreError,
    TooLargeError,
    UnsafeUrlError,
)
from app.services.plugin_store.github_client import GitHubClient, check_url
from app.services.plugin_store.registry_config import (
    DEFAULT_CATALOG_URL,
    default_config,
    parse_registry_url,
)
from app.services.plugin_store.release_client import ReleaseClient
from app.services.plugin_store.repository import StoreRepository
from tests.plugin_store.conftest import make_entry, publish


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "s.db")
    d.migrate()
    yield d
    d.close()


@pytest.fixture
def catalog_client(db, registry, tmp_path):
    repo = StoreRepository(db)
    client = GitHubClient(registry, timeout=5, retries=1, backoff=0.01)
    cache = CacheManager(repo, tmp_path / "cache")
    source = repo.ensure_default_source("https://example/catalog")
    return CatalogClient(client, cache), source, repo


# ------------------------------------------------------------------------------------------- config
def test_default_registry_url():
    c = default_config()
    assert (c.owner, c.repo, c.ref, c.path) == ("Tanvir-yzu", "Termora-Plugin-Registry", "main",
                                                "catalog/v1/index.json")
    assert c.catalog_url == DEFAULT_CATALOG_URL
    assert c.contents_api_url == ("https://api.github.com/repos/Tanvir-yzu/Termora-Plugin-Registry/contents/"
                                  "catalog/v1/index.json?ref=main")
    assert parse_registry_url("https://github.com/me/reg/blob/dev/catalog/v1/index.json").ref == "dev"


@pytest.mark.parametrize("url", [
    "http://raw.githubusercontent.com/a/b/main/catalog/v1/index.json",          # not https
    "https://evil.example.com/a/b/main/catalog/v1/index.json",                 # not GitHub
    "https://user:pw@raw.githubusercontent.com/a/b/main/x.json",               # credentials
    "https://raw.githubusercontent.com/a/b/main/../../x.json",                 # traversal
    "https://raw.githubusercontent.com/a/b/main/catalog.txt",                  # not json
    "https://raw.githubusercontent.com/a/b/main/x.json?token=1",               # query
    "",
])
def test_registry_url_rejected(url):
    with pytest.raises(ValidationError):
        parse_registry_url(url)


def test_check_url_allow_list():
    hosts = frozenset({"api.github.com"})
    check_url("https://api.github.com/x", hosts)
    for bad in ("http://api.github.com/x", "https://api.github.com.evil.com/x", "https://a:b@api.github.com/x",
                "file:///etc/passwd"):
        with pytest.raises(UnsafeUrlError):
            check_url(bad, hosts)


# ------------------------------------------------------------------------------------------- catalog
def test_catalog_download_and_etag(fake_github, catalog_client):
    cc, source, repo = catalog_client
    fake_github.catalog["plugins"] = [make_entry()]
    r = cc.fetch(source)
    assert r.via == "api" and not r.offline and [e.id for e in r.catalog.entries] == ["com.termora.sample"]
    assert repo.cached_count(source.id) == 1
    src = repo.source(source.id)
    assert src.etag == fake_github.etag()
    r2 = cc.fetch(src)                                   # conditional request → 304 → cache
    assert r2.not_modified and [e.id for e in r2.catalog.entries] == ["com.termora.sample"]
    fake_github.catalog["plugins"].append(make_entry("com.termora.other"))
    r3 = cc.fetch(repo.source(source.id))                # changed → new etag → new content
    assert not r3.not_modified and len(r3.catalog.entries) == 2


def test_catalog_invalid_json_keeps_cache(fake_github, catalog_client):
    cc, source, repo = catalog_client
    with pytest.raises(InvalidDataError):                # nothing cached yet → error
        fake_github.mode["api"] = fake_github.mode["raw"] = "invalid"
        cc.fetch(source)
    fake_github.mode.clear()
    fake_github.catalog["plugins"] = [make_entry()]
    cc.fetch(source)
    fake_github.mode["api"] = "invalid"
    r = cc.fetch(repo.source(source.id), force=True)
    assert r.offline and "not valid JSON" in r.error
    assert [e.id for e in r.catalog.entries] == ["com.termora.sample"]
    assert repo.cached_count(source.id) == 1             # the good cache was not overwritten


def test_catalog_offline_uses_cache(fake_github, catalog_client):
    cc, source, repo = catalog_client
    fake_github.catalog["plugins"] = [make_entry()]
    cc.fetch(source)
    fake_github.mode["api"] = fake_github.mode["raw"] = "down"
    r = cc.fetch(repo.source(source.id))
    assert r.offline and r.via == "cache" and len(r.catalog.entries) == 1
    assert repo.source(source.id).last_error


def test_catalog_offline_without_cache_raises(fake_github, catalog_client):
    cc, source, _ = catalog_client
    fake_github.mode["api"] = fake_github.mode["raw"] = "down"
    with pytest.raises(NetworkError):
        cc.fetch(source)


def test_rate_limit_falls_back_to_raw(fake_github, catalog_client):
    cc, source, _ = catalog_client
    fake_github.catalog["plugins"] = [make_entry()]
    fake_github.mode["api"] = "rate"
    r = cc.fetch(source)
    assert r.via == "raw" and len(r.catalog.entries) == 1


def test_rate_limit_error(fake_github, registry):
    fake_github.mode["api"] = "rate"
    client = GitHubClient(registry, timeout=5, retries=0)
    with pytest.raises(RateLimitedError) as ei:
        client.get(registry.contents_api_url, hosts=registry.catalog_hosts)
    assert ei.value.reset_at == 1999999999


def test_server_error_retries(fake_github, registry):
    fake_github.mode["api"] = "500"
    client = GitHubClient(registry, timeout=5, retries=2, backoff=0.01)
    with pytest.raises(StoreError, match="HTTP 500"):
        client.get(registry.contents_api_url, hosts=registry.catalog_hosts)
    assert sum(1 for h in fake_github.hits if "contents" in h) == 3       # 1 + 2 retries


def test_response_size_limit(fake_github, registry):
    fake_github.catalog["plugins"] = [make_entry(f"com.termora.p{i}") for i in range(30)]
    client = GitHubClient(registry, timeout=5)
    with pytest.raises(TooLargeError):
        client.get(registry.contents_api_url, hosts=registry.catalog_hosts, max_bytes=1000)


def test_cancellation(fake_github, registry):
    ev = threading.Event()
    ev.set()
    with pytest.raises(CancelledError):
        GitHubClient(registry).get(registry.contents_api_url, hosts=registry.catalog_hosts, cancel=ev)


def test_host_not_allowed(registry):
    client = GitHubClient(registry)
    with pytest.raises(UnsafeUrlError):
        client.get("http://localhost:1/x", hosts=registry.catalog_hosts)


def test_catalog_drops_duplicates_and_invalid_entries():
    good = make_entry()
    data = {"schema_version": 1, "plugins": [good, dict(good), make_entry("com.termora.ok"),
                                             make_entry("com.termora.bad", version="1.0")]}
    cat = cs.validate_catalog(data)
    assert [e.id for e in cat.entries] == ["com.termora.ok"]
    assert any("duplicate" in p for p in cat.problems) and any("com.termora.bad" in p for p in cat.problems)
    with pytest.raises(ValidationError):
        cs.validate_catalog(data, strict=True)
    with pytest.raises(ValidationError):
        cs.validate_catalog({"schema_version": 2, "plugins": []})


@pytest.mark.parametrize("over,needle", [
    ({"permissions": ["read_servers", "fly"]}, "unknown"),
    ({"api_version": 0}, "api_version"),
    ({"repository": "https://gitlab.com/a/b"}, "GitHub repository"),
    ({"publisher": {"name": "X", "github": "someone-else"}}, "owner"),
    ({"release": {"sha256": "ABC"}}, "sha256"),
    ({"release": {"asset": "../x.zip"}}, "asset"),
    ({"hooks": ["on_command_run"]}, "read_terminal_output"),
    ({"verification": "unreviewed"}, "reviewed"),                          # official must be reviewed
    ({"channel": "marketplace"}, "channel"),
    ({"status": "gone"}, "status"),
    ({"permissions": ["access_filesystem"]}, "paths"),
    ({"platforms": ["macos"]}, "platforms"),
])
def test_entry_validation(over, needle):
    with pytest.raises(ValidationError) as ei:
        cs.validate_entry(make_entry(**over), official_owners={"Tanvir-yzu"})
    assert needle.lower() in ei.value.user_message.lower()


def test_official_requires_approved_owner():
    e = make_entry(repository="https://github.com/mallory/x", publisher={"name": "M", "github": "mallory"})
    with pytest.raises(ValidationError, match="approved publisher"):
        cs.validate_entry(e, official_owners={"Tanvir-yzu"})
    e["channel"] = "community"
    assert cs.validate_entry(e, official_owners={"Tanvir-yzu"}).channel == "community"


def test_versions_and_compatibility():
    assert cs.compare_versions("1.0.0-beta", "1.0.0") < 0
    assert cs.compare_versions("1.10.0", "1.9.9") > 0
    e = cs.validate_entry(make_entry(min_termora_version="9.0.0", platforms=["linux"]))
    probs = cs.compatibility_problems(e, "1.0.0", "windows")
    assert len(probs) == 2


# ------------------------------------------------------------------------------------------- releases
def test_release_lookup(fake_github, registry, tmp_path):
    entry, data = publish(fake_github, tmp_path)
    rc = ReleaseClient(GitHubClient(registry), max_bytes=20 * 1024 * 1024)
    a = rc.resolve(cs.validate_entry(entry))
    assert a.name == entry["release"]["asset"] and a.size == len(data)
    assert a.download_url.endswith(f"/releases/assets/{a.asset_id}")


def test_release_missing_and_mismatches(fake_github, registry, tmp_path):
    entry, _data = publish(fake_github, tmp_path)
    rc = ReleaseClient(GitHubClient(registry), max_bytes=20 * 1024 * 1024)
    with pytest.raises(NotFoundError):
        rc.resolve(cs.validate_entry({**entry, "release": {**entry["release"], "tag": "v9.9.9"}}))
    with pytest.raises(IntegrityError, match="no asset"):
        rc.resolve(cs.validate_entry({**entry, "release": {**entry["release"], "asset": "other.zip"}}))
    with pytest.raises(IntegrityError, match="different SHA-256"):
        rc.resolve(cs.validate_entry({**entry, "release": {**entry["release"], "sha256": "1" * 64}}))
    rel = fake_github.releases[("Tanvir-yzu", "sample-plugin", "v1.0.0")]
    rel["draft"] = True
    with pytest.raises(IntegrityError, match="draft"):
        rc.resolve(cs.validate_entry(entry))
    rel["draft"] = False
    with pytest.raises(TooLargeError):
        ReleaseClient(GitHubClient(registry), max_bytes=10).resolve(cs.validate_entry(entry))


def test_download_redirect_must_stay_allowed(fake_github, registry, tmp_path):
    entry, _ = publish(fake_github, tmp_path)
    client = GitHubClient(registry, retries=0)
    a = ReleaseClient(client, 20 * 1024 * 1024).resolve(cs.validate_entry(entry))
    fake_github.mode["redirect"] = "foreign"              # 302 to a host that is not on the allow-list
    with pytest.raises(UnsafeUrlError):
        client.download(a.download_url, tmp_path / "x.zip", hosts=registry.download_hosts, max_bytes=10 ** 7)
    assert not (tmp_path / "x.zip").exists()


def test_download_progress_and_digest(fake_github, registry, tmp_path):
    import hashlib
    entry, data = publish(fake_github, tmp_path)
    client = GitHubClient(registry)
    a = ReleaseClient(client, 20 * 1024 * 1024).resolve(cs.validate_entry(entry))
    seen = []
    n, digest = client.download(a.download_url, tmp_path / "x.zip", hosts=registry.download_hosts,
                                max_bytes=10 ** 7, progress=lambda d, t: seen.append((d, t)))
    assert n == len(data) and digest == hashlib.sha256(data).hexdigest() and seen[-1][0] == len(data)
    with pytest.raises(TooLargeError):
        client.download(a.download_url, tmp_path / "y.zip", hosts=registry.download_hosts, max_bytes=10)
    assert not (tmp_path / "y.zip").exists()
