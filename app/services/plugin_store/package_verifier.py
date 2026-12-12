"""Verify a downloaded plugin package against its registry entry. Nothing is extracted or executed here.

Order (each step can reject the package):
1. SHA-256 of the downloaded bytes == the digest pinned in the catalog (constant-time compare); the size
   matches when the catalog states one.
2. ZIP structure (``app.plugins.manifest.inspect_zip``): manifest present, entry file present, no absolute
   paths, no ``..``, no drive letters, no symlinks, file count / size / extracted-size limits. Additionally:
   no encrypted members, no duplicate names, no backslash or control characters in names.
3. The package manifest is validated by the normal plugin validator, then compared with the entry:
   ``id``, ``version``, ``api_version``, ``permissions``, ``hooks`` and the requested folders must be the same.
   Metadata inside the package is never trusted on its own.
4. Compatibility: plugin API, minimum Termora version, platform; dependencies are installed.
"""
from __future__ import annotations

import hashlib
import hmac
import zipfile
from dataclasses import dataclass
from pathlib import Path

from app.core.errors import ValidationError
from app.plugins import manifest as mf
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.errors import (
    IncompatibleError,
    IntegrityError,
    InvalidDataError,
)


@dataclass
class VerifiedPackage:
    path: Path
    sha256: str
    manifest: mf.Manifest


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(folder: Path) -> str:
    """Digest of an installed plugin folder (relative paths + file contents), used by Repair."""
    folder = Path(folder)
    h = hashlib.sha256()
    for p in sorted(x for x in folder.rglob("*") if x.is_file() and "__pycache__" not in x.parts):
        rel = p.relative_to(folder).as_posix()
        h.update(rel.encode("utf-8") + b"\x00" + bytes.fromhex(sha256_file(p)) + b"\x00")
    return h.hexdigest()


def _extra_zip_checks(path: Path) -> None:
    with zipfile.ZipFile(path) as zf:
        seen: set[str] = set()
        for info in zf.infolist():
            name = info.filename
            if info.flag_bits & 0x1:
                raise IntegrityError(f"Encrypted file in the package: {name}")
            if "\\" in name or any(ord(c) < 32 for c in name):
                raise IntegrityError(f"Invalid file name in the package: {name!r}")
            key = name.lower()
            if key in seen:
                raise IntegrityError(f"Duplicate file in the package: {name}")
            seen.add(key)


def verify_package(path: Path, entry: cs.CatalogEntry, *, digest: str | None = None) -> VerifiedPackage:
    path = Path(path)
    actual = digest or sha256_file(path)
    if not hmac.compare_digest(actual, entry.sha256):
        raise IntegrityError(f"SHA-256 mismatch: the downloaded package is {actual[:16]}…, the registry pins "
                             f"{entry.sha256[:16]}…. The package was not installed.")
    size = path.stat().st_size
    if entry.size and size != entry.size:
        raise IntegrityError(f"Size mismatch: {size} bytes downloaded, the registry says {entry.size}.")
    try:
        m, _members = mf.inspect_zip(path)
        _extra_zip_checks(path)
    except ValidationError as e:
        raise InvalidDataError(f"Invalid plugin package: {e.user_message}") from None
    check_manifest_matches(m, entry)
    return VerifiedPackage(path, actual, m)


def check_manifest_matches(m: mf.Manifest, entry: cs.CatalogEntry) -> None:
    diffs = []
    if m.id != entry.id:
        diffs.append(f"id {m.id} ≠ {entry.id}")
    if m.version != entry.version:
        diffs.append(f"version {m.version} ≠ {entry.version}")
    if m.api_version != entry.api_version:
        diffs.append(f"api_version {m.api_version} ≠ {entry.api_version}")
    if sorted(m.permissions) != sorted(entry.permissions):
        diffs.append(f"permissions {sorted(m.permissions)} ≠ {sorted(entry.permissions)}")
    if sorted(m.hooks) != sorted(entry.hooks):
        diffs.append(f"hooks {sorted(m.hooks)} ≠ {sorted(entry.hooks)}")
    reg_paths = (entry.permission_details.get("access_filesystem") or {}).get("paths") or []
    if sorted(map(repr, m.filesystem_paths)) != sorted(map(repr, reg_paths)):
        diffs.append("requested folders differ")
    if diffs:
        raise IntegrityError("The package does not match its registry entry: " + "; ".join(diffs) + ".")


def check_compatible(entry: cs.CatalogEntry, termora_version: str, platform: str,
                     installed_versions: dict[str, str]) -> None:
    problems = cs.compatibility_problems(entry, termora_version, platform)
    for dep in entry.dependencies:
        have = installed_versions.get(dep["id"])
        if have is None:
            problems.append(f"needs the plugin {dep['id']} (install it first)")
        elif cs.compare_versions(have, dep["min_version"]) < 0:
            problems.append(f"needs {dep['id']} {dep['min_version']} or newer (installed: {have})")
    if problems:
        raise IncompatibleError(f"{entry.name} " + "; ".join(problems) + ".")
