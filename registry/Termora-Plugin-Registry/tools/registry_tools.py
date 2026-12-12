#!/usr/bin/env python3
"""Termora Plugin Registry tools (standard library only; uses ``jsonschema`` when it is installed).

    python tools/registry_tools.py validate-catalog
    python tools/registry_tools.py validate-submission submissions/com.example.plugin.json [--download]
    python tools/registry_tools.py validate-release --repository https://github.com/o/r --tag v1.0.0 \
           --asset plugin-1.0.0.zip --sha256 <hex> [--manifest-of submissions/x.json]
    python tools/registry_tools.py build-catalog [--check]
    python tools/registry_tools.py promote submissions/com.example.plugin.json --verification reviewed
    python tools/registry_tools.py sha256 plugin.zip
    python tools/registry_tools.py scan plugin.zip

Nothing here executes plugin code. Packages are downloaded into a temporary folder, hashed and inspected as
ZIP archives only. The static scan is ADVISORY: it lists patterns a reviewer should look at and is never
evidence that a plugin is safe.

Exit code 0 = valid, 1 = invalid, 2 = usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

ROOT = CATALOG_DIR = SCHEMAS = Path()
POLICY: dict = {}
PERMISSIONS: set[str] = set()
OFFICIAL_PUBLISHERS: set[str] = set()
API_VERSIONS: set[int] = set()
LIMITS: dict = {}


def set_root(root: Path, policy_root: Path | None = None) -> None:
    """Data root (catalog/, schemas/, submissions/) and where the policy is read from. The workflows run the
    tools of the *base* branch with ``--root`` pointing at the pull request checkout, and keep the policy of
    the base branch, so a pull request cannot change the rules it is checked against."""
    global ROOT, CATALOG_DIR, SCHEMAS, POLICY, PERMISSIONS, OFFICIAL_PUBLISHERS, API_VERSIONS, LIMITS
    ROOT = Path(root).resolve()
    CATALOG_DIR = ROOT / "catalog" / "v1"
    policy_base = Path(policy_root).resolve() if policy_root else ROOT
    SCHEMAS = policy_base / "schemas"
    POLICY = json.loads((policy_base / "policies" / "permissions.json").read_text("utf-8"))
    PERMISSIONS = set(POLICY["permissions"])
    OFFICIAL_PUBLISHERS = {p.lower() for p in POLICY["official_publishers"]}
    API_VERSIONS = set(POLICY["supported_api_versions"])
    LIMITS = POLICY["limits"]


set_root(Path(__file__).resolve().parent.parent)
HOOKS = {"on_server_connect": "read_servers", "on_server_disconnect": "read_servers",
         "on_terminal_open": "read_terminal_output", "on_command_run": "read_terminal_output",
         "on_server_select": "read_servers"}
MANIFEST_NAME = "termora-plugin.json"
DOWNLOAD_HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com",
                  "release-assets.githubusercontent.com", "github-releases.githubusercontent.com"}
SEMVER = re.compile(r"^(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})(?:-([0-9A-Za-z.]{1,20}))?$")
PLUGIN_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,6}$")
REPO = re.compile(r"^https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})/?$")
FS_PATH = re.compile(r"^\$(HOME|DOCUMENTS|DOWNLOADS|DESKTOP|PICTURES)(/[^/\\:]+)*$")
CHANNEL_FIELDS = ("channel", "verification", "status", "featured", "status_message")
USER_AGENT = "Termora-Plugin-Registry-Tools/1"


class Problems:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.notes: list[str] = []

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def note(self, msg: str) -> None:
        self.notes.append(msg)

    def report(self, title: str) -> int:
        lines = [f"## {title}", ""]
        for e in self.errors:
            print(f"::error::{e}")
            lines.append(f"- ❌ {e}")
        for w in self.warnings:
            print(f"::warning::{w}")
            lines.append(f"- ⚠️ {w}")
        for n in self.notes:
            print(n)
            lines.append(f"- {n}")
        lines.append("")
        lines.append("**Result: " + ("FAILED" if self.errors else "passed") + "**")
        lines.append("")
        lines.append("_Automated checks validate structure, integrity and consistency only. They are not a "
                     "security review and do not mean the plugin is safe._")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        print(("FAILED: " if self.errors else "OK: ") + title)
        return 1 if self.errors else 0


# ------------------------------------------------------------------------------------------- helpers
def version_key(v: str) -> tuple:
    m = SEMVER.match(v or "")
    if not m:
        return (-1, -1, -1, 0, ())
    pre = m.group(4)
    if not pre:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 1, ())
    ids = tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in pre.split("."))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0, ids)


def load_json(path: Path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"::error::{path}: not valid JSON: {e}")


def schema_check(data, schema_name: str, where: str, p: Problems) -> None:
    """JSON Schema validation (when the jsonschema package is installed)."""
    try:
        import jsonschema
        from referencing import Registry, Resource
    except ImportError:
        p.warn(f"{where}: jsonschema is not installed; schema check skipped (the rule checks still ran).")
        return
    resources = []
    for f in SCHEMAS.glob("*.schema.json"):
        doc = json.loads(f.read_text("utf-8"))
        res = Resource.from_contents(doc)
        resources += [(doc["$id"], res), (f.name, res)]
    registry = Registry().with_resources(resources)
    schema = json.loads((SCHEMAS / schema_name).read_text("utf-8"))
    validator = jsonschema.Draft202012Validator(schema, registry=registry)
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.path)):
        path = "/".join(str(x) for x in err.path) or "(root)"
        p.error(f"{where}: schema: {path}: {err.message}")


def entry_rules(e: dict, where: str, p: Problems, submission: bool = False) -> None:
    """Rules JSON Schema cannot express (mirrors app/services/plugin_store/catalog_schema.py in Termora)."""
    if not isinstance(e, dict):
        p.error(f"{where}: entry must be an object")
        return
    pid = e.get("id", "")
    if not isinstance(pid, str) or not PLUGIN_ID.match(pid):
        p.error(f"{where}: invalid id {pid!r}")
    for key in ("version", "min_termora_version"):
        if not SEMVER.match(str(e.get(key, ""))):
            p.error(f"{where}: {key} must be a semantic version (got {e.get(key)!r})")
    if e.get("api_version") not in API_VERSIONS:
        p.error(f"{where}: unsupported api_version {e.get('api_version')!r} (supported: {sorted(API_VERSIONS)})")
    m = REPO.match(str(e.get("repository", "")))
    pub = e.get("publisher") if isinstance(e.get("publisher"), dict) else {}
    if not m or m.group(2).endswith(".git"):
        p.error(f"{where}: repository must be https://github.com/<owner>/<repo>")
    elif str(pub.get("github", "")).lower() != m.group(1).lower():
        p.error(f"{where}: repository owner {m.group(1)} must equal publisher.github {pub.get('github')!r}")
    perms = e.get("permissions") if isinstance(e.get("permissions"), list) else []
    unknown = [x for x in perms if x not in PERMISSIONS]
    if unknown:
        p.error(f"{where}: unknown permission(s) {unknown}")
    if len(set(perms)) != len(perms):
        p.error(f"{where}: duplicate permissions")
    details = e.get("permission_details") or {}
    if not isinstance(details, dict):
        p.error(f"{where}: permission_details must be an object")
        details = {}
    for perm in details:
        if perm not in perms:
            p.error(f"{where}: permission_details.{perm} is not a requested permission")
    for perm in perms:
        rule = POLICY["permissions"].get(perm, {})
        if rule.get("reason_required") and not str((details.get(perm) or {}).get("reason", "")).strip():
            p.error(f"{where}: '{perm}' is high-risk and needs permission_details.{perm}.reason")
    if "access_filesystem" in perms:
        paths = (details.get("access_filesystem") or {}).get("paths") or []
        if not paths:
            p.error(f"{where}: access_filesystem needs permission_details.access_filesystem.paths")
        for item in paths:
            path = str((item or {}).get("path", ""))
            if not FS_PATH.match(path) or ".." in path.split("/") or path == "$HOME":
                p.error(f"{where}: access_filesystem path {path!r} is not allowed")
    for h in e.get("hooks") or []:
        need = HOOKS.get(h)
        if need is None:
            p.error(f"{where}: unknown hook {h!r}")
        elif need not in perms:
            p.error(f"{where}: hook {h} needs the {need} permission")
    for dep in e.get("dependencies") or []:
        if isinstance(dep, dict) and dep.get("id") == pid:
            p.error(f"{where}: a plugin cannot depend on itself")
    if submission:
        for key in CHANNEL_FIELDS:
            if key in e:
                p.error(f"{where}: '{key}' is decided by maintainers and must not be in a submission")
        return
    if e.get("channel") == "official":
        if e.get("verification") != "reviewed":
            p.error(f"{where}: official plugins must be reviewed")
        if m and m.group(1).lower() not in OFFICIAL_PUBLISHERS:
            p.error(f"{where}: {m.group(1)} is not an official publisher (policies/permissions.json)")


def catalog_rules(doc, where: str, p: Problems, channel: str | None) -> list[dict]:
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("plugins"), list):
        p.error(f"{where}: must be an object with schema_version 1 and a plugins list")
        return []
    if channel and doc.get("channel") != channel:
        p.error(f"{where}: 'channel' must be {channel!r}")
    out = []
    for i, e in enumerate(doc["plugins"]):
        label = f"{where}[{i}] {e.get('id', '?') if isinstance(e, dict) else '?'}"
        entry_rules(e, label, p)
        if channel and isinstance(e, dict) and e.get("channel") != channel:
            p.error(f"{label}: channel must be {channel!r} in this file")
        out.append(e)
    return out


def duplicates(entries: list[dict], p: Problems, where: str) -> None:
    seen: dict[str, int] = {}
    for e in entries:
        if isinstance(e, dict):
            seen[e.get("id", "")] = seen.get(e.get("id", ""), 0) + 1
    for pid, n in seen.items():
        if n > 1:
            p.error(f"{where}: duplicate plugin id {pid} ({n} entries)")


# ------------------------------------------------------------------------------------------- network
class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if parts.scheme != "https" or (parts.hostname or "").lower() not in DOWNLOAD_HOSTS:
            raise urllib.error.HTTPError(newurl, code, f"redirect to a host that is not allowed: {parts.hostname}",
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, accept: str, timeout: float = 30.0):
    parts = urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() not in DOWNLOAD_HOSTS:
        raise ValueError(f"refusing to fetch {url}")
    headers = {"User-Agent": USER_AGENT, "Accept": accept, "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN")           # read-only workflow token: only raises the rate limit
    if token and parts.hostname == "api.github.com":
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(_CheckedRedirect())
    last: Exception | None = None
    for attempt in range(3):
        try:
            return opener.open(urllib.request.Request(url, headers=headers), timeout=timeout)
        except urllib.error.HTTPError as e:
            if e.code < 500:
                raise
            last = e
        except (urllib.error.URLError, OSError) as e:
            last = e
        time.sleep(2 ** attempt)
    raise last  # type: ignore[misc]


def api_json(url: str):
    with _open(url, "application/vnd.github+json") as r:
        return json.loads(r.read(5 * 1024 * 1024))


def download_asset(owner: str, repo: str, tag: str, asset_name: str, p: Problems) -> tuple[bytes, dict] | None:
    base = f"https://api.github.com/repos/{quote(owner)}/{quote(repo)}"
    try:
        info = api_json(f"{base}")
        if info.get("private"):
            p.error(f"{owner}/{repo} is private; plugins must come from public repositories")
        if str(info.get("owner", {}).get("login", "")).lower() != owner.lower():
            p.error(f"{owner}/{repo}: GitHub reports owner {info.get('owner', {}).get('login')!r}")
        if info.get("archived"):
            p.warn(f"{owner}/{repo} is archived")
        rel = api_json(f"{base}/releases/tags/{quote(tag, safe='')}")
    except urllib.error.HTTPError as e:
        p.error(f"GitHub: {e.code} for {owner}/{repo} release {tag!r} (does the public release exist?)")
        return None
    except (urllib.error.URLError, OSError, ValueError) as e:
        p.error(f"GitHub not reachable: {e}")
        return None
    if rel.get("tag_name") != tag:
        p.error(f"release tag mismatch: {rel.get('tag_name')!r} != {tag!r}")
    if rel.get("draft"):
        p.error("the release is a draft")
    if rel.get("prerelease"):
        p.warn("the release is marked as a pre-release")
    if rel.get("immutable") is True:
        p.note("Release is immutable (assets cannot be replaced).")
    else:
        p.warn("the release is not marked immutable on GitHub: its asset could be replaced later. Termora "
               "still verifies the SHA-256 pinned in the catalog.")
    assets = [a for a in rel.get("assets") or [] if a.get("name") == asset_name]
    if len(assets) != 1:
        names = ", ".join(a.get("name", "?") for a in rel.get("assets") or []) or "none"
        p.error(f"asset {asset_name!r} not found in release {tag!r} (assets: {names})")
        return None
    asset = assets[0]
    if asset.get("state") != "uploaded":
        p.error(f"asset state is {asset.get('state')!r}")
    if int(asset.get("size") or 0) > LIMITS["max_archive_bytes"]:
        p.error(f"asset is larger than {LIMITS['max_archive_bytes']} bytes")
        return None
    try:
        with _open(f"{base}/releases/assets/{int(asset['id'])}", "application/octet-stream", 120) as r:
            data = r.read(LIMITS["max_archive_bytes"] + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        p.error(f"download failed: {e}")
        return None
    if len(data) > LIMITS["max_archive_bytes"]:
        p.error("asset is too large")
        return None
    return data, asset


def check_package(data: bytes, expect: dict, p: Problems, where: str) -> dict | None:
    """ZIP structure + manifest consistency (no extraction, nothing executed)."""
    digest = hashlib.sha256(data).hexdigest()
    rel = expect.get("release") or {}
    if digest != rel.get("sha256"):
        p.error(f"{where}: SHA-256 mismatch: the asset is {digest}, the entry says {rel.get('sha256')}")
    else:
        p.note(f"SHA-256 verified: {digest}")
    if rel.get("size") and rel["size"] != len(data):
        p.error(f"{where}: size mismatch: asset {len(data)} bytes, entry {rel['size']}")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        p.error(f"{where}: the asset is not a valid ZIP archive")
        return None
    with zf:
        infos = zf.infolist()
        if len(infos) > LIMITS["max_files"]:
            p.error(f"{where}: more than {LIMITS['max_files']} files")
        names = set()
        total = 0
        for i in infos:
            n = i.filename.replace("\\", "/")
            pp = PurePosixPath(n)
            if pp.is_absolute() or ".." in pp.parts or (pp.parts and pp.parts[0].endswith(":")):
                p.error(f"{where}: unsafe path in archive: {i.filename}")
            if ((i.external_attr >> 16) & 0o170000) == 0o120000:
                p.error(f"{where}: symbolic link in archive: {i.filename}")
            if i.file_size > LIMITS["max_file_bytes"]:
                p.error(f"{where}: {i.filename} is larger than {LIMITS['max_file_bytes']} bytes")
            if i.flag_bits & 0x1:
                p.error(f"{where}: encrypted entry {i.filename}")
            total += i.file_size
            names.add(n)
        if total > LIMITS["max_archive_bytes"] * 3:
            p.error(f"{where}: too large when extracted ({total} bytes)")
        prefix = ""
        if MANIFEST_NAME not in names:
            tops = {n.split("/", 1)[0] for n in names}
            if len(tops) == 1 and f"{next(iter(tops))}/{MANIFEST_NAME}" in names:
                prefix = next(iter(tops)) + "/"
            else:
                p.error(f"{where}: {MANIFEST_NAME} must be at the root of the ZIP (or in its only folder)")
                return None
        try:
            manifest = json.loads(zf.read(prefix + MANIFEST_NAME).decode("utf-8-sig"))
        except (KeyError, ValueError, UnicodeDecodeError) as e:
            p.error(f"{where}: manifest unreadable: {e}")
            return None
        entry = manifest.get("entry", "")
        if not isinstance(entry, str) or not entry.endswith(".py") or prefix + entry not in names:
            p.error(f"{where}: manifest entry file {entry!r} is missing")
    for key in ("id", "version", "api_version"):
        if manifest.get(key) != expect.get(key):
            p.error(f"{where}: manifest {key} {manifest.get(key)!r} != entry {expect.get(key)!r}")
    if sorted(manifest.get("permissions") or []) != sorted(expect.get("permissions") or []):
        p.error(f"{where}: manifest permissions {sorted(manifest.get('permissions') or [])} differ from the "
                f"entry {sorted(expect.get('permissions') or [])}")
    if sorted(manifest.get("hooks") or []) != sorted(expect.get("hooks") or []):
        p.error(f"{where}: manifest hooks differ from the entry")
    return manifest


SCAN_PATTERNS = [
    (r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b|\bos\.exec|\bos\.spawn", "starts other programs"),
    (r"\bctypes\b|\bcffi\b", "native code access (can bypass in-process guards)"),
    (r"\beval\s*\(|\bexec\s*\(|\bcompile\s*\(|__import__\s*\(|importlib", "dynamic code execution"),
    (r"\bsocket\b|\burllib\b|\bhttp\.client\b|\brequests\b", "network access"),
    (r"base64\.b64decode|codecs\.decode|zlib\.decompress|marshal\.loads|pickle\.loads", ("decoding / "
     "deserialising data (check for hidden code)")),
    (r"keyring|[~/\'\"]\.ssh\b|id_rsa|id_ed25519|known_hosts|Credential|APPDATA|LOCALAPPDATA", ("touches credentials or "
     "user configuration paths")),
    (r"shutil\.rmtree|os\.remove|os\.unlink|Path\([^)]*\)\.unlink", "deletes files"),
]


def scan_package(data: bytes, p: Problems) -> None:
    """ADVISORY pattern scan. Findings are reviewer hints, not verdicts."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for i in zf.infolist():
            name = i.filename
            if name.endswith((".pyc", ".pyd", ".so", ".dll", ".exe")):
                p.warn(f"advisory: binary file {name} (cannot be reviewed as source)")
                continue
            if not name.endswith(".py") or i.file_size > 2 * 1024 * 1024:
                continue
            text = zf.read(i).decode("utf-8", "replace")
            for pattern, what in SCAN_PATTERNS:
                hits = [n + 1 for n, line in enumerate(text.splitlines()) if re.search(pattern, line)]
                if hits:
                    p.warn(f"advisory: {name}: {what} (lines {', '.join(map(str, hits[:8]))})")


