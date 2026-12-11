"""PluginAPI: the Core API plugins call over JSON-RPC. Every method checks the granted permission first.

Guarantees:
* plugins only ever receive an allow-listed view of a server (no password, key path, key id or extra ssh
  options) — credentials, the keyring and API keys are never reachable through this API;
* commands run only through Termora's existing ``SSHService`` (same host-key checking and credentials
  handling as everywhere else) and only after the user approved the exact command and server list in a
  Termora dialog (risky commands are flagged by ``security.command_approval.assess``);
* UI contributions are validated declarative specs; plugins never get Qt objects.
"""
from __future__ import annotations

import itertools
import logging
import threading
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from app.core.errors import AppError
from app.plugins import manifest as mf
from app.plugins import rpc, ui_protocol
from app.workers.tasks import run_task

log = logging.getLogger("termora.plugins")
MAX_SERVERS_PER_RUN = 50
RATE_LIMIT = 300                    # messages per second per plugin
MAX_OUTPUT = 200_000
_job_ids = itertools.count(1)


def server_view(s) -> dict:
    """The only server data a plugin can see."""
    return {"id": s.id, "name": s.name, "host": s.host, "port": s.port, "username": s.username,
            "group": s.group_name, "favorite": bool(s.favorite), "description": s.description,
            "auth": getattr(s.auth_method, "value", str(s.auth_method)), "last_connected": s.last_connected_at}


class _Gui(QObject):
    """Runs callables on the GUI thread (signals from worker threads are queued)."""
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.call.connect(lambda fn: fn())


