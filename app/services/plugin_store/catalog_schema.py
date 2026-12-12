"""Validation of the registry catalog (``catalog/v1/index.json``) and its plugin entries.

This is the client-side twin of ``schemas/catalog.schema.json`` / ``schemas/plugin.schema.json`` in the
registry repository (``registry/Termora-Plugin-Registry``); ``tests/plugin_store/test_registry_scaffold.py``
keeps both in agreement. Rules that JSON Schema cannot express (duplicate ids, repository ownership,
semantic versions, permission / hook consistency) are checked here as well.

A catalog that is not a JSON object, has the wrong ``schema_version`` or no ``plugins`` list is rejected.
Individual invalid entries — and *every* entry whose id appears more than once — are dropped and reported
in ``Catalog.problems``, so one broken community entry cannot hide the rest of the store.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.errors import ValidationError
from app.plugins import API_VERSION
from app.plugins import manifest as mf

CATALOG_SCHEMA_VERSION = 1
CHANNELS = ("official", "community")
VERIFICATION = ("reviewed", "unreviewed")
STATUSES = ("active", "deprecated", "blocked")
PLATFORMS = ("windows", "linux")
CATEGORIES = ("productivity", "automation", "monitoring", "security", "networking", "files", "devops",
              "ai", "utilities", "fun", "other")
MAX_ENTRIES = 2000
MAX_TAGS = 10
MAX_SCREENSHOTS = 6

_SEMVER = re.compile(r"^(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})(?:-([0-9A-Za-z.]{1,20}))?$")
_REPO = re.compile(r"^https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([A-Za-z0-9._-]{1,100})/?$")
_GH_USER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/+-]{0,99}$")
_ASSET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,99}\.zip$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_TAG_WORD = re.compile(r"^[a-z0-9][a-z0-9-]{0,24}$")
_LICENSE = re.compile(r"^[A-Za-z0-9.+() -]{1,60}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2})?(\.\d+)?(Z|[+-]\d{2}:?\d{2})?)?$")


# --------------------------------------------------------------------------------------------- versions
def parse_version(v: str) -> tuple[int, int, int, str] | None:
    m = _SEMVER.match(v or "") if isinstance(v, str) else None
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or ""


def version_key(v: str) -> tuple:
    """Sort key following SemVer precedence (1.0.0-beta < 1.0.0). Invalid versions sort first."""
    p = parse_version(v)
    if p is None:
        return (-1, -1, -1, 0, ())
    major, minor, patch, pre = p
    if not pre:
        return (major, minor, patch, 1, ())
    ids = tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in pre.split("."))
    return (major, minor, patch, 0, ids)


def compare_versions(a: str, b: str) -> int:
    ka, kb = version_key(a), version_key(b)
    return (ka > kb) - (ka < kb)


def parse_repository(url: str) -> tuple[str, str]:
    """``https://github.com/owner/repo`` → (owner, repo). Only github.com repositories are accepted."""
    m = _REPO.match(url or "") if isinstance(url, str) else None
    if not m or m.group(2).endswith(".git") or m.group(2) in (".", ".."):
        raise ValidationError(f"'{url}' is not a GitHub repository URL (https://github.com/owner/repo).")
    return m.group(1), m.group(2)


# --------------------------------------------------------------------------------------------- model
@dataclass
class CatalogEntry:
    id: str
    name: str
    description: str
    version: str
    author: str
    publisher_name: str
    publisher_github: str
    repository: str
    repo_owner: str
    repo_name: str
    release_tag: str
    asset_name: str
    sha256: str
    size: int
    category: str
    tags: list[str]
    icon: str
    screenshots: list[str]
    changelog: str
    license: str
    min_termora_version: str
    api_version: int
    platforms: list[str]
    permissions: list[str]
    permission_details: dict
    hooks: list[str]
    dependencies: list[dict]
    verification: str
    channel: str
    status: str
    featured: bool = False
    updated_at: str = ""
    homepage: str = ""
    status_message: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def official(self) -> bool:
        return self.channel == "official"

    @property
    def reviewed(self) -> bool:
        return self.verification == "reviewed"

    @property
    def blocked(self) -> bool:
        return self.status == "blocked"

    @property
    def deprecated(self) -> bool:
        return self.status == "deprecated"

    def search_text(self) -> str:
        return " ".join([self.id, self.name, self.description, self.author, self.publisher_name, self.category,
                         *self.tags]).lower()


