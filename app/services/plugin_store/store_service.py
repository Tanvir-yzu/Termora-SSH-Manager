"""PluginStoreService: the Plugin Store facade used by the UI.

Install / update workflow
=========================
``prepare()`` runs in a worker thread and never touches the installed plugins:

1. the entry is not blocked, and the community policy allows it on this computer,
2. it is compatible (plugin API, Termora version, platform, dependencies),
3. it may replace what is installed (same repository; a sideloaded ZIP is never replaced silently; no
   downgrades),
4. the pinned GitHub Release is resolved (exact tag, asset name, size, GitHub's digest),
5. the asset is downloaded (allow-listed hosts, size limit, cancellable, progress),
6. the package is verified (SHA-256, ZIP structure, manifest == registry entry).

The UI then shows the permission review (new / removed permissions, folders, sandbox status) and asks the user
to approve. ``commit()`` runs on the GUI thread: it stops the plugin, extracts into a staging folder (path
checks again), swaps folders atomically and keeps the previous version, records the install in SQLite in one
transaction (rolled back with the files on failure), applies the permission decisions, and restarts the plugin
only if it was enabled before. If an updated plugin then fails to start, the previous version is restored
automatically. A new plugin is never started until the user enables it.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import config
from app.core.errors import ValidationError
from app.plugins import sandbox as sb
from app.plugins.registry import InstalledPlugin
from app.services.plugin_store import catalog_schema as cs
from app.services.plugin_store.cache_manager import CacheManager
from app.services.plugin_store.catalog_client import CatalogClient, CatalogResult
from app.services.plugin_store.download_manager import Download, DownloadManager
from app.services.plugin_store.errors import BlockedError, IntegrityError
from app.services.plugin_store.github_client import GitHubClient
from app.services.plugin_store.package_verifier import (
    VerifiedPackage,
    check_compatible,
    tree_digest,
    verify_package,
)
from app.services.plugin_store.registry_config import RegistryConfig, parse_registry_url
from app.services.plugin_store.release_client import ReleaseAsset, ReleaseClient
from app.services.plugin_store.repository import Source, StoreInstall, StoreRepository

log = logging.getLogger("termora.plugin_store")

POLICIES = {
    "block": "Block community plugins (recommended without an OS sandbox)",
    "allow_reviewed": "Allow reviewed community plugins (I accept the risk)",
    "allow_all": "Allow all community plugins, also unreviewed (not recommended)",
}


@dataclass
class StoreItem:
    entry: cs.CatalogEntry
    installed: InstalledPlugin | None
    provenance: StoreInstall | None
    update_available: bool
    compat_problems: list[str]
    policy_block: str | None
    replace_block: str | None

    @property
    def installable(self) -> bool:
        return (not self.entry.blocked and not self.compat_problems and not self.policy_block
                and not self.replace_block)

    @property
    def installed_version(self) -> str:
        return self.installed.version if self.installed else ""


@dataclass
class PreparedPackage:
    entry: cs.CatalogEntry
    action: str                                  # install | update | reinstall | repair
    asset: ReleaseAsset
    download: Download
    verified: VerifiedPackage
    from_version: str
    added_permissions: list[str]
    removed_permissions: list[str]
    unchanged_permissions: list[str]
    needs_unsandboxed_ack: bool
    sandbox: sb.SandboxCapability
    warnings: list[str] = field(default_factory=list)

    @property
    def manifest(self):
        return self.verified.manifest

    def cleanup(self) -> None:
        self.download.cleanup()


class PluginStoreService:
    def __init__(self, ctx, plugins, cache_root: Path | None = None, registry: RegistryConfig | None = None):
        self.ctx = ctx
        self.plugins = plugins
        self.repo = StoreRepository(ctx.db)
        self.cache = CacheManager(self.repo, cache_root or (config.data_dir() / "plugins" / "store-cache"))
        self._fixed_registry = registry
        self.catalog: cs.Catalog | None = None
        self.last_result: CatalogResult | None = None
        self._lock = threading.Lock()
        self.reconfigure()
        DownloadManager(self.client, self.cache, self.max_bytes).purge()
        plugins.start_policy = self.start_policy

    # -- configuration ------------------------------------------------------------------------------------
    @property
    def max_bytes(self) -> int:
        from app.plugins.manifest import MAX_ARCHIVE_BYTES
        mb = int(self.ctx.settings.get("plugin_store_max_download_mb") or 20)
        return min(MAX_ARCHIVE_BYTES, max(1, mb) * 1024 * 1024)

    def reconfigure(self) -> None:
        """Re-read the registry URL / timeout from settings (an invalid URL falls back to the default)."""
        if self._fixed_registry is not None:
            self.registry = self._fixed_registry
        else:
            url = self.ctx.settings.get("plugin_store_registry_url")
            try:
                self.registry = parse_registry_url(url)
            except ValidationError as e:
                log.warning("Invalid registry URL %r (%s); using the default registry", url, e)
                from app.services.plugin_store.registry_config import default_config
                self.registry = default_config()
        timeout = float(self.ctx.settings.get("plugin_store_timeout") or 20)
        self.client = GitHubClient(self.registry, timeout=timeout)
        self.catalogs = CatalogClient(self.client, self.cache)
        self.releases = ReleaseClient(self.client, self.max_bytes)
        self.downloads = DownloadManager(self.client, self.cache, self.max_bytes)
        self.source = self.repo.ensure_default_source(self.registry.catalog_url)
        self.catalog = None

    def set_registry_url(self, url: str) -> None:
        parse_registry_url(url)                      # raises ValidationError with a readable message
        self.ctx.settings.set("plugin_store_registry_url", url.strip())
        self.reconfigure()

    def sandbox(self) -> sb.SandboxCapability:
        return sb.detect()

    def sandbox_active(self) -> bool:
        return bool(self.ctx.settings.get("plugin_sandbox_enabled", True)) and sb.detect().isolated

    # -- catalog ------------------------------------------------------------------------------------------
    def refresh(self, force: bool = False, cancel: threading.Event | None = None) -> CatalogResult:
        """Blocking (worker thread). Falls back to the cached catalog when GitHub is unreachable."""
        result = self.catalogs.fetch(self.repo.source(self.source.id) or self.source, force=force, cancel=cancel)
        with self._lock:
            self.catalog = result.catalog
            self.last_result = result
        self._sync_provenance(result.catalog)
        return result

    def load_cached(self) -> CatalogResult | None:
        result = self.catalogs.cached(self.repo.source(self.source.id) or self.source)
        if result is not None:
            with self._lock:
                self.catalog = result.catalog
                self.last_result = result
        return result

    def _sync_provenance(self, catalog: cs.Catalog) -> None:
        """Review state can change after install (unreviewed → reviewed, or blocked): keep records current."""
        for pid, si in self.repo.store_installs().items():
            e = catalog.get(pid)
            if e and e.version == si.version and e.sha256 == si.sha256 and \
                    (e.channel, e.verification) != (si.channel, si.verification):
                self.repo.set_verification(pid, e.channel, e.verification)

    def blocked_running(self) -> list[str]:
        """Installed plugins that the catalog now blocks (the UI stops them after a refresh)."""
        if self.catalog is None:
            return []
        return [p.id for p in self.plugins.plugins() if (e := self.catalog.get(p.id)) and e.blocked]

    def needs_refresh(self) -> bool:
        if not self.ctx.settings.get("plugin_store_auto_refresh", True):
            return False
        src = self.repo.source(self.source.id)
        if src is None or not src.last_success_at:
            return True
        from datetime import datetime, timedelta
        try:
            last = datetime.fromisoformat(src.last_success_at)
        except ValueError:
            return True
        hours = max(1, int(self.ctx.settings.get("plugin_store_refresh_hours") or 12))
        return datetime.now() - last > timedelta(hours=hours)

    def current_source(self) -> Source:
        return self.repo.source(self.source.id) or self.source

    # -- policy -------------------------------------------------------------------------------------------
    def policy_reason(self, channel: str, verification: str) -> str | None:
        """Why a plugin of this channel / review state may not run on this computer (None = allowed)."""
        if channel == "official" or self.sandbox_active():
            return None
        policy = self.ctx.settings.get("plugin_store_community_policy") or "block"
        if policy == "allow_all":
            return None
        if policy == "allow_reviewed":
            return None if verification == "reviewed" else (
                "Unreviewed community plugins are blocked because this computer has no OS sandbox for plugins.")
        return ("Community plugins are blocked because this computer has no OS sandbox for plugins "
                "(Plugin Store → Settings → Community plugins).")

    def needs_ack(self, channel: str) -> bool:
        return channel != "official" and not self.sandbox_active()

    def start_policy(self, plugin_id: str) -> str | None:
        """Installed into PluginManager: checked before every start (also from Settings → Plugins)."""
        cat = self.catalog
        if cat is None:
            try:
                res = self.load_cached()
                cat = res.catalog if res else None
            except Exception:  # noqa: BLE001 - a damaged cache must not block official plugins
                cat = None
        entry = cat.get(plugin_id) if cat else None
        if entry is not None and entry.blocked:
            return f"Blocked by the plugin registry: {entry.status_message or 'reported as unsafe'}."
        si = self.repo.store_install(plugin_id)
        if si is None:
            return None                         # bundled or installed from a ZIP file by the user
        reason = self.policy_reason(si.channel, si.verification)
        if reason:
            return reason
        if self.needs_ack(si.channel) and not si.acknowledged_unsandboxed:
            return "Confirm in the Plugin Store that this plugin may run without an OS sandbox."
        return None

    # -- listing ------------------------------------------------------------------------------------------
    def items(self, catalog: cs.Catalog | None = None) -> list[StoreItem]:
        catalog = catalog or self.catalog
        if catalog is None:
            return []
        installs = self.repo.store_installs()
        platform = cs.current_platform()
        out = []
        for e in catalog.entries:
            installed = self.plugins.get(e.id)
            prov = installs.get(e.id)
            update = bool(installed and cs.compare_versions(e.version, installed.version) > 0)
            out.append(StoreItem(e, installed, prov, update,
                                 cs.compatibility_problems(e, config.APP_VERSION, platform),
                                 self.policy_reason(e.channel, e.verification),
                                 self._replace_block(e, installed, prov)))
        return out

    def updates(self) -> list[StoreItem]:
        return [i for i in self.items() if i.update_available and not i.replace_block]

    def _replace_block(self, entry: cs.CatalogEntry, installed: InstalledPlugin | None,
                       prov: StoreInstall | None) -> str | None:
        if installed is None:
            return None
        if prov is not None:
            if prov.repository.lower() != entry.repository.lower():
                return (f"The installed copy comes from {prov.repository}; this entry points at a different "
                        "repository.")
            return None
        if installed.source == "bundled" and entry.official:
            return None
        return (f"{installed.name} is installed from {'a ZIP file' if installed.source == 'zip' else installed.source}"
                ". Uninstall it first to install the registry version.")

    # -- install / update ---------------------------------------------------------------------------------
    def prepare(self, entry: cs.CatalogEntry, action: str = "install", cancel: threading.Event | None = None,
                progress: Callable[[str, int, int], None] | None = None) -> PreparedPackage:
        """Blocking (worker thread). Resolve, download and verify; nothing is installed."""
        def step(text: str, done: int = 0, total: int = 0) -> None:
            if progress:
                progress(text, done, total)

        if entry.blocked:
            raise BlockedError(f"{entry.name} is blocked by the registry: {entry.status_message or 'unsafe'}.")
        reason = self.policy_reason(entry.channel, entry.verification)
        if reason:
            raise BlockedError(reason)
        installed = self.plugins.get(entry.id)
        prov = self.repo.store_install(entry.id)
        block = self._replace_block(entry, installed, prov)
        if block:
            raise IntegrityError(block)
        versions = {p.id: p.version for p in self.plugins.plugins()}
        step("Checking compatibility…")
        check_compatible(entry, config.APP_VERSION, cs.current_platform(), versions)
        from_version = installed.version if installed else ""
        if installed:
            cmp = cs.compare_versions(entry.version, installed.version)
            if cmp < 0:
                raise ValidationError(f"{installed.name} {installed.version} is newer than {entry.version}. Use "
                                      "Rollback to return to the previous version.")
            if cmp > 0:
                action = "update"
            elif action not in ("reinstall", "repair"):
                action = "reinstall"
        else:
            action = "install"
        step("Looking up the GitHub release…")
        asset = self.releases.resolve(entry, cancel)
        step("Downloading…", 0, asset.size)
        dl = self.downloads.download(asset, cancel, lambda d, t: step("Downloading…", d, t))
        try:
            step("Verifying SHA-256 and package…")
            verified = verify_package(dl.path, entry, digest=dl.sha256)
        except BaseException:
            dl.cleanup()
            raise
        old = set(installed.manifest.permissions) if installed else set()
        new = set(verified.manifest.permissions)
        warnings = []
        if asset.prerelease:
            warnings.append("This is a pre-release on GitHub.")
        if entry.deprecated:
            warnings.append(f"Deprecated: {entry.status_message or 'no longer maintained'}.")
        if not entry.reviewed:
            warnings.append("Nobody has reviewed this plugin's code.")
        return PreparedPackage(entry, action, asset, dl, verified, from_version, sorted(new - old), sorted(old - new),
                               sorted(new & old), self.needs_ack(entry.channel), sb.detect(), warnings)

    def commit(self, prepared: PreparedPackage, decisions: dict[str, bool], acknowledge_unsandboxed: bool = False,
               on_started: Callable[[bool, str], None] | None = None) -> InstalledPlugin:
        """GUI thread. Install the verified package after the user approved it.

        ``decisions``: permission → granted, for permissions the user decided in the review dialog. Grants
        of unchanged permissions are kept on update; new permissions stay ungranted unless decided here."""
        e, m = prepared.entry, prepared.manifest
        pid = e.id
        if prepared.needs_unsandboxed_ack and not acknowledge_unsandboxed:
            prepared.cleanup()
            raise BlockedError("Confirm that this plugin may run without an OS sandbox.")
        before = self.plugins.get(pid)
        was_enabled = bool(before and before.enabled)
        is_update = prepared.action == "update"
        unknown = set(decisions) - set(m.permissions)
        if unknown:
            prepared.cleanup()
            raise ValidationError(f"Not requested by the plugin: {', '.join(sorted(unknown))}.")
        committed = False
        try:
            self.plugins.stop_sync(pid)
            ip = self.plugins.install_zip(prepared.download.path, source="store", keep_previous=is_update,
                                          expected=m)
            committed = True
            digest = tree_digest(Path(ip.path))
            with self.ctx.db.transaction():
                self.repo.upsert_store_install(
                    pid, source_id=self.source.id, channel=e.channel, verification=e.verification,
                    repository=e.repository, release_tag=e.release_tag, asset_name=e.asset_name,
                    sha256=prepared.verified.sha256, files_digest=digest, version=m.version, keep_previous=is_update,
                    acknowledged_unsandboxed=bool(acknowledge_unsandboxed and prepared.needs_unsandboxed_ack))
                if decisions:
                    self.plugins.permissions.set_all(pid, decisions)
            self.plugins.refresh()
            self.repo.add_history(pid, prepared.action, from_version=prepared.from_version, to_version=m.version,
                                  source=self.registry.slug, sha256=prepared.verified.sha256, success=True,
                                  message=f"{e.repository} {e.release_tag}")
            self.ctx.log_activity("plugin", f"Plugin Store: {prepared.action} {e.name} {m.version} "
                                            f"(SHA-256 {prepared.verified.sha256[:12]}…)")
        except Exception as ex:
            msg = getattr(ex, "user_message", "") or str(ex)
            self.repo.add_history(pid, prepared.action, from_version=prepared.from_version, to_version=e.version,
                                  source=self.registry.slug, sha256=prepared.verified.sha256, success=False,
                                  message=msg)
            if committed:
                self._undo_commit(pid, before, is_update)
            raise
        finally:
            prepared.cleanup()
        self.plugins.plugins_changed.emit()
        if was_enabled:
            self._start_verified(pid, is_update, on_started)
        return self.plugins.get(pid)

    def _undo_commit(self, pid: str, before: InstalledPlugin | None, is_update: bool) -> None:
        try:
            if is_update and self.plugins.lifecycle.previous_manifest(pid) is not None:
                self.plugins.rollback(pid)
                self.plugins.lifecycle.drop_previous(pid)
                self.repo.clear_previous(pid)
            elif before is None:
                self.plugins.uninstall(pid)
        except Exception as e:  # noqa: BLE001
            log.error("Could not undo the failed install of %s: %s", pid, e)

    def _start_verified(self, pid: str, is_update: bool, on_started) -> None:
        """Start an updated plugin; if the new version fails to start, restore the previous one."""
        def done(ok: bool) -> None:
            if ok or not is_update or self.plugins.lifecycle.previous_manifest(pid) is None:
                if on_started:
                    on_started(ok, "")
                return
            err = (self.plugins.registry.get(pid).last_error if self.plugins.registry.get(pid) else "") or "failed"
            try:
                self.rollback(pid, automatic=True, reason=err)
                msg = f"The update failed to start ({err}); the previous version was restored."
            except Exception as e:  # noqa: BLE001
                msg = f"The update failed to start and the rollback failed: {getattr(e, 'user_message', e)}"
            self.ctx.bus.toast.emit(msg, "error")
            if on_started:
                on_started(False, msg)
        self.plugins.start_plugin(pid, done)

    def rollback(self, plugin_id: str, automatic: bool = False, reason: str = "") -> InstalledPlugin:
        before = self.plugins.get(plugin_id)
        try:
            ip = self.plugins.rollback(plugin_id)
        except Exception as e:
            self.repo.add_history(plugin_id, "rollback", from_version=before.version if before else "",
                                  success=False, message=getattr(e, "user_message", "") or str(e))
            raise
        self.repo.swap_previous(plugin_id)
        self.repo.add_history(plugin_id, "auto-rollback" if automatic else "rollback",
                              from_version=before.version if before else "", to_version=ip.version, success=True,
                              message=reason)
        return ip

    def can_rollback(self, plugin_id: str) -> str:
        """The version a rollback would restore ('' = none)."""
        m = self.plugins.lifecycle.previous_manifest(plugin_id)
        return m.version if m else ""

    def acknowledge_unsandboxed(self, plugin_id: str, value: bool = True) -> None:
        self.repo.set_acknowledged(plugin_id, value)

    # -- repair / reinstall / uninstall -------------------------------------------------------------------
    def integrity_ok(self, plugin_id: str) -> bool:
        p = self.plugins.get(plugin_id)
        si = self.repo.store_install(plugin_id)
        if p is None or si is None or not Path(p.path).is_dir():
            return False
        try:
            return tree_digest(Path(p.path)) == si.files_digest
        except OSError:
            return False

    def entry_for_installed(self, plugin_id: str) -> cs.CatalogEntry:
        """The catalog entry of exactly the installed version (from the catalog, or rebuilt from the recorded
        provenance with its pinned SHA-256 when the catalog has moved on)."""
        si = self.repo.store_install(plugin_id)
        p = self.plugins.get(plugin_id)
        if si is None or p is None:
            raise ValidationError("This plugin was not installed from the Plugin Store.")
        cat = self.catalog.get(plugin_id) if self.catalog else None
        if cat and cat.version == si.version and cat.sha256 == si.sha256:
            return cat
        owner, _repo = cs.parse_repository(si.repository)
        m = p.manifest
        data = {
            "id": m.id, "name": m.name, "description": m.description or m.name, "version": si.version,
            "author": m.author or owner, "publisher": {"name": m.author or owner, "github": owner},
            "repository": si.repository,
            "release": {"tag": si.release_tag, "asset": si.asset_name, "sha256": si.sha256},
            "category": cat.category if cat else "other", "tags": [], "icon": "", "screenshots": [],
            "changelog": "", "license": cat.license if cat else "Unknown", "min_termora_version": "0.0.0",
            "api_version": m.api_version, "platforms": list(cs.PLATFORMS), "permissions": m.permissions,
            "permission_details": m.permission_details, "hooks": m.hooks, "dependencies": [],
            "verification": si.verification, "channel": si.channel,
            "status": cat.status if cat else "active", "status_message": cat.status_message if cat else "",
        }
        return cs.validate_entry(data, official_owners=self.registry.official_owners)

    def uninstall(self, plugin_id: str, keep_data: bool = False) -> None:
        p = self.plugins.get(plugin_id)
        try:
            self.plugins.uninstall(plugin_id, keep_data)
        except Exception as e:
            self.repo.add_history(plugin_id, "uninstall", from_version=p.version if p else "", success=False,
                                  message=getattr(e, "user_message", "") or str(e))
            raise
        self.repo.add_history(plugin_id, "uninstall", from_version=p.version if p else "", success=True)
