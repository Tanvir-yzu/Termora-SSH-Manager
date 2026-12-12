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

    def commit(self, m: mf.Manifest, staging: Path, keep_previous: bool = False) -> Path:
        """Swap the staged folder in place of the installed one. With ``keep_previous`` the replaced version
        is kept in ``previous/<id>`` (for rollback) instead of being deleted."""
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
        if keep_previous and backup.exists():
            prev = self.previous_folder(m.id)
            shutil.rmtree(prev, ignore_errors=True)
            prev.parent.mkdir(parents=True, exist_ok=True)
            try:
                backup.rename(prev)
            except OSError as e:
                log.warning("Could not keep the previous version of %s: %s", m.id, e)
        shutil.rmtree(backup, ignore_errors=True)
        return target

    def discard(self, staging: Path) -> None:
        shutil.rmtree(staging, ignore_errors=True)

    # -- previous version (rollback) ----------------------------------------------------------------------
    def previous_folder(self, plugin_id: str) -> Path:
        return self.root / "previous" / plugin_id

    def previous_manifest(self, plugin_id: str) -> mf.Manifest | None:
        prev = self.previous_folder(plugin_id)
        if not prev.is_dir():
            return None
        try:
            return mf.load_dir(prev)
        except ValidationError as e:
            log.warning("Previous version of %s is unusable: %s", plugin_id, e)
            return None

    def rollback(self, plugin_id: str) -> mf.Manifest:
        """Swap the installed version with the kept previous one (the current one becomes "previous", so a
        rollback can itself be undone). Raises ValidationError when there is nothing valid to roll back to."""
        m = self.previous_manifest(plugin_id)
        if m is None or m.id != plugin_id:
            raise ValidationError("There is no previous version to roll back to.")
        target, prev = self.folder(plugin_id), self.previous_folder(plugin_id)
        swap = self.installed_dir / f".{plugin_id}.swap"
        shutil.rmtree(swap, ignore_errors=True)
        if target.exists():
            target.rename(swap)
        try:
            prev.rename(target)
        except OSError:
            if swap.exists():
                swap.rename(target)
            raise
        if swap.exists():
            swap.rename(prev)
        return m

    def drop_previous(self, plugin_id: str) -> None:
        shutil.rmtree(self.previous_folder(plugin_id), ignore_errors=True)

    def remove_files(self, plugin_id: str, keep_data: bool = False) -> None:
        shutil.rmtree(self.folder(plugin_id), ignore_errors=True)
        self.drop_previous(plugin_id)
        if not keep_data:
            shutil.rmtree(self.data_dir(plugin_id), ignore_errors=True)
