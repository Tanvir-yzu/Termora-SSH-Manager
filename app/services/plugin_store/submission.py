"""Developer Center helpers: inspect a plugin package, generate a registry submission, check submission status.

Nothing here executes plugin code. ``inspect_package`` runs the same checks Termora applies before installing,
plus an ADVISORY pattern scan that tells authors and reviewers where to look. The scan is not a security
verdict.
"""
from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from app.core.errors import ValidationError
from app.plugins import manifest as mf
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.package_verifier import _extra_zip_checks, sha256_file
from app.services.plugin_store.registry_config import RegistryConfig

SCAN_PATTERNS = [
    (r"\bsubprocess\b|\bos\.system\b|\bos\.popen\b|\bos\.exec|\bos\.spawn", "starts other programs"),
    (r"\bctypes\b|\bcffi\b", "native code access"),
    (r"\beval\s*\(|\bexec\s*\(|__import__\s*\(|\bimportlib\b", "dynamic code execution"),
    (r"\bsocket\b|\burllib\b|\bhttp\.client\b|\brequests\b", "network access"),
    (r"base64\.b64decode|zlib\.decompress|marshal\.loads|pickle\.loads", "decodes / deserialises data"),
    (r"keyring|[~/\'\"]\.ssh\b|id_rsa|id_ed25519|known_hosts|LOCALAPPDATA|APPDATA", "touches credentials or user config"),
    (r"shutil\.rmtree|os\.remove|os\.unlink|\.unlink\(", "deletes files"),
]


@dataclass
class PackageReport:
    ok: bool
    manifest: mf.Manifest | None = None
    sha256: str = ""
    size: int = 0
    files: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    advisory: list[str] = field(default_factory=list)


def scan_sources(zf: zipfile.ZipFile) -> list[str]:
    out = []
    for info in zf.infolist():
        name = info.filename
        if name.endswith((".pyc", ".pyd", ".so", ".dll", ".exe")):
            out.append(f"{name}: binary file (cannot be reviewed as source)")
            continue
        if not name.endswith(".py") or info.file_size > 2 * 1024 * 1024:
            continue
        text = zf.read(info).decode("utf-8", "replace").splitlines()
        for pattern, what in SCAN_PATTERNS:
            hits = [i + 1 for i, line in enumerate(text) if re.search(pattern, line)]
            if hits:
                out.append(f"{name}: {what} (line {', '.join(map(str, hits[:6]))})")
    return out


def inspect_package(path: Path) -> PackageReport:
    path = Path(path)
    rep = PackageReport(ok=False)
    if path.is_dir():
        try:
            rep.manifest = mf.load_dir(path)
            rep.files = sorted(p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file())
            rep.ok = True
        except ValidationError as e:
            rep.errors.append(e.user_message)
        rep.warnings.append("This is a folder. Zip it (the manifest at the root of the ZIP) to compute the SHA-256 "
                            "for the registry.")
        _manifest_warnings(rep)
        return rep
    try:
        rep.size = path.stat().st_size
        rep.sha256 = sha256_file(path)
        m, members = mf.inspect_zip(path)
        _extra_zip_checks(path)
        rep.manifest = m
        rep.files = sorted(i.filename for i in members if not i.filename.endswith("/"))
        with zipfile.ZipFile(path) as zf:
            rep.advisory = scan_sources(zf)
        rep.ok = True
    except ValidationError as e:
        rep.errors.append(e.user_message)
    except (OSError, zipfile.BadZipFile) as e:
        rep.errors.append(str(e))
    _manifest_warnings(rep)
    return rep


def _manifest_warnings(rep: PackageReport) -> None:
    m = rep.manifest
    if m is None:
        return
    if m.contributes.get("settings_page") and "register_settings" not in m.permissions:
        rep.warnings.append("The manifest has a settings page but does not request 'register_settings'. The "
                            "registry requires it for new plugins.")
    for perm in m.permissions:
        if perm in mf.SENSITIVE_PERMISSIONS and not m.reason(perm):
            rep.warnings.append(f"'{perm}' is a sensitive permission. Explain it in "
                                f"permission_details.{perm}.reason (the registry requires a reason).")
    if any(f.endswith(".pyc") or "__pycache__" in f for f in rep.files):
        rep.warnings.append("Remove __pycache__ / .pyc files from the package.")


def validate_manifest_text(text: str) -> mf.Manifest:
    return mf.parse(text)


def build_submission(m: mf.Manifest, *, sha256: str, size: int, repository: str, tag: str, asset: str,
                     publisher_name: str, category: str, tags: list[str], license_name: str, platforms: list[str],
                     changelog: str = "", icon: str = "", min_termora_version: str = "1.0.0") -> dict:
    """A ``submissions/<id>.json`` document, validated with the same rules the registry and Termora use."""
    owner, _repo = cs.parse_repository(repository.strip())
    sub = {
        "id": m.id, "name": m.name, "description": m.description or m.name, "version": m.version,
        "author": m.author or publisher_name or owner,
        "publisher": {"name": publisher_name or m.author or owner, "github": owner},
        "repository": repository.strip().rstrip("/"),
        "release": {"tag": tag.strip(), "asset": asset.strip(), "sha256": sha256, "size": size},
        "category": category, "tags": tags, "icon": icon.strip(), "screenshots": [],
        "changelog": changelog.strip(), "license": license_name.strip(),
        "min_termora_version": min_termora_version, "api_version": m.api_version, "platforms": platforms,
        "permissions": m.permissions, "hooks": m.hooks, "dependencies": [],
    }
    if m.permission_details:
        sub["permission_details"] = m.permission_details
    if m.homepage.startswith("https://"):
        sub["homepage"] = m.homepage
    cs.validate_entry({**sub, "channel": "community", "verification": "unreviewed"})
    return sub


def submission_json(sub: dict) -> str:
    return json.dumps(sub, indent=2, ensure_ascii=False) + "\n"


def submission_status(client, registry: RegistryConfig, github_user: str, cancel=None) -> list[dict]:
    """Pull requests of ``github_user`` in the registry repository (GitHub search API, anonymous)."""
    user = github_user.strip()
    if not re.match(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$", user):
        raise ValidationError("Enter a valid GitHub user name.")
    data = client.get_json(registry.pulls_search_url(user), hosts=registry.catalog_hosts, cancel=cancel)
    out = []
    for item in (data.get("items") or [])[:30] if isinstance(data, dict) else []:
        pr = item.get("pull_request") or {}
        state = "merged" if pr.get("merged_at") else str(item.get("state") or "")
        out.append({"number": item.get("number"), "title": str(item.get("title") or "")[:200], "state": state,
                    "url": str(item.get("html_url") or ""), "updated_at": str(item.get("updated_at") or ""),
                    "labels": [str(lb.get("name")) for lb in item.get("labels") or [] if isinstance(lb, dict)]})
    return out
