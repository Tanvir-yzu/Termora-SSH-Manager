"""Registry location and network policy for the Plugin Store.

The registry is configured by its *catalog URL* (Settings → Plugin Store → Registry URL). Two forms are
accepted, both pointing at ``catalog/v1/index.json`` in a public GitHub repository:

    https://raw.githubusercontent.com/<owner>/<repo>/<ref>/catalog/v1/index.json
    https://github.com/<owner>/<repo>/blob/<ref>/catalog/v1/index.json

From it Termora derives the GitHub API request ``GET /repos/<owner>/<repo>/contents/<path>?ref=<ref>``
(tried first: ETag-aware, documented rate limits) and the raw URL (fallback when the API is rate limited).

Network policy (not configurable from the UI):

* HTTPS only; no credentials are ever sent (public, unauthenticated access; no embedded token).
* Hosts are allow-listed per purpose and every redirect hop is checked against the same list.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

from app.core.errors import ValidationError

DEFAULT_OWNER = "Tanvir-yzu"
DEFAULT_REPO = "Termora-Plugin-Registry"
DEFAULT_REF = "main"
CATALOG_PATH = "catalog/v1/index.json"
DEFAULT_CATALOG_URL = (f"https://raw.githubusercontent.com/{DEFAULT_OWNER}/{DEFAULT_REPO}/{DEFAULT_REF}/"
                       f"{CATALOG_PATH}")

# ed25519 public key (base64, 32 bytes) that signs catalog/v1/index.json (signature: index.json.sig).
# TODO(L9-CATALOG-SIGNING-KEY): set once the registry signs its catalog AND the ed25519 verifier in
# signature.py is implemented. While empty, catalogs are reported as "signature not checked".
CATALOG_SIGNING_PUBLIC_KEY = ""

# GitHub accounts whose repositories may carry the "Official" badge. A catalog entry that claims the
# official channel from any other owner is rejected (also for custom registries).
OFFICIAL_OWNERS = frozenset({DEFAULT_OWNER})

API_BASE = "https://api.github.com"
RAW_BASE = "https://raw.githubusercontent.com"

CATALOG_HOSTS = frozenset({"api.github.com", "raw.githubusercontent.com"})
# Release asset downloads start at api.github.com and are redirected to GitHub's storage hosts.
DOWNLOAD_HOSTS = frozenset({"api.github.com", "github.com", "objects.githubusercontent.com",
                            "release-assets.githubusercontent.com", "github-releases.githubusercontent.com"})
IMAGE_HOSTS = frozenset({"raw.githubusercontent.com", "user-images.githubusercontent.com",
                         "private-user-images.githubusercontent.com", "github.com",
                         "objects.githubusercontent.com", "avatars.githubusercontent.com"})

_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_REF = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
_PATH = re.compile(r"^[A-Za-z0-9._/-]{1,200}\.json$")


@dataclass(frozen=True)
class RegistryConfig:
    owner: str
    repo: str
    ref: str = DEFAULT_REF
    path: str = CATALOG_PATH
    # Overridable only by tests (a local HTTP server); the application always uses the defaults.
    api_base: str = API_BASE
    raw_base: str = RAW_BASE
    require_https: bool = True
    catalog_hosts: frozenset[str] = field(default=CATALOG_HOSTS)
    download_hosts: frozenset[str] = field(default=DOWNLOAD_HOSTS)
    image_hosts: frozenset[str] = field(default=IMAGE_HOSTS)
    official_owners: frozenset[str] = field(default=OFFICIAL_OWNERS)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def catalog_url(self) -> str:
        return f"{RAW_BASE}/{self.owner}/{self.repo}/{self.ref}/{self.path}"

    @property
    def contents_api_url(self) -> str:
        return (f"{self.api_base}/repos/{quote(self.owner)}/{quote(self.repo)}/contents/{quote(self.path)}"
                f"?ref={quote(self.ref, safe='')}")

    @property
    def raw_url(self) -> str:
        return f"{self.raw_base}/{quote(self.owner)}/{quote(self.repo)}/{quote(self.ref)}/{quote(self.path)}"

    @property
    def repository_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}"

    def release_by_tag_url(self, owner: str, repo: str, tag: str) -> str:
        return f"{self.api_base}/repos/{quote(owner)}/{quote(repo)}/releases/tags/{quote(tag, safe='')}"

    def release_asset_url(self, owner: str, repo: str, asset_id: int) -> str:
        return f"{self.api_base}/repos/{quote(owner)}/{quote(repo)}/releases/assets/{int(asset_id)}"

    def new_submission_url(self, plugin_id: str) -> str:
        """GitHub web editor for a new file in ``submissions/`` (forks automatically for non-members)."""
        return (f"https://github.com/{self.owner}/{self.repo}/new/{quote(self.ref)}/submissions"
                f"?filename={quote(plugin_id)}.json")

    def pulls_search_url(self, author: str) -> str:
        q = f"repo:{self.owner}/{self.repo} type:pr author:{author}"
        return f"{self.api_base}/search/issues?q={quote(q)}&sort=updated&order=desc&per_page=30"


def parse_registry_url(url: str) -> RegistryConfig:
    """Validate a registry catalog URL and turn it into a :class:`RegistryConfig`."""
    url = (url or "").strip()
    if not url:
        raise ValidationError("Enter the registry catalog URL.")
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ValidationError("The registry URL must start with https://.")
    if parts.username or parts.password or parts.port not in (None, 443):
        raise ValidationError("The registry URL must not contain credentials or a port.")
    if parts.query or parts.fragment:
        raise ValidationError("The registry URL must not contain '?' or '#'.")
    host = (parts.hostname or "").lower()
    segs = [s for s in parts.path.split("/") if s]
    if host == "raw.githubusercontent.com":
        if len(segs) < 4:
            raise ValidationError("Expected https://raw.githubusercontent.com/<owner>/<repo>/<branch>/<path>.json")
        owner, repo, ref, path = segs[0], segs[1], segs[2], "/".join(segs[3:])
    elif host == "github.com":
        if len(segs) < 5 or segs[2] not in ("blob", "raw"):
            raise ValidationError("Expected https://github.com/<owner>/<repo>/blob/<branch>/<path>.json")
        owner, repo, ref, path = segs[0], segs[1], segs[3], "/".join(segs[4:])
    else:
        raise ValidationError("The registry must be a public GitHub repository (raw.githubusercontent.com or "
                              "github.com URL).")
    if not _OWNER.match(owner) or not _REPO.match(repo) or repo in (".", ".."):
        raise ValidationError("The registry URL has an invalid owner or repository name.")
    if not _REF.match(ref) or ".." in ref:
        raise ValidationError("The registry URL has an invalid branch name.")
    if not _PATH.match(path) or ".." in path.split("/"):
        raise ValidationError("The registry URL must point at a .json catalog file.")
    return RegistryConfig(owner=owner, repo=repo, ref=ref, path=path)


def default_config() -> RegistryConfig:
    return parse_registry_url(DEFAULT_CATALOG_URL)
