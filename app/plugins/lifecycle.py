"""PluginLifecycleManager: install (ZIP or bundled folder), upgrade, uninstall — file system side.

Installation never executes plugin code. A ZIP is validated without extracting (manifest, sizes, paths),
extracted into a temporary folder with every target checked to stay inside it, validated again, and only
then swapped in. A failed install leaves the previous version untouched.
"""
from __future__ import annotations

import logging
import shutil
import zipfile
from pathlib import Path

from app.core.errors import ValidationError
from app.plugins import manifest as mf

log = logging.getLogger("termora.plugins")


class PluginLifecycleManager:
    def __init__(self, root: Path, bundled: Path | None):
        self.root = Path(root)
        self.installed_dir = self.root / "installed"
        self.data_root = self.root / "data"
        self.bundled = Path(bundled) if bundled else None
        self.installed_dir.mkdir(parents=True, exist_ok=True)
        self.data_root.mkdir(parents=True, exist_ok=True)

    def folder(self, plugin_id: str) -> Path:
        return self.installed_dir / plugin_id

    def data_dir(self, plugin_id: str) -> Path:
        return self.data_root / plugin_id

    # -- discovery ----------------------------------------------------------------------------------------
    def discover(self) -> list[tuple[mf.Manifest, Path]]:
        """Plugins shipped with Termora (resources/plugins/<folder>) that can be installed."""
        out = []
        if self.bundled and self.bundled.is_dir():
            for d in sorted(self.bundled.iterdir()):
                if (d / mf.MANIFEST_NAME).is_file():
                    try:
                        out.append((mf.load_dir(d), d))
                    except ValidationError as e:
                        log.warning("Bundled plugin %s is invalid: %s", d.name, e)
        return out

    # -- install ------------------------------------------------------------------------------------------
    def stage_zip(self, archive: Path) -> tuple[mf.Manifest, Path]:
        m, members = mf.inspect_zip(archive)
        prefix = mf.archive_root(archive)
        staging = self.installed_dir / f".{m.id}.staging"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        base = staging.resolve()
        try:
            with zipfile.ZipFile(archive) as zf:
                for info in members:
                    name = info.filename.replace("\\", "/")
                    if prefix and not name.startswith(prefix):
                        continue
                    rel = name[len(prefix):]
                    if not rel:
                        continue
                    target = (staging / rel).resolve()
                    if base not in target.parents and target != base:
                        raise ValidationError(f"Unsafe path in the archive: {info.filename}")
                    if name.endswith("/"):
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            staged = mf.load_dir(staging)
            if staged.id != m.id:
                raise ValidationError("The manifest changed during extraction.")
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return m, staging

    def stage_dir(self, folder: Path) -> tuple[mf.Manifest, Path]:
        m = mf.load_dir(folder)
        staging = self.installed_dir / f".{m.id}.staging"
        shutil.rmtree(staging, ignore_errors=True)
        shutil.copytree(folder, staging, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), symlinks=False)
        mf.load_dir(staging)
        return m, staging

    def commit(self, m: mf.Manifest, staging: Path) -> Path:
        """Swap the staged folder in place of the installed one."""
        target = self.folder(m.id)
        backup = self.installed_dir / f".{m.id}.old"
        shutil.rmtree(backup, ignore_errors=True)
        if target.exists():
            target.rename(backup)
        try:
            staging.rename(target)
        except OSError:
            if backup.exists():
                backup.rename(target)
            raise
        shutil.rmtree(backup, ignore_errors=True)
        return target

    def discard(self, staging: Path) -> None:
        shutil.rmtree(staging, ignore_errors=True)

    def remove_files(self, plugin_id: str, keep_data: bool = False) -> None:
        shutil.rmtree(self.folder(plugin_id), ignore_errors=True)
        if not keep_data:
            shutil.rmtree(self.data_dir(plugin_id), ignore_errors=True)