# ------------------------------------------------------------------------------------------- commands
def cmd_validate_catalog(_args) -> int:
    p = Problems()
    all_entries = []
    for name, channel in (("official.json", "official"), ("community.json", "community")):
        doc = load_json(CATALOG_DIR / name)
        schema_check(doc, "catalog.schema.json", name, p)
        all_entries += catalog_rules(doc, name, p, channel)
    duplicates(all_entries, p, "official.json + community.json")
    index = load_json(CATALOG_DIR / "index.json")
    schema_check(index, "catalog.schema.json", "index.json", p)
    entries = catalog_rules(index, "index.json", p, None)
    duplicates(entries, p, "index.json")
    expected = build_index(load_json(CATALOG_DIR / "official.json"), load_json(CATALOG_DIR / "community.json"))
    if strip_generated(index) != strip_generated(expected):
        p.error("index.json is out of date: run `python tools/registry_tools.py build-catalog`")
    for sub in sorted((ROOT / "submissions").glob("*.json")):
        p.note(f"pending submission: {sub.name}")
    p.note(f"{len(entries)} plugin(s) in index.json")
    return p.report("Catalog validation")


def existing_entries() -> dict[str, dict]:
    out = {}
    for name in ("official.json", "community.json"):
        for e in load_json(CATALOG_DIR / name).get("plugins", []):
            if isinstance(e, dict):
                out[e.get("id")] = e
    return out