@dataclass
class Catalog:
    schema_version: int
    generated_at: str
    registry: str
    entries: list[CatalogEntry]
    problems: list[str] = field(default_factory=list)

    def get(self, plugin_id: str) -> CatalogEntry | None:
        return next((e for e in self.entries if e.id == plugin_id), None)


# --------------------------------------------------------------------------------------------- helpers
def _str(d: dict, key: str, limit: int, required: bool = True, pattern: re.Pattern | None = None) -> str:
    v = d.get(key, "")
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ValidationError(f"'{key}' must be text.")
    v = v.strip()
    if required and not v:
        raise ValidationError(f"'{key}' is required.")
    if len(v) > limit or "\x00" in v:
        raise ValidationError(f"'{key}' is longer than {limit} characters or contains invalid characters.")
    if v and pattern is not None and not pattern.match(v):
        raise ValidationError(f"'{key}' has an invalid value: {v[:80]!r}.")
    return v


def _https_url(v, what: str, required: bool = False) -> str:
    if v in (None, "") and not required:
        return ""
    if not isinstance(v, str) or not v.startswith("https://") or len(v) > 500 or any(c in v for c in " \x00\r\n"):
        raise ValidationError(f"'{what}' must be an https:// URL.")
    return v


def _str_list(v, what: str, allowed=None, pattern: re.Pattern | None = None, limit: int = 50) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v) or len(v) > limit:
        raise ValidationError(f"'{what}' must be a list of text values.")
    if allowed is not None:
        bad = [x for x in v if x not in allowed]
        if bad:
            raise ValidationError(f"'{what}' contains unknown value(s): {', '.join(bad)}.")
    if pattern is not None:
        bad = [x for x in v if not pattern.match(x)]
        if bad:
            raise ValidationError(f"'{what}' contains invalid value(s): {', '.join(bad[:5])}.")
    return list(dict.fromkeys(v))


# --------------------------------------------------------------------------------------------- entries
REQUIRED_FIELDS = ("id", "name", "description", "version", "author", "publisher", "repository", "release",
                   "category", "tags", "icon", "screenshots", "changelog", "license", "min_termora_version",
                   "api_version", "platforms", "permissions", "hooks", "dependencies", "verification", "channel")


