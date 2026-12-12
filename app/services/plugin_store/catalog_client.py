"""Fetch, validate and cache the registry catalog.

Order of attempts:
1. GitHub API ``GET /repos/{owner}/{repo}/contents/{path}?ref={ref}`` with the raw media type and
   ``If-None-Match``. A 304 answer means the cached catalog is current, and it does not count against
   GitHub's anonymous rate limit.
2. When the API is rate limited or unavailable: ``raw.githubusercontent.com`` (also ETag-aware).
3. When GitHub cannot be reached: the cached catalog, marked ``offline``.

A downloaded catalog replaces the cache only after it validates. An invalid catalog never overwrites a good
cached one.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field

from app.core.errors import ValidationError
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.cache_manager import CacheManager
from app.services.plugin_store.errors import (
    CancelledError,
    InvalidDataError,
    NetworkError,
    NotFoundError,
    RateLimitedError,
    StoreError,
)
from app.services.plugin_store.github_client import GitHubClient
from app.services.plugin_store.repository import Source

log = logging.getLogger("termora.plugin_store")

MAX_CATALOG_BYTES = 5 * 1024 * 1024


@dataclass
class CatalogResult:
    catalog: cs.Catalog
    source: Source
    offline: bool = False             # served from cache because GitHub could not be reached
    not_modified: bool = False        # GitHub said the cached copy is current (304)
    via: str = ""                     # "api", "raw" or "cache"
    error: str = ""                   # why the cache was used
    signature: str = "unchecked"      # SignatureStatus value of the catalog that was used
    warnings: list[str] = field(default_factory=list)


class CatalogClient:
    def __init__(self, client: GitHubClient, cache: CacheManager, signing_key: str | None = None):
        self.client = client
        self.cache = cache
        from app.services.plugin_store.registry_config import CATALOG_SIGNING_PUBLIC_KEY
        self.signing_key = CATALOG_SIGNING_PUBLIC_KEY if signing_key is None else signing_key

    def _signature_status(self, body: bytes, cancel):
        """Check index.json.sig when a signing key is configured (no extra request otherwise)."""
        from app.services.plugin_store.signature import (
            SIGNATURE_SUFFIX,
            check_catalog_signature,
        )
        sig: bytes | None = None
        if self.signing_key:
            try:
                status, sig_body, _etag = self._fetch(self.registry.raw_url.split("?")[0] + SIGNATURE_SUFFIX,
                                                      "application/octet-stream", "", cancel)
                sig = sig_body if status == 200 else None
            except CancelledError:
                raise
            except StoreError as e:
                log.info("Catalog signature could not be fetched: %s", e)
        return check_catalog_signature(body, sig, self.signing_key)

    @property
    def registry(self):
        return self.client.registry

    def _parse(self, body: bytes) -> cs.Catalog:
        try:
            data = json.loads(body.decode("utf-8-sig"))
        except (ValueError, UnicodeDecodeError) as e:
            raise InvalidDataError(f"The registry catalog is not valid JSON ({e}).") from None
        try:
            return cs.validate_catalog(data, official_owners=self.registry.official_owners)
        except ValidationError as e:
            raise InvalidDataError(f"The registry catalog is invalid: {e.user_message}") from None

    def _fetch(self, url: str, accept: str, etag: str, cancel) -> tuple[int, bytes, str]:
        r = self.client.get(url, hosts=self.registry.catalog_hosts, accept=accept, etag=etag or None,
                            max_bytes=MAX_CATALOG_BYTES, cancel=cancel)
        return r.status, r.body, r.etag

    def fetch(self, source: Source, *, force: bool = False,
              cancel: threading.Event | None = None) -> CatalogResult:
        cached = self.cache.load_catalog(source.id, self.registry.official_owners)
        etag = "" if (force or cached is None) else source.etag
        attempts = [("api", self.registry.contents_api_url, "application/vnd.github.raw+json"),
                    ("raw", self.registry.raw_url, "application/json")]
        last_error: StoreError | None = None
        for via, url, accept in attempts:
            try:
                status, body, new_etag = self._fetch(url, accept, etag, cancel)
            except CancelledError:
                raise
            except (RateLimitedError, NetworkError, NotFoundError, StoreError) as e:
                last_error = e
                log.info("Catalog via %s failed: %s", via, e)
                if isinstance(e, NotFoundError) and via == "raw":
                    break
                continue
            if status == 304 and cached is not None:
                self.cache.repo.record_fetch(source.id, ok=True)
                return CatalogResult(cached, self.cache.repo.source(source.id), not_modified=True, via=via,
                                     warnings=cached.problems)
            if status == 304:            # we sent no etag for a missing cache; treat as an error and retry
                last_error = StoreError("GitHub answered 'not modified' without a cached catalog.")
                etag = ""
                continue
            try:
                signature = self._signature_status(body, cancel)
                if not signature.accepted:
                    raise InvalidDataError(signature.message)
                catalog = self._parse(body)
            except InvalidDataError as e:             # never overwrite a good cache with a broken catalog
                self.cache.repo.record_fetch(source.id, ok=False, error=e.user_message)
                if cached is None:
                    raise
                return CatalogResult(cached, self.cache.repo.source(source.id), offline=True, via="cache",
                                     error=e.user_message, warnings=cached.problems)
            self.cache.store_catalog(source.id, catalog, new_etag)
            for p in catalog.problems:
                log.warning("Catalog entry skipped: %s", p)
            return CatalogResult(catalog, self.cache.repo.source(source.id), via=via, warnings=catalog.problems,
                                 signature=signature.value)
        msg = last_error.user_message if last_error else "unknown error"
        self.cache.repo.record_fetch(source.id, ok=False, error=msg)
        if cached is not None:
            return CatalogResult(cached, self.cache.repo.source(source.id), offline=True, via="cache", error=msg,
                                 warnings=cached.problems)
        if isinstance(last_error, StoreError):
            raise last_error
        raise NetworkError("The plugin registry could not be reached and nothing is cached yet.")

    def cached(self, source: Source) -> CatalogResult | None:
        catalog = self.cache.load_catalog(source.id, self.registry.official_owners)
        if catalog is None:
            return None
        return CatalogResult(catalog, source, offline=True, via="cache", warnings=catalog.problems)