def cmd_validate_submission(args) -> int:
    p = Problems()
    for f in args.files:
        path = Path(f)
        where = path.name
        if path.parent.name != "submissions" or path.suffix != ".json":
            p.error(f"{where}: submissions must be files in submissions/")
            continue
        sub = load_json(path)
        schema_check(sub, "submission.schema.json", where, p)
        entry_rules(sub, where, p, submission=True)
        if isinstance(sub, dict) and path.stem != sub.get("id"):
            p.error(f"{where}: file name must be <id>.json ({sub.get('id')}.json)")
        current = existing_entries().get(sub.get("id")) if isinstance(sub, dict) else None
        if current:
            if current.get("channel") == "official":
                p.error(f"{where}: {sub['id']} is an Official plugin; community submissions cannot update it")
            if str(current.get("repository", "")).rstrip("/").lower() != str(sub.get("repository", "")).rstrip(
                    "/").lower():
                p.error(f"{where}: {sub['id']} is already registered from {current.get('repository')}; an update "
                        "must come from the same repository")
            if version_key(sub.get("version", "")) <= version_key(current.get("version", "")):
                p.error(f"{where}: version {sub.get('version')} must be higher than the published "
                        f"{current.get('version')}")
            added = sorted(set(sub.get("permissions") or []) - set(current.get("permissions") or []))
            if added:
                p.warn(f"{where}: requests NEW permissions {added}; users will be asked to approve them again")
        if args.download and isinstance(sub, dict) and not p.errors:
            m = REPO.match(str(sub.get("repository", "")))
            rel = sub.get("release") or {}
            got = download_asset(m.group(1), m.group(2), rel.get("tag", ""), rel.get("asset", ""), p) if m else None
            if got:
                data, asset = got
                check_package(data, sub, p, where)
                if asset.get("digest") and asset["digest"] != f"sha256:{rel.get('sha256')}":
                    p.error(f"{where}: GitHub reports asset digest {asset['digest']}")
                scan_package(data, p)
    return p.report("Submission validation")