def validate_entry(d, *, official_owners: frozenset[str] | set[str] | None = None) -> CatalogEntry:
    """Validate one catalog entry. ``official_owners``: GitHub accounts allowed to publish Official plugins
    (None = do not check; the client always passes the configured set)."""
    if not isinstance(d, dict):
        raise ValidationError("A plugin entry must be a JSON object.")
    missing = [k for k in REQUIRED_FIELDS if k not in d]
    if missing:
        raise ValidationError(f"Missing field(s): {', '.join(missing)}.")
    pid = d.get("id")
    if not isinstance(pid, str) or not mf._ID.match(pid) or len(pid) > 100:
        raise ValidationError(f"'id' must be a reverse-DNS name such as com.example.plugin (got {pid!r}).")
    version = d.get("version")
    if parse_version(version) is None:
        raise ValidationError(f"'version' must be a semantic version such as 1.2.3 (got {version!r}).")
    min_tv = d.get("min_termora_version")
    if parse_version(min_tv) is None:
        raise ValidationError("'min_termora_version' must be a semantic version.")
    api = d.get("api_version")
    if not isinstance(api, int) or isinstance(api, bool) or api < 1:
        raise ValidationError("'api_version' must be a positive integer.")

    pub = d.get("publisher")
    if not isinstance(pub, dict):
        raise ValidationError("'publisher' must be an object with 'name' and 'github'.")
    pub_name = _str(pub, "name", 100)
    pub_github = _str(pub, "github", 39, pattern=_GH_USER)
    repository = d.get("repository")
    owner, repo = parse_repository(repository)
    if owner.lower() != pub_github.lower():
        raise ValidationError(f"The repository owner ({owner}) must be the publisher's GitHub account "
                              f"({pub_github}).")

    rel = d.get("release")
    if not isinstance(rel, dict):
        raise ValidationError("'release' must be an object with 'tag', 'asset' and 'sha256'.")
    tag = _str(rel, "tag", 100, pattern=_TAG)
    if ".." in tag:
        raise ValidationError("'release.tag' is invalid.")
    asset = _str(rel, "asset", 104, pattern=_ASSET)
    sha = rel.get("sha256")
    if not isinstance(sha, str) or not _SHA256.match(sha):
        raise ValidationError("'release.sha256' must be 64 lowercase hexadecimal characters.")
    size = rel.get("size", 0)
    if not isinstance(size, int) or isinstance(size, bool) or size < 0 or size > mf.MAX_ARCHIVE_BYTES:
        raise ValidationError(f"'release.size' must be a byte count up to {mf.MAX_ARCHIVE_BYTES}.")

    category = d.get("category")
    if category not in CATEGORIES:
        raise ValidationError(f"'category' must be one of {', '.join(CATEGORIES)}.")
    tags = _str_list(d.get("tags"), "tags", pattern=_TAG_WORD, limit=MAX_TAGS)
    icon = _https_url(d.get("icon"), "icon")
    shots = d.get("screenshots")
    if not isinstance(shots, list) or len(shots) > MAX_SCREENSHOTS:
        raise ValidationError(f"'screenshots' must be a list of at most {MAX_SCREENSHOTS} https:// URLs.")
    screenshots = [_https_url(s, "screenshots", required=True) for s in shots]
    platforms = _str_list(d.get("platforms"), "platforms", allowed=PLATFORMS)
    if not platforms:
        raise ValidationError("'platforms' must name at least one platform.")
    permissions = _str_list(d.get("permissions"), "permissions", allowed=mf.PERMISSIONS)
    hooks = _str_list(d.get("hooks"), "hooks", allowed=mf.HOOKS)
    for h in hooks:
        need = mf.HOOKS[h]
        if need and need not in permissions:
            raise ValidationError(f"Hook '{h}' needs the '{need}' permission.")
    details = mf.validate_permission_details(d.get("permission_details"), permissions)

    deps_raw = d.get("dependencies")
    if not isinstance(deps_raw, list) or len(deps_raw) > 10:
        raise ValidationError("'dependencies' must be a list (at most 10).")
    deps = []
    for dep in deps_raw:
        if not isinstance(dep, dict) or not isinstance(dep.get("id"), str) or not mf._ID.match(dep["id"]):
            raise ValidationError("Each dependency needs a plugin 'id'.")
        mv = dep.get("min_version", "0.0.0")
        if parse_version(mv) is None:
            raise ValidationError(f"Dependency {dep['id']}: 'min_version' must be a semantic version.")
        if dep["id"] == pid:
            raise ValidationError("A plugin cannot depend on itself.")
        deps.append({"id": dep["id"], "min_version": mv})

    verification = d.get("verification")
    if verification not in VERIFICATION:
        raise ValidationError(f"'verification' must be one of {', '.join(VERIFICATION)}.")
    channel = d.get("channel")
    if channel not in CHANNELS:
        raise ValidationError(f"'channel' must be one of {', '.join(CHANNELS)}.")
    if channel == "official":
        if verification != "reviewed":
            raise ValidationError("Official plugins must be reviewed.")
        if official_owners is not None and owner.lower() not in {o.lower() for o in official_owners}:
            raise ValidationError(f"{owner} is not an approved publisher of Official plugins.")
    status = d.get("status", "active")
    if status not in STATUSES:
        raise ValidationError(f"'status' must be one of {', '.join(STATUSES)}.")
    featured = d.get("featured", False)
    if not isinstance(featured, bool):
        raise ValidationError("'featured' must be true or false.")
    updated = d.get("updated_at", "")
    if updated and (not isinstance(updated, str) or not _DATE.match(updated)):
        raise ValidationError("'updated_at' must be an ISO date (YYYY-MM-DD).")
    homepage = _https_url(d.get("homepage"), "homepage")

    return CatalogEntry(
        id=pid, name=_str(d, "name", 60), description=_str(d, "description", 1000), version=version,
        author=_str(d, "author", 100), publisher_name=pub_name, publisher_github=pub_github,
        repository=repository.rstrip("/"), repo_owner=owner, repo_name=repo, release_tag=tag, asset_name=asset,
        sha256=sha, size=size, category=category, tags=tags, icon=icon, screenshots=screenshots,
        changelog=_str(d, "changelog", 5000, required=False), license=_str(d, "license", 60, pattern=_LICENSE),
        min_termora_version=min_tv, api_version=api, platforms=platforms, permissions=permissions,
        permission_details=details, hooks=hooks, dependencies=deps, verification=verification, channel=channel,
        status=status, featured=featured, updated_at=updated or "", homepage=homepage,
        status_message=_str(d, "status_message", 300, required=False), raw=d)


