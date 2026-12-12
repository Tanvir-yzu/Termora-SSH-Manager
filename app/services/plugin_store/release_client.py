"""Look up the exact GitHub Release a catalog entry pins, and its ZIP asset.

``GET /repos/{owner}/{repo}/releases/tags/{tag}`` → checks: the tag matches exactly, the release is
published (not a draft), the asset with the pinned name exists exactly once and is fully uploaded, its size is
within limits and matches the catalog when the catalog states one, and GitHub's own ``digest``
(``sha256:…``, reported for newer assets) matches the catalog. The download URL is the API asset endpoint
``/repos/{owner}/{repo}/releases/assets/{id}``, never a URL taken from the response.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

from app.services.plugin_store.catalog_schema import CatalogEntry
from app.services.plugin_store.errors import (
    IntegrityError,
    InvalidDataError,
    NotFoundError,
    TooLargeError,
)
from app.services.plugin_store.github_client import GitHubClient


@dataclass
class ReleaseAsset:
    owner: str
    repo: str
    tag: str
    release_id: int
    asset_id: int
    name: str
    size: int
    download_url: str
    github_digest: str        # "sha256:<hex>" when GitHub reports it, else ""
    immutable: bool
    prerelease: bool
    published_at: str
    release_notes: str


class ReleaseClient:
    def __init__(self, client: GitHubClient, max_bytes: int):
        self.client = client
        self.max_bytes = max_bytes

    def resolve(self, entry: CatalogEntry, cancel: threading.Event | None = None) -> ReleaseAsset:
        reg = self.client.registry
        url = reg.release_by_tag_url(entry.repo_owner, entry.repo_name, entry.release_tag)
        try:
            rel = self.client.get_json(url, hosts=reg.download_hosts, cancel=cancel, max_bytes=2 * 1024 * 1024)
        except NotFoundError:
            raise NotFoundError(f"The release {entry.release_tag} of {entry.repo_owner}/{entry.repo_name} does not "
                                "exist (or is not public).") from None
        if not isinstance(rel, dict):
            raise InvalidDataError("GitHub returned an unexpected release description.")
        if rel.get("tag_name") != entry.release_tag:
            raise IntegrityError(f"Release tag mismatch: GitHub returned {rel.get('tag_name')!r}, the registry pins "
                                 f"{entry.release_tag!r}.")
        if rel.get("draft"):
            raise IntegrityError("The pinned release is a draft.")
        assets = [a for a in rel.get("assets") or [] if isinstance(a, dict) and a.get("name") == entry.asset_name]
        if not assets:
            names = ", ".join(str(a.get("name")) for a in rel.get("assets") or [] if isinstance(a, dict)) or "none"
            raise IntegrityError(f"The release has no asset named {entry.asset_name} (assets: {names[:300]}).")
        if len(assets) > 1:
            raise IntegrityError(f"The release has more than one asset named {entry.asset_name}.")
        a = assets[0]
        if a.get("state", "uploaded") != "uploaded":
            raise IntegrityError("The release asset is not completely uploaded.")
        try:
            asset_id, size = int(a["id"]), int(a.get("size") or 0)
        except (KeyError, TypeError, ValueError):
            raise InvalidDataError("GitHub returned an asset without an id.") from None
        if size > self.max_bytes:
            raise TooLargeError(f"The plugin package is {size // 1024} KB; the limit is {self.max_bytes // 1024} KB.")
        if entry.size and size and size != entry.size:
            raise IntegrityError(f"The release asset is {size} bytes, the registry says {entry.size}.")
        digest = str(a.get("digest") or "")
        if digest and digest.lower() != f"sha256:{entry.sha256}":
            raise IntegrityError("GitHub reports a different SHA-256 for this asset than the registry pins. "
                                 "The asset may have been replaced.")
        return ReleaseAsset(entry.repo_owner, entry.repo_name, entry.release_tag, int(rel.get("id") or 0),
                            asset_id, entry.asset_name, size,
                            reg.release_asset_url(entry.repo_owner, entry.repo_name, asset_id), digest,
                            bool(rel.get("immutable")), bool(rel.get("prerelease")),
                            str(rel.get("published_at") or ""), str(rel.get("body") or "")[:20000])