def cmd_validate_release(args) -> int:
    p = Problems()
    m = REPO.match(args.repository)
    if not m:
        p.error("--repository must be https://github.com/<owner>/<repo>")
        return p.report("Release validation")
    expect = load_json(Path(args.manifest_of)) if args.manifest_of else {}
    expect.setdefault("release", {})
    expect["release"].update({"tag": args.tag, "asset": args.asset, "sha256": args.sha256})
    got = download_asset(m.group(1), m.group(2), args.tag, args.asset, p)
    if got:
        data, _asset = got
        if args.manifest_of:
            check_package(data, expect, p, args.asset)
        else:
            digest = hashlib.sha256(data).hexdigest()
            (p.note if digest == args.sha256 else p.error)(f"SHA-256 of {args.asset}: {digest}")
        scan_package(data, p)
    return p.report("Release validation")


def cmd_verify_all(_args) -> int:
    """Re-download every published package and check it still matches its entry (a replaced release asset
    shows up here; Termora itself refuses it because the SHA-256 no longer matches)."""
    p = Problems()
    for e in load_json(CATALOG_DIR / "index.json").get("plugins", []):
        if not isinstance(e, dict) or e.get("status") == "blocked":
            continue
        m = REPO.match(str(e.get("repository", "")))
        rel = e.get("release") or {}
        if not m:
            p.error(f"{e.get('id')}: invalid repository")
            continue
        got = download_asset(m.group(1), m.group(2), rel.get("tag", ""), rel.get("asset", ""), p)
        if got:
            check_package(got[0], e, p, f"{e.get('id')} {e.get('version')}")
    return p.report("Published package verification")


