"""Catalog cache (SQLite) and image cache (disk) for the Plugin Store.

The catalog cache keeps the last catalog that passed validation, so the store works offline. Entries are
re-validated when they are read back (the database is local, but a damaged row must not crash the UI or slip
past the rules). Images (icons, screenshots) come only from allow-listed GitHub hosts, are size-limited, and
are stored under ``<data>/plugins/store-cache/images/<sha256 of url>``. Qt decodes them later as plain image
data.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
import threading
from pathlib import Path

from app.core.errors import ValidationError
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.errors import StoreError
from app.services.plugin_store.github_client import GitHubClient
from app.services.plugin_store.repository import StoreRepository

log = logging.getLogger("termora.plugin_store")

MAX_IMAGE_BYTES = 1024 * 1024
IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"RIFF")


class CacheManager:
    def __init__(self, repo: StoreRepository, root: Path):
        self.repo = repo
        self.root = Path(root)
        self.images = self.root / "images"
        self.downloads = self.root / "downloads"
        self._lock = threading.Lock()
        for d in (self.images, self.downloads):
            d.mkdir(parents=True, exist_ok=True)

    # -- catalog ------------------------------------------------------------------------------------------
    def store_catalog(self, source_id: int, catalog: cs.Catalog, etag: str) -> None:
        self.repo.replace_catalog(source_id, [e.raw for e in catalog.entries], etag=etag,
                                  generated_at=catalog.generated_at)

    def load_catalog(self, source_id: int, official_owners) -> cs.Catalog | None:
        raw = self.repo.cached_entries(source_id)
        src = self.repo.source(source_id)
        if not raw and not (src and src.last_success_at):
            return None
        doc = {"schema_version": cs.CATALOG_SCHEMA_VERSION, "generated_at": src.catalog_generated_at if src else "",
               "registry": "", "plugins": raw}
        try:
            return cs.validate_catalog(doc, official_owners=official_owners)
        except ValidationError as e:
            log.warning("Cached catalog unusable: %s", e)
            return None

    # -- images -------------------------------------------------------------------------------------------
    def image_path(self, url: str) -> Path:
        return self.images / hashlib.sha256(url.encode("utf-8")).hexdigest()

    def cached_image(self, url: str) -> bytes | None:
        p = self.image_path(url)
        try:
            return p.read_bytes() if p.is_file() else None
        except OSError:
            return None

    def fetch_image(self, client: GitHubClient, url: str, cancel=None) -> bytes:
        """Image bytes from cache or GitHub (allow-listed hosts, ≤ 1 MB, PNG/JPEG/GIF/WebP signatures)."""
        data = self.cached_image(url)
        if data is not None:
            return data
        r = client.get(url, hosts=client.registry.image_hosts, accept="image/*", max_bytes=MAX_IMAGE_BYTES,
                       cancel=cancel)
        if not r.body.startswith(IMAGE_MAGIC):
            raise StoreError("Not a supported image.")
        tmp = self.image_path(url).with_suffix(".part")
        tmp.write_bytes(r.body)
        tmp.replace(self.image_path(url))
        return r.body

    # -- housekeeping -------------------------------------------------------------------------------------
    def size_bytes(self) -> int:
        total = 0
        for p in self.root.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
        return total

    def clear(self) -> None:
        """Delete cached images and leftover downloads, and the cached catalog (next refresh refetches)."""
        with self._lock:
            for d in (self.images, self.downloads):
                shutil.rmtree(d, ignore_errors=True)
                d.mkdir(parents=True, exist_ok=True)
            self.repo.clear_catalog_cache()

    def new_download_dir(self) -> Path:
        import tempfile
        return Path(tempfile.mkdtemp(prefix="dl-", dir=self.downloads))
