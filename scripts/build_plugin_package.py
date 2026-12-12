#!/usr/bin/env python3
"""Build a reproducible plugin ZIP for a GitHub Release and print the catalog fields.

    python scripts/build_plugin_package.py resources/plugins/broadcast_command \
        --name broadcast-command --out dist/plugins [--repository https://github.com/Tanvir-yzu/Termora-SSH-Manager]

The ZIP is deterministic: files sorted, fixed timestamps (1980-01-01), fixed permissions. Left out: __pycache__,
.pyc, tests/ and TEST_RESULTS.txt. Building the same sources again, on any OS, gives a byte-identical file,
so the SHA-256 pinned in the registry can be reproduced by anyone (and by CI before uploading the asset).

Output: <out>/<name>-<version>.zip, and a JSON snippet with release.tag / asset / sha256 / size.
The manifest is validated with Termora's plugin validator before anything is written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.plugins import manifest as mf

FIXED_TIME = (1980, 1, 1, 0, 0, 0)
# Developer-only content never goes into a release ZIP (tests stay in the source folder).
SKIP_DIRS = {"__pycache__", ".git", ".mypy_cache", ".pytest_cache", "tests"}
SKIP_NAMES = {"TEST_RESULTS.txt", ".DS_Store", "Thumbs.db"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".zip"}
TEXT_SUFFIXES = {".py", ".json", ".md", ".txt", ".js", ".css", ".html", ".htm", ".svg", ".toml", ".cfg", ".ini",
                 ".yml", ".yaml", ".csv"}


def package_files(folder: Path) -> list[Path]:
    out = []
    # Sort by the relative POSIX path *string*: Path objects compare case-insensitively on Windows and
    # case-sensitively on Linux, which would put README.md and plugin.py in a different order (other bytes).
    for p in sorted(folder.rglob("*"), key=lambda x: x.relative_to(folder).as_posix()):
        rel = p.relative_to(folder)
        if (any(part in SKIP_DIRS for part in rel.parts) or p.suffix in SKIP_SUFFIXES or p.name in SKIP_NAMES
                or p.is_symlink()):
            continue
        if p.is_file():
            out.append(p)
    return out


def build(folder: Path, name: str, out_dir: Path) -> tuple[Path, mf.Manifest]:
    m = mf.load_dir(folder)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{name}-{m.version}.zip"
    tmp = target.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for p in package_files(folder):
            info = zipfile.ZipInfo(p.relative_to(folder).as_posix(), FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (0o100644 << 16)
            info.create_system = 3                          # "Unix": same bytes on every build machine
            # Text files get LF line endings, so a Windows checkout (core.autocrlf) builds the same bytes as CI.
            zf.writestr(info, p.read_bytes().replace(b"\r\n", b"\n") if p.suffix.lower() in TEXT_SUFFIXES
                        else p.read_bytes())
    tmp.replace(target)
    mf.inspect_zip(target)                                  # same checks Termora runs before installing
    return target, m


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--name", required=True, help="asset base name, e.g. broadcast-command")
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / "plugins")
    ap.add_argument("--tag-prefix", default="", help="release tag prefix, e.g. plugin-broadcast-command-v")
    args = ap.parse_args(argv)
    target, m = build(args.folder, args.name, args.out)
    data = target.read_bytes()
    info = {"id": m.id, "version": m.version, "release": {
        "tag": f"{args.tag_prefix or 'v'}{m.version}", "asset": target.name,
        "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}}
    print(json.dumps(info, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