def build_index(official: dict, community: dict) -> dict:
    plugins = sorted(official.get("plugins", []) + community.get("plugins", []), key=lambda e: e.get("id", ""))
    counts = {"total": len(plugins),
              "official": sum(1 for e in plugins if e.get("channel") == "official"),
              "community": sum(1 for e in plugins if e.get("channel") == "community"),
              "reviewed": sum(1 for e in plugins if e.get("verification") == "reviewed"),
              "deprecated": sum(1 for e in plugins if e.get("status") == "deprecated"),
              "blocked": sum(1 for e in plugins if e.get("status") == "blocked")}
    return {"schema_version": 1, "registry": "Tanvir-yzu/Termora-Plugin-Registry",
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "counts": counts, "plugins": plugins}


def strip_generated(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k != "generated_at"}


def write_json(path: Path, doc) -> None:
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", "utf-8")


def cmd_build_catalog(args) -> int:
    index = build_index(load_json(CATALOG_DIR / "official.json"), load_json(CATALOG_DIR / "community.json"))
    current = load_json(CATALOG_DIR / "index.json") if (CATALOG_DIR / "index.json").exists() else {}
    if strip_generated(current) == strip_generated(index):
        print("index.json is up to date")
        return 0
    if args.check:
        print("::error::index.json is out of date")
        return 1
    write_json(CATALOG_DIR / "index.json", index)
    print(f"index.json written ({index['counts']['total']} plugins)")
    return 0