def validate_catalog(data, *, official_owners=None, strict: bool = False) -> Catalog:
    """Validate a whole catalog. ``strict`` (CI / tests): any problem raises instead of dropping entries."""
    if not isinstance(data, dict):
        raise ValidationError("The catalog must be a JSON object.")
    sv = data.get("schema_version")
    if sv != CATALOG_SCHEMA_VERSION:
        raise ValidationError(f"Unsupported catalog schema_version {sv!r} (Termora reads version "
                              f"{CATALOG_SCHEMA_VERSION}).")
    items = data.get("plugins")
    if not isinstance(items, list):
        raise ValidationError("The catalog has no 'plugins' list.")
    if len(items) > MAX_ENTRIES:
        raise ValidationError(f"The catalog has more than {MAX_ENTRIES} plugins.")
    generated = data.get("generated_at", "")
    if generated and (not isinstance(generated, str) or not _DATE.match(generated)):
        raise ValidationError("'generated_at' must be an ISO date-time.")
    registry = data.get("registry", "")
    if not isinstance(registry, str) or len(registry) > 200:
        raise ValidationError("'registry' must be text.")
    problems: list[str] = []
    valid: list[CatalogEntry] = []
    for i, raw in enumerate(items):
        try:
            valid.append(validate_entry(raw, official_owners=official_owners))
        except ValidationError as e:
            label = raw.get("id") if isinstance(raw, dict) and isinstance(raw.get("id"), str) else f"#{i + 1}"
            problems.append(f"{label}: {e.user_message}")
    counts: dict[str, int] = {}
    for e in valid:
        counts[e.id] = counts.get(e.id, 0) + 1
    dupes = {k for k, n in counts.items() if n > 1}
    if dupes:
        problems.extend(f"{d}: duplicate plugin id (all copies ignored)" for d in sorted(dupes))
        valid = [e for e in valid if e.id not in dupes]
    if strict and problems:
        raise ValidationError("Invalid catalog:\n" + "\n".join(problems))
    return Catalog(sv, generated or "", registry, valid, problems)


def compatibility_problems(entry: CatalogEntry, termora_version: str, platform: str) -> list[str]:
    """Why this entry cannot run here (empty list = compatible)."""
    out = []
    if entry.api_version != API_VERSION:
        out.append(f"needs plugin API {entry.api_version}; this Termora supports API {API_VERSION}")
    if compare_versions(termora_version, entry.min_termora_version) < 0:
        out.append(f"needs Termora {entry.min_termora_version} or newer (you have {termora_version})")
    if platform not in entry.platforms:
        out.append(f"is not available for {platform.capitalize()}")
    return out


def current_platform() -> str:
    import sys
    return "windows" if sys.platform == "win32" else "linux"
