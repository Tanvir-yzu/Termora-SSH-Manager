"""PluginManager: the facade the UI and MainWindow use (registry, permissions, runtimes, API, hooks)."""
from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.core.errors import ValidationError
from app.plugins import manifest as mf
from app.plugins import rpc
from app.plugins import sandbox as sb
from app.plugins.api import PluginAPI
from app.plugins.hooks import PluginHookDispatcher
from app.plugins.lifecycle import PluginLifecycleManager
from app.plugins.monitor import PluginCrashMonitor, PluginLogManager
from app.plugins.registry import (
    InstalledPlugin,
    PluginLogger,
    PluginPermissionManager,
    PluginRegistry,
)
from app.plugins.runtime import (
    FAILED,
    RUNNING,
    STOPPED,
    PluginRuntime,
    PluginRuntimeManager,
)
from app.workers.tasks import run_task

log = logging.getLogger("termora.plugins")


class PluginManager(QObject):
    plugins_changed = Signal()                     # installed / uninstalled / enabled / permissions
    state_changed = Signal(str, str, str)          # plugin id, runtime state, message
    contributions_changed = Signal()               # menus / panels / commands changed

    def __init__(self, ctx, root: Path | None = None, bundled: Path | None = None, parent: QObject | None = None):
        super().__init__(parent)
        import config
        self.ctx = ctx
        self.registry = PluginRegistry(ctx.db)
        self.permissions = PluginPermissionManager(ctx.db)
        self.logger = PluginLogger(ctx.db)
        self.lifecycle = PluginLifecycleManager(root or (config.data_dir() / "plugins"),
                                                bundled if bundled is not None else config.resource_dir() / "plugins")
        self.runtimes = PluginRuntimeManager(self)
        self.runtimes.restart_requested.connect(self._restart_crashed)
        self.api = PluginAPI(self)
        self.api.contributions_changed.connect(lambda _p: self.contributions_changed.emit())
        self.hooks = PluginHookDispatcher(self, ctx.bus)
        self.monitor = PluginCrashMonitor(self, ctx.db, self)
        self.logs = PluginLogManager(ctx.db, self.logger)
        # Set by the Plugin Store: plugin id -> reason the plugin must not run (None = allowed).
        self.start_policy = None
        self.registry_cache: dict[str, InstalledPlugin] = {}
        self.dynamic: dict[str, dict] = {}         # contributions added at runtime (validated)
        self.panel_specs: dict[tuple[str, str], dict] = {}
        self._granted: dict[str, set[str]] = {}
        self._closed = False
        self.refresh()

    # -- queries ------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        self.registry_cache = {p.id: p for p in self.registry.list()}
        self._granted = {}

    def plugins(self) -> list[InstalledPlugin]:
        return list(self.registry_cache.values())

    def get(self, plugin_id: str) -> InstalledPlugin | None:
        return self.registry_cache.get(plugin_id)

    def granted(self, plugin_id: str) -> set[str]:
        if plugin_id not in self._granted:
            self._granted[plugin_id] = self.permissions.granted(plugin_id)
        return self._granted[plugin_id]

    def state(self, plugin_id: str) -> tuple[str, str]:
        rt = self.runtimes.get(plugin_id)
        return (rt.state, rt.message) if rt else (STOPPED, "")

    def raw_contributions(self, plugin_id: str) -> dict:
        """Manifest contributions + runtime ones, before permission filtering."""
        p = self.registry_cache.get(plugin_id)
        if p is None:
            return {}
        base = dict(p.manifest.contributes)
        base.update(self.dynamic.get(plugin_id, {}))
        return base

    def contributions(self, plugin_id: str) -> dict:
        """Manifest contributions + ones registered at runtime, limited to what the grants allow."""
        p = self.registry_cache.get(plugin_id)
        if p is None:
            return {}
        base = dict(p.manifest.contributes)
        for k, v in self.dynamic.get(plugin_id, {}).items():
            base[k] = v
        granted = self.granted(plugin_id)
        if "register_menu" not in granted:
            for k in ("commands", "menu_items", "context_menus"):
                base.pop(k, None)
        if "register_sidebar" not in granted:
            base.pop("sidebar_panels", None)
        return base

    def active_contributions(self, kind: str) -> list[tuple[str, dict]]:
        """(plugin id, item) for every running plugin's contribution of ``kind``."""
        out = []
        for rt in self.runtimes.running():
            for item in self.contributions(rt.plugin_id).get(kind, []):
                out.append((rt.plugin_id, item))
        return out

    def discover(self) -> list[dict]:
        out = []
        for m, path in self.lifecycle.discover():
            installed = self.registry_cache.get(m.id)
            out.append({"manifest": m, "path": path, "installed": installed is not None,
                        "update": bool(installed and m.version_tuple > installed.manifest.version_tuple)})
        return out

    # -- install / uninstall ------------------------------------------------------------------------------
    def install_zip(self, archive: Path, source: str = "zip", keep_previous: bool = False,
                    expected: mf.Manifest | None = None) -> InstalledPlugin:
        """Install a plugin ZIP. ``expected``: the manifest a verifier already checked; the extracted copy
        must be identical, otherwise nothing is installed."""
        m, staging = self.lifecycle.stage_zip(Path(archive))
        if expected is not None and m.raw != expected.raw:
            self.lifecycle.discard(staging)
            raise ValidationError("The extracted plugin differs from the verified package.")
        return self._install(m, staging, source, keep_previous=keep_previous)

    def install_bundled(self, folder: Path) -> InstalledPlugin:
        m, staging = self.lifecycle.stage_dir(Path(folder))
        return self._install(m, staging, "bundled")

    def _install(self, m: mf.Manifest, staging: Path, source: str, keep_previous: bool = False) -> InstalledPlugin:
        old = self.registry_cache.get(m.id)
        if old and m.version_tuple < old.manifest.version_tuple:
            self.lifecycle.discard(staging)
            raise ValidationError(f"{m.name} {old.version} is already installed (newer than {m.version}).")
        was_running = self.state(m.id)[0] == RUNNING
        if was_running:
            self.stop_sync(m.id)
        path = self.lifecycle.commit(m, staging, keep_previous=keep_previous and old is not None)
        try:
            with self.ctx.db.transaction():
                self.registry.upsert(m, str(path), source)
                self.permissions.sync_requested(m)
        except Exception:
            # Database failed after the files were swapped: put the old files back (or remove the new ones).
            if old is not None and keep_previous and self.lifecycle.previous_manifest(m.id) is not None:
                self.lifecycle.rollback(m.id)
                self.lifecycle.drop_previous(m.id)
            elif old is None:
                self.lifecycle.remove_files(m.id, keep_data=True)
            raise
        self.logger.write(m.id, "info", f"Installed {m.name} {m.version} ({source})")
        self.ctx.log_activity("plugin", f"Installed plugin {m.name} {m.version}")
        self.refresh()
        self.plugins_changed.emit()
        if was_running and self.registry_cache[m.id].enabled:
            self.start_plugin(m.id)
        return self.registry_cache[m.id]

    def rollback(self, plugin_id: str) -> InstalledPlugin:
        """Swap back to the version kept by the last update (files, manifest, requested permissions).
        Grants the user already gave stay; permissions the older version does not request are dropped."""
        p = self.registry_cache.get(plugin_id)
        if p is None:
            raise ValidationError("The plugin is not installed.")
        was_running = self.state(plugin_id)[0] == RUNNING
        self.stop_sync(plugin_id)
        m = self.lifecycle.rollback(plugin_id)
        try:
            with self.ctx.db.transaction():
                self.registry.upsert(m, str(self.lifecycle.folder(plugin_id)), p.source)
                self.permissions.sync_requested(m)
        except Exception:
            self.lifecycle.rollback(plugin_id)            # swap the files back
            raise
        self.logger.write(plugin_id, "info", f"Rolled back from {p.version} to {m.version}")
        self.ctx.log_activity("plugin", f"Rolled back plugin {m.name} to {m.version}")
        self.refresh()
        self.plugins_changed.emit()
        if was_running and self.registry_cache[plugin_id].enabled:
            self.start_plugin(plugin_id)
        return self.registry_cache[plugin_id]

    def blocked_reason(self, plugin_id: str) -> str | None:
        policy = self.start_policy
        if policy is None:
            return None
        try:
            return policy(plugin_id)
        except Exception as e:  # noqa: BLE001 - a broken policy must fail closed
            log.warning("Plugin start policy failed for %s: %s", plugin_id, e)
            return "The plugin security policy could not be evaluated."

    def sandbox_plan(self, plugin_id: str) -> sb.SandboxPlan:
        p = self.registry_cache.get(plugin_id)
        enabled = bool(self.ctx.settings.get("plugin_sandbox_enabled", True))
        fs = p.manifest.filesystem_paths if p else []
        return sb.make_plan(sb.detect(), enabled=enabled, granted=self.granted(plugin_id), fs_requests=fs)

    def settings_page_allowed(self, plugin_id: str) -> bool:
        """Plugins that request ``register_settings`` show their settings page only once it is granted.
        Older plugins that do not request it keep their page (plugin API 1 compatibility)."""
        p = self.registry_cache.get(plugin_id)
        if p is None:
            return False
        return "register_settings" not in p.manifest.permissions or "register_settings" in self.granted(plugin_id)

    def uninstall(self, plugin_id: str, keep_data: bool = False) -> None:
        p = self.registry_cache.get(plugin_id)
        self.stop_sync(plugin_id)
        self.runtimes.remove(plugin_id)
        self.dynamic.pop(plugin_id, None)
        for key in [k for k in self.panel_specs if k[0] == plugin_id]:
            self.panel_specs.pop(key, None)
        self.registry.remove(plugin_id)
        self.lifecycle.remove_files(plugin_id, keep_data)
        if p:
            self.ctx.log_activity("plugin", f"Uninstalled plugin {p.name}")
        self.refresh()
        self.plugins_changed.emit()
        self.contributions_changed.emit()

    # -- permissions / settings ---------------------------------------------------------------------------
    def set_permissions(self, plugin_id: str, decisions: dict[str, bool]) -> None:
        self.permissions.set_all(plugin_id, decisions)
        self._granted.pop(plugin_id, None)
        granted = ", ".join(sorted(p for p, g in decisions.items() if g)) or "none"
        self.logger.write(plugin_id, "info", f"Permissions updated (granted: {granted})")
        self.ctx.log_activity("plugin", f"Changed permissions of plugin {plugin_id}: {granted}")
        self.plugins_changed.emit()
        self.contributions_changed.emit()
        if not decisions.get("open_public_tunnel"):
            self.api._end_tunnel(plugin_id, "Internet sharing stopped: the permission was taken back.")
        if self.state(plugin_id)[0] == RUNNING:
            self.restart(plugin_id)                # the process starts again with the new grants

    def settings(self, plugin_id: str) -> dict:
        p = self.registry_cache.get(plugin_id)
        values = self.registry.settings(plugin_id)
        page = (p.manifest.contributes.get("settings_page") if p else None) or {}
        for f in page.get("fields", []):
            values.setdefault(f["key"], f["default"])
        return values

    def save_settings(self, plugin_id: str, values: dict) -> None:
        for k, v in values.items():
            self.registry.set_setting(plugin_id, k, v)
        rt = self.runtimes.get(plugin_id)
        if rt is not None:
            rt.notify("settings.changed", {"values": self.settings(plugin_id)})

    # -- runtime ------------------------------------------------------------------------------------------
    def start(self) -> None:
        """Start every enabled plugin (called once the main window is up)."""
        for p in self.plugins():
            if p.enabled:
                self.start_plugin(p.id)

    def _runtime(self, p: InstalledPlugin) -> PluginRuntime:
        rt = self.runtimes.get(p.id)
        if rt is None:
            rt = PluginRuntime(p.id, Path(p.path), p.manifest.entry, self.lifecycle.data_dir(p.id),
                               self.api.handle_request, self.api.handle_notification, self.logger.write, self)
            rt.state_changed.connect(self._state)
            self.runtimes.add(rt)
        return rt

    def start_plugin(self, plugin_id: str, on_done=None) -> None:
        p = self.registry_cache.get(plugin_id)
        if p is None:
            return
        reason = self.blocked_reason(plugin_id)
        if reason:
            self.registry.set_error(plugin_id, reason)
            self.logger.write(plugin_id, "warning", f"Not started: {reason}")
            self.monitor.record(plugin_id, "blocked", reason)
            self.state_changed.emit(plugin_id, FAILED, reason)
            if on_done:
                on_done(False)
            return
        rt = self._runtime(p)
        granted = sorted(self.granted(plugin_id))
        settings = self.settings(plugin_id)
        network = "access_network" in granted
        plan = self.sandbox_plan(plugin_id)

        def failed(e: BaseException) -> None:
            if self._closed:
                return
            msg = getattr(e, "message", "") or getattr(e, "user_message", "") or str(e)
            self.registry.set_error(plugin_id, msg)
            self.logger.write(plugin_id, "error", f"Start failed: {msg}")
            if on_done:
                on_done(False)

        def done(_declared) -> None:
            if self._closed:
                return
            self.registry.set_error(plugin_id, "")
            if rt.process and rt.process.sandboxed:
                note = " (bubblewrap sandbox)"
            elif rt.process and rt.process.restricted:
                note = " (OS resource limits, no sandbox)"
            else:
                note = ""
            self.logger.write(plugin_id, "info", "Started" + note)
            self.contributions_changed.emit()
            if on_done:
                on_done(True)

        run_task(rt.start, granted, settings, network, plan, on_done=done, on_error=failed, context=self)

    def stop_sync(self, plugin_id: str) -> None:
        rt = self.runtimes.get(plugin_id)
        if rt is not None:
            self.api.cancel_jobs(plugin_id)
            rt.stop()
            self.dynamic.pop(plugin_id, None)
            self.contributions_changed.emit()

    def stop_plugin(self, plugin_id: str, on_done=None) -> None:
        def done(_r) -> None:
            self.contributions_changed.emit()
            if on_done:
                on_done(True)
        self.api.cancel_jobs(plugin_id)
        rt = self.runtimes.get(plugin_id)
        if rt is None:
            if on_done:
                on_done(True)
            return
        self.dynamic.pop(plugin_id, None)
        run_task(rt.stop, on_done=done, on_error=lambda _e: done(None), context=self)

    def set_enabled(self, plugin_id: str, enabled: bool, on_done=None) -> None:
        self.registry.set_enabled(plugin_id, enabled)
        self.refresh()
        self.logger.write(plugin_id, "info", "Enabled" if enabled else "Disabled")
        self.plugins_changed.emit()
        if enabled:
            self.start_plugin(plugin_id, on_done)
        else:
            self.stop_plugin(plugin_id, on_done)

    def restart(self, plugin_id: str) -> None:
        def after_stop(_ok) -> None:
            if self.registry_cache.get(plugin_id) and self.registry_cache[plugin_id].enabled:
                self.start_plugin(plugin_id)
        self.stop_plugin(plugin_id, after_stop)

    def _restart_crashed(self, plugin_id: str) -> None:
        if self._closed:
            return
        p = self.registry_cache.get(plugin_id)
        rt = self.runtimes.get(plugin_id)
        if p and p.enabled and rt and rt.state not in (RUNNING, FAILED):
            self.logger.write(plugin_id, "warning", "Restarting after a crash")
            self.start_plugin(plugin_id)

    def _state(self, plugin_id: str, state: str, message: str) -> None:
        if self._closed:                           # late events after shutdown: the database may be closed
            return
        if state in ("crashed", "failed") and message:
            self.registry.set_error(plugin_id, message)
            self.logger.write(plugin_id, "error", message)
        self.state_changed.emit(plugin_id, state, message)
        if state != RUNNING:
            self.contributions_changed.emit()

    # -- calls into plugins -------------------------------------------------------------------------------
    def run_command(self, plugin_id: str, command: str, context: dict | None = None) -> None:
        rt = self.runtimes.get(plugin_id)
        if rt is None or not rt.running:
            self.ctx.bus.toast.emit("The plugin is not running.", "warning")
            return

        def failed(e: BaseException) -> None:
            self.ctx.bus.toast.emit(f"Plugin command failed: {getattr(e, 'message', e)}", "error")

        run_task(rt.request, "command", {"command": command, "context": context or {}}, 30.0,
                 on_error=failed, context=self)

    def ui_event(self, plugin_id: str, panel: str, element: str, event: str, values: dict) -> None:
        rt = self.runtimes.get(plugin_id)
        if rt is not None:
            rt.notify("ui.event", {"panel": panel, "element": element, "event": event, "values": values})

    def ping(self, plugin_id: str, timeout: float = 5.0) -> bool:
        rt = self.runtimes.get(plugin_id)
        try:
            return rt is not None and rt.request("ping", {}, timeout) == "pong"
        except rpc.RpcError:
            return False

    def shutdown(self) -> None:
        self._closed = True
        for job_owner in {j["plugin"] for j in self.api.jobs.values()}:
            self.api.cancel_jobs(job_owner)
        self.runtimes.stop_all()