def cmd_promote(args) -> int:
    path = Path(args.submission)
    sub = load_json(path)
    p = Problems()
    entry_rules(sub, path.name, p, submission=True)
    if p.errors:
        return p.report("Promote")
    community = load_json(CATALOG_DIR / "community.json")
    plugins = [e for e in community["plugins"] if e.get("id") != sub["id"]]
    entry = dict(sub)
    entry.update({"channel": "community", "verification": args.verification, "status": "active",
                  "updated_at": datetime.now(UTC).strftime("%Y-%m-%d")})
    plugins.append(entry)
    community["plugins"] = sorted(plugins, key=lambda e: e["id"])
    write_json(CATALOG_DIR / "community.json", community)
    path.unlink()
    print(f"{sub['id']} {sub['version']} added to community.json ({args.verification}); submission removed. "
          "Now run build-catalog and commit.")
    return 0


def cmd_sha256(args) -> int:
    for f in args.files:
        h = hashlib.sha256(Path(f).read_bytes()).hexdigest()
        print(f"{h}  {f}")
    return 0


def cmd_scan(args) -> int:
    p = Problems()
    for f in args.files:
        scan_package(Path(f).read_bytes(), p)
    p.report("Advisory scan (not a security review)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="registry checkout to check (default: the folder above tools/)")
    ap.add_argument("--policy-root", help="read schemas/ and policies/ from here instead of --root")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("verify-all", help="download and re-verify every published package").set_defaults(
        fn=cmd_verify_all)
    sp.add_parser("validate-catalog").set_defaults(fn=cmd_validate_catalog)
    s = sp.add_parser("validate-submission")
    s.add_argument("files", nargs="+")
    s.add_argument("--download", action="store_true", help="download the release asset and inspect it")
    s.set_defaults(fn=cmd_validate_submission)
    s = sp.add_parser("validate-release")
    s.add_argument("--repository", required=True)
    s.add_argument("--tag", required=True)
    s.add_argument("--asset", required=True)
    s.add_argument("--sha256", required=True)
    s.add_argument("--manifest-of", help="catalog/submission entry to compare the package manifest with")
    s.set_defaults(fn=cmd_validate_release)
    s = sp.add_parser("build-catalog")
    s.add_argument("--check", action="store_true")
    s.set_defaults(fn=cmd_build_catalog)
    s = sp.add_parser("promote")
    s.add_argument("submission")
    s.add_argument("--verification", choices=("reviewed", "unreviewed"), required=True)
    s.set_defaults(fn=cmd_promote)
    s = sp.add_parser("sha256")
    s.add_argument("files", nargs="+")
    s.set_defaults(fn=cmd_sha256)
    s = sp.add_parser("scan")
    s.add_argument("files", nargs="+")
    s.set_defaults(fn=cmd_scan)
    args = ap.parse_args(argv)
    if args.root or args.policy_root:
        set_root(Path(args.root) if args.root else ROOT, Path(args.policy_root) if args.policy_root else None)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