class PluginAPI(QObject):
    panel_render = Signal(str, str, object)        # plugin id, panel id, validated spec
    panel_update = Signal(str, str, str, object)   # plugin id, panel id, element id, props
    contributions_changed = Signal(str)

    def __init__(self, manager):
        super().__init__()
        self.m = manager
        self.ctx = manager.ctx
        self.gui = _Gui()
        self.jobs: dict[str, dict] = {}            # job id -> {"plugin", "cancel": Event, ...}
        # Hook for tests / the UI: approve(plugin_name, command, servers, assessment) -> bool (GUI thread)
        self.approver: Callable | None = None
        self._pending_approval: set[str] = set()   # plugins with an approval dialog open
        self._rate: dict[str, list[float]] = {}    # plugin id -> [window start, count]

    # -- helpers ------------------------------------------------------------------------------------------
    def _rate_ok(self, rt) -> bool:
        """At most RATE_LIMIT messages per second from one plugin; the rest is dropped (and logged once)."""
        now = time.monotonic()
        window = self._rate.setdefault(rt.plugin_id, [now, 0])
        if now - window[0] >= 1.0:
            if window[1] > RATE_LIMIT:
                self.m.logger.write(rt.plugin_id, "warning",
                                    f"Sent {window[1]} messages in a second; {window[1] - RATE_LIMIT} were dropped")
            window[0], window[1] = now, 0
        window[1] += 1
        return window[1] <= RATE_LIMIT
    def _require(self, rt, permission: str) -> None:
        if permission not in self.m.granted(rt.plugin_id):
            self.m.logger.write(rt.plugin_id, "warning", f"Denied: needs the '{permission}' permission")
            raise rpc.RpcError(rpc.PERMISSION_DENIED, f"The '{permission}' permission was not granted.")

    def _server(self, server_id) -> object:
        try:
            s = self.ctx.servers.get(int(server_id))
        except (TypeError, ValueError):
            s = None
        if s is None:
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"No server with id {server_id}")
        return s

    def _on_gui(self, fn: Callable) -> None:
        self.gui.call.emit(fn)

    # -- dispatch -----------------------------------------------------------------------------------------
    def handle_request(self, rt, method: str, params: dict, reply) -> None:
        handler = {
            "servers.list": self._servers_list, "servers.get": self._servers_get, "ssh.run_many": self._ssh_run_many,
            "ssh.cancel": self._ssh_cancel, "sftp.list": self._sftp_list, "notify": self._notify,
            "settings.set": self._settings_set, "ui.render": self._ui_render, "contrib.add": self._contrib_add,
        }.get(method)
        if handler is None:
            raise rpc.RpcError(rpc.METHOD_NOT_FOUND, f"Unknown method '{method}'")
        if not self._rate_ok(rt):
            raise rpc.RpcError(rpc.UNAVAILABLE, "Too many requests; slow down.")
        handler(rt, params, reply)

    def handle_notification(self, rt, method: str, params: dict) -> None:
        if not self._rate_ok(rt):
            return
        if method == "log.write":
            self.m.logger.write(rt.plugin_id, str(params.get("level", "info")), str(params.get("message", "")))
        elif method == "ui.update":
            try:
                self._ui_update(rt, params)
            except (rpc.RpcError, AppError) as e:
                self.m.logger.write(rt.plugin_id, "warning", f"ui.update rejected: {getattr(e, 'message', e)}")

    # -- servers ------------------------------------------------------------------------------------------
    def _servers_list(self, rt, params, reply) -> None:
        self._require(rt, "read_servers")
        reply(result=[server_view(s) for s in self.ctx.servers.list()])

    def _servers_get(self, rt, params, reply) -> None:
        self._require(rt, "read_servers")
        reply(result=server_view(self._server(params.get("id"))))

    # -- ssh ----------------------------------------------------------------------------------------------
    def _ssh_run_many(self, rt, params, reply) -> None:
        self._require(rt, "execute_command")
        command = params.get("command")
        if not isinstance(command, str) or not command.strip():
            raise rpc.RpcError(rpc.INVALID_PARAMS, "The command is empty.")
        if any(c in command for c in "\x00\r\n") or len(command) > 4000:
            raise rpc.RpcError(rpc.INVALID_PARAMS, "The command must be a single line (max. 4000 characters).")
        ids = params.get("servers")
        if not isinstance(ids, list) or not ids or len(ids) > MAX_SERVERS_PER_RUN:
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"Select between 1 and {MAX_SERVERS_PER_RUN} servers.")
        servers = [self._server(i) for i in dict.fromkeys(ids)]
        timeout = max(5.0, min(float(params.get("timeout") or 120), 3600.0))
        from app.security.command_approval import assess
        assessment = assess(command)
        plugin = self.m.registry.get(rt.plugin_id)
        name = plugin.name if plugin else rt.plugin_id
        if rt.plugin_id in self._pending_approval:      # no stacking of approval dialogs
            raise rpc.RpcError(rpc.UNAVAILABLE, "Another command of this plugin is waiting for approval.")
        self._pending_approval.add(rt.plugin_id)

        def ask() -> None:
            try:
                approve = self.approver or self._default_approver
                ok = bool(approve(name, command, servers, assessment))
            except Exception as e:  # noqa: BLE001 - a broken dialog must not approve anything
                log.warning("Approval dialog failed: %s", e)
                ok = False
            finally:
                self._pending_approval.discard(rt.plugin_id)
            names = ", ".join(s.name for s in servers)
            if not ok:
                self.m.logger.write(rt.plugin_id, "warning", f"User denied command on {names}: {command}")
                reply(error=rpc.RpcError(rpc.USER_DENIED, "The user did not approve the command."))
                return
            job_id = f"job{next(_job_ids)}"
            self.ctx.log_activity("plugin", f"Plugin {name} ran a command on {len(servers)} server(s): {command}",
                                  "warning" if assessment.dangerous else "info")
            self.m.logger.write(rt.plugin_id, "info", f"Approved command on {names}: {command}")
            reply(result={"job": job_id})
            self._start_job(rt, job_id, servers, command, timeout)

        self._on_gui(ask)

    def _default_approver(self, plugin_name: str, command: str, servers: list, assessment) -> bool:
        from app.ui.components.plugins.approval import CommandApprovalDialog
        return CommandApprovalDialog(plugin_name, command, servers, assessment).exec() == 1

    def _start_job(self, rt, job_id: str, servers: list, command: str, timeout: float) -> None:
        cancel = threading.Event()
        self.jobs[job_id] = {"plugin": rt.plugin_id, "cancel": cancel, "left": len(servers)}
        ssh = self.ctx.ssh

        def send(update: dict) -> None:
            rt.notify("ssh.job_update", {"job": job_id, "update": update})

        for s in servers:
            send({"server_id": s.id, "status": "queued"})

        def run_one(server, cancel_event=None):
            send({"server_id": server.id, "status": "running"})
            if cancel.is_set():
                raise rpc.RpcError(rpc.CANCELLED, "Cancelled")
            return ssh.run(server, command, timeout=timeout, cancel_event=cancel)

        for s in servers:
            def done(r, server=s) -> None:
                send({"server_id": server.id, "status": "ok", "exit_code": r.returncode,
                      "output": (r.stdout + (r.stderr if r.stderr.strip() else ""))[-MAX_OUTPUT:]})
                self._job_left(job_id)

            def failed(e, server=s) -> None:
                kind = getattr(e, "kind", "")
                cancelled = cancel.is_set() or kind == "cancelled" or getattr(e, "code", 0) == rpc.CANCELLED
                send({"server_id": server.id, "status": "cancelled" if cancelled else "failed",
                      "error": getattr(e, "user_message", "") or getattr(e, "message", "") or str(e),
                      "output": (getattr(e, "detail", "") or "")[-MAX_OUTPUT:]})
                self._job_left(job_id)

            run_task(run_one, s, on_done=done, on_error=failed)

    def _job_left(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if job is not None:
            job["left"] -= 1
            if job["left"] <= 0:
                self.jobs.pop(job_id, None)

    def _ssh_cancel(self, rt, params, reply) -> None:
        job = self.jobs.get(str(params.get("job")))
        if job is None or job["plugin"] != rt.plugin_id:
            reply(result=False)
            return
        job["cancel"].set()
        reply(result=True)

    def cancel_jobs(self, plugin_id: str) -> None:
        for job in list(self.jobs.values()):
            if job["plugin"] == plugin_id:
                job["cancel"].set()

    # -- sftp ---------------------------------------------------------------------------------------------
    def _sftp_list(self, rt, params, reply) -> None:
        self._require(rt, "access_sftp")
        server = self._server(params.get("server"))
        path = params.get("path")
        if not isinstance(path, str) or not path or any(c in path for c in "\x00\r\n") or len(path) > 2000:
            raise rpc.RpcError(rpc.INVALID_PARAMS, "Invalid path.")

        def done(entries) -> None:
            reply(result=[{"name": e.name, "size": e.size, "is_dir": e.is_dir, "modified": e.modified}
                          for e in entries][:5000])

        def failed(e) -> None:
            reply(error=rpc.RpcError(rpc.INTERNAL_ERROR, getattr(e, "user_message", "") or str(e)))

        run_task(self.ctx.sftp.list_dir, server, path, on_done=done, on_error=failed)

    # -- notifications / settings ------------------------------------------------------------------------
    def _notify(self, rt, params, reply) -> None:
        self._require(rt, "show_notifications")
        plugin = self.m.registry.get(rt.plugin_id)
        title = str(params.get("title") or (plugin.name if plugin else rt.plugin_id))[:120]
        message = str(params.get("message") or "")[:500]
        level = params.get("level") if params.get("level") in ("info", "success", "warning", "error") else "info"
        prefix = plugin.name if plugin else rt.plugin_id
        self._on_gui(lambda: self.ctx.notifications.notify("plugin", message, level, title=f"{prefix}: {title}"))
        reply(result=True)

    def _settings_set(self, rt, params, reply) -> None:
        key = params.get("key")
        if not isinstance(key, str) or not mf._LOCAL_ID.match(key):
            raise rpc.RpcError(rpc.INVALID_PARAMS, "Invalid setting key.")
        try:
            self.m.registry.set_setting(rt.plugin_id, key, params.get("value"))
        except (AppError, TypeError, ValueError) as e:
            raise rpc.RpcError(rpc.INVALID_PARAMS, str(getattr(e, "user_message", e))) from None
        reply(result=True)

    # -- UI contributions ---------------------------------------------------------------------------------
    def _panel_allowed(self, rt, panel_id) -> None:
        self._require(rt, "register_sidebar")
        panels = {p["id"] for p in self.m.contributions(rt.plugin_id).get("sidebar_panels", [])}
        if panel_id not in panels:
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"Panel '{panel_id}' is not registered.")

    def _ui_render(self, rt, params, reply) -> None:
        panel = params.get("panel")
        self._panel_allowed(rt, panel)
        try:
            spec = ui_protocol.validate_spec(params.get("spec"))
        except AppError as e:
            raise rpc.RpcError(rpc.INVALID_PARAMS, e.user_message) from None
        self.m.panel_specs[(rt.plugin_id, panel)] = spec
        self.panel_render.emit(rt.plugin_id, panel, spec)
        reply(result=True)

    def _ui_update(self, rt, params) -> None:
        panel, element = params.get("panel"), params.get("element")
        self._panel_allowed(rt, panel)
        spec = self.m.panel_specs.get((rt.plugin_id, panel))
        if spec is None or element not in ui_protocol.collect_ids(spec):
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"Unknown element '{element}'.")
        kind = _find(spec, element)["type"]
        props = ui_protocol.clean_props(kind, params.get("props") or {})
        _find(spec, element).update(props)              # keep the stored spec current (re-render on reopen)
        self.panel_update.emit(rt.plugin_id, panel, element, props)

    def _contrib_add(self, rt, params, reply) -> None:
        kind, item = params.get("kind"), params.get("item")
        if kind not in ("commands", "menu_items", "context_menus", "sidebar_panels") or not isinstance(item, dict):
            raise rpc.RpcError(rpc.INVALID_PARAMS, "Invalid contribution.")
        self._require(rt, "register_sidebar" if kind == "sidebar_panels" else "register_menu")
        current = self.m.raw_contributions(rt.plugin_id)
        merged = {k: list(v) for k, v in current.items() if isinstance(v, list)}
        merged.setdefault(kind, [])
        merged[kind] = [x for x in merged[kind] if x.get("id") != item.get("id")] + [item]
        if "settings_page" in current:
            merged["settings_page"] = current["settings_page"]
        granted = sorted(self.m.granted(rt.plugin_id))
        try:
            validated = mf.validate_contributions(merged, granted)
        except AppError as e:
            raise rpc.RpcError(rpc.PERMISSION_DENIED if "permission" in e.user_message else rpc.INVALID_PARAMS,
                               e.user_message) from None
        self.m.dynamic[rt.plugin_id] = validated
        self.contributions_changed.emit(rt.plugin_id)
        reply(result=True)


def _find(spec: dict, element: str) -> dict:
    if spec.get("id") == element:
        return spec
    for c in spec.get("children", []):
        found = _find(c, element)
        if found:
            return found
    return {}
