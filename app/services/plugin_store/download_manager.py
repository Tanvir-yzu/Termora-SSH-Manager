"""Download a release asset into a private temporary folder.

The file is streamed (64 KB chunks), hashed while it arrives, limited in size, cancellable, and reports
progress. The temporary folder lives under the store cache (``downloads/dl-*``) and is removed by
:meth:`Download.cleanup`. Downloads are never opened, extracted or executed here; that is the verifier's and
the installer's job.
"""
from __future__ import annotations

import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.services.plugin_store.cache_manager import CacheManager
from app.services.plugin_store.github_client import GitHubClient
from app.services.plugin_store.release_client import ReleaseAsset


@dataclass
class Download:
    path: Path
    size: int
    sha256: str

    def cleanup(self) -> None:
        shutil.rmtree(self.path.parent, ignore_errors=True)


class DownloadManager:
    def __init__(self, client: GitHubClient, cache: CacheManager, max_bytes: int):
        self.client = client
        self.cache = cache
        self.max_bytes = max_bytes

    def download(self, asset: ReleaseAsset, cancel: threading.Event | None = None,
                 progress: Callable[[int, int], None] | None = None) -> Download:
        folder = self.cache.new_download_dir()
        dest = folder / "package.zip"
        try:
            size, digest = self.client.download(asset.download_url, dest, hosts=self.client.registry.download_hosts,
                                                max_bytes=self.max_bytes, cancel=cancel, progress=progress)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return Download(dest, size, digest)

    def purge(self) -> None:
        """Remove leftovers of interrupted downloads (called at start-up)."""
        for d in self.cache.downloads.glob("dl-*"):
            shutil.rmtree(d, ignore_errors=True)
