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
TERMINAL_FLUSH_MS = 30              # terminal output is batched per plugin and terminal
TERMINAL_CHUNK = 64_000             # characters per terminal.output notification
MAX_TERMINAL_INPUT = 8_000          # characters per terminal.write
TUNNEL_MINUTES = (0, 30, 60, 240)   # internet tunnel time limits a plugin may ask for (0 = until stopped)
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
        # Terminal sharing. watch[plugin id][terminal id] = {"rt", "peer", "buf": [str], "input": bool, "seq": int}.
        # Only touched on the GUI thread.
        self.watch: dict[str, dict[str, dict]] = {}
        # Hook for tests / the UI: approve_input(plugin_name, terminal_title, reason) -> bool (GUI thread)
        self.input_approver: Callable | None = None
        self._pending_input: set[str] = set()
        self._flush_timer = None
        # Internet tunnels (ngrok / Cloudflare / LocalXpose through app.services.public_tunnel), one per plugin:
        # tunnels[plugin id] = {"rt", "peer", "tunnel", "timer", "port", "provider", "minutes"}. GUI thread only.
        self.tunnels: dict[str, dict] = {}
        # Hooks for tests / the UI: approve_tunnel(plugin_name, provider, port, minutes, reason, unchecked=bool)
        # -> bool (GUI thread); tunnel_providers() -> [Provider]; tunnel_factory(parent) -> PublicTunnel-like
        # object; socket_checker(rt, plan) raises OSError unless the plugin serves its tunnel socket;
        # forwarder_factory(rt, plan) -> SocketForwarder-like object (Unix socket tunnels, see tunnel_forwarder).
        self.tunnel_approver: Callable | None = None
        self.tunnel_providers: Callable | None = None
        self.tunnel_factory: Callable | None = None
        self.socket_checker: Callable | None = None
        self.forwarder_factory: Callable | None = None
        self._pending_tunnel: set[str] = set()
        terminals = getattr(self.ctx, "terminals", None)
        if terminals is not None:
            terminals.output.connect(self._terminal_output)
            terminals.closed.connect(self._terminal_closed)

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
            "terminal.list": self._terminal_list, "terminal.subscribe": self._terminal_subscribe,
            "terminal.unsubscribe": self._terminal_unsubscribe, "terminal.request_input": self._terminal_request_input,
            "terminal.revoke_input": self._terminal_revoke_input,
            "tunnel.providers": self._tunnel_providers, "tunnel.start": self._tunnel_start,
            "tunnel.stop": self._tunnel_stop,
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
        elif method == "terminal.write":
            try:
                self._terminal_write(rt, params)
            except rpc.RpcError as e:
                self.m.logger.write(rt.plugin_id, "warning", f"terminal.write rejected: {e.message}")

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
        self.release_terminals(plugin_id)
        self._on_gui(lambda: self._end_tunnel(plugin_id, "The plugin stopped."))

    # -- terminals (watch / type) ---------------------------------------------------------------------------
    def _plugin_name(self, plugin_id: str) -> str:
        plugin = self.m.registry.get(plugin_id)
        return plugin.name if plugin else plugin_id

    def _gui_reply(self, reply, fn: Callable) -> None:
        """Run ``fn`` on the GUI thread and reply with its result (or its RpcError)."""
        def run() -> None:
            try:
                reply(result=fn())
            except rpc.RpcError as e:
                reply(error=e)
            except Exception as e:  # noqa: BLE001 - never leave the plugin waiting
                log.warning("Terminal request failed: %s", e)
                reply(error=rpc.RpcError(rpc.INTERNAL_ERROR, f"{type(e).__name__}: {e}"[:300]))
        self._on_gui(run)

    def _terminal_view(self, tid: str, plugin_id: str) -> dict | None:
        info = self.ctx.terminals.info(tid)
        if info is None:
            return None
        server = info.get("server")
        return {"id": tid, "title": str(info.get("title", ""))[:200], "kind": str(info.get("kind", "")),
                "server": server_view(server) if server is not None and "read_servers" in self.m.granted(plugin_id)
                else None,
                "cols": int(info.get("cols") or 80), "rows": int(info.get("rows") or 24),
                "running": bool(info.get("running")),
                "watching": tid in self.watch.get(plugin_id, {})}

    def _terminal_list(self, rt, params, reply) -> None:
        self._require(rt, "read_terminal_screen")
        self._gui_reply(reply, lambda: [v for v in (self._terminal_view(t, rt.plugin_id)
                                                    for t in self.ctx.terminals.ids()) if v])

    def _watched(self, rt, tid) -> dict:
        sub = self.watch.get(rt.plugin_id, {}).get(tid) if isinstance(tid, str) else None
        if sub is None:
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"Terminal '{tid}' is not being watched by this plugin.")
        return sub

    def _terminal_subscribe(self, rt, params, reply) -> None:
        self._require(rt, "read_terminal_screen")
        tid = params.get("terminal")

        def run() -> dict:
            pane = self.ctx.terminals.get(tid)
            view = self._terminal_view(tid, rt.plugin_id) if pane is not None else None
            if view is None:
                raise rpc.RpcError(rpc.INVALID_PARAMS, f"No open terminal with id {tid}")
            subs = self.watch.setdefault(rt.plugin_id, {})
            if tid not in subs or not self._alive(subs[tid]):
                subs[tid] = {"rt": rt, "peer": rt.peer, "buf": [], "input": False, "seq": 0}
                self.ctx.log_activity("plugin", f"Plugin {self._plugin_name(rt.plugin_id)} started watching the "
                                      f"terminal {view['title']}", "warning")
                self.m.logger.write(rt.plugin_id, "info", f"Watching terminal {view['title']}")
                self._update_marker(tid)
            else:
                self._flush_one(tid, subs[tid])   # already watching: send what is pending before the snapshot
            # Output chunks numbered above "seq" come after this snapshot (a second viewer can start from it).
            return {**view, "watching": True, "snapshot": pane.share_snapshot(), "seq": subs[tid]["seq"]}
        self._gui_reply(reply, run)

    def _terminal_unsubscribe(self, rt, params, reply) -> None:
        tid = params.get("terminal")
        self._gui_reply(reply, lambda: self._drop(rt.plugin_id, tid))

    def _terminal_request_input(self, rt, params, reply) -> None:
        self._require(rt, "send_terminal_input")
        tid = params.get("terminal")
        reason = str(params.get("reason") or "")[:300]
        if rt.plugin_id in self._pending_input:
            raise rpc.RpcError(rpc.UNAVAILABLE, "Another typing request of this plugin is waiting for approval.")
        self._pending_input.add(rt.plugin_id)

        def run() -> bool:
            try:
                sub = self._watched(rt, tid)
                if sub["input"]:
                    return True
                info = self.ctx.terminals.info(tid) or {}
                title = str(info.get("title", tid))
                name = self._plugin_name(rt.plugin_id)
                try:
                    approve = self.input_approver or self._default_input_approver
                    ok = bool(approve(name, title, reason))
                except Exception as e:  # noqa: BLE001 - a broken dialog must not approve anything
                    log.warning("Input approval dialog failed: %s", e)
                    ok = False
                if not ok:
                    self.m.logger.write(rt.plugin_id, "warning", f"User denied typing into terminal {title}")
                    raise rpc.RpcError(rpc.USER_DENIED, "The user did not allow typing into this terminal.")
                sub = self.watch.get(rt.plugin_id, {}).get(tid)      # may have ended while the dialog was open
                if sub is None:
                    raise rpc.RpcError(rpc.INVALID_PARAMS, "The terminal is no longer being watched.")
                sub["input"] = True
                self.ctx.log_activity("plugin", f"Plugin {name} may now type into the terminal {title}", "warning")
                self.m.logger.write(rt.plugin_id, "info", f"Allowed to type into terminal {title}")
                self._update_marker(tid)
                return True
            finally:
                self._pending_input.discard(rt.plugin_id)
        self._gui_reply(reply, run)

    def _default_input_approver(self, plugin_name: str, title: str, reason: str) -> bool:
        from app.ui.components.plugins.approval import TerminalInputApprovalDialog
        return TerminalInputApprovalDialog(plugin_name, title, reason).exec() == 1

    def _terminal_revoke_input(self, rt, params, reply) -> None:
        tid = params.get("terminal")

        def run() -> bool:
            sub = self.watch.get(rt.plugin_id, {}).get(tid) if isinstance(tid, str) else None
            if sub is not None and sub["input"]:
                sub["input"] = False
                self.m.logger.write(rt.plugin_id, "info", f"Stopped typing into terminal {tid}")
                self._update_marker(tid)
            return True
        self._gui_reply(reply, run)

    def _terminal_write(self, rt, params) -> None:
        self._require(rt, "send_terminal_input")
        tid, data = params.get("terminal"), params.get("data")
        if not isinstance(data, str) or not data or len(data) > MAX_TERMINAL_INPUT:
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"Input must be text of 1 to {MAX_TERMINAL_INPUT} characters.")
        data = data.replace("\x00", "")

        def run() -> None:
            sub = self.watch.get(rt.plugin_id, {}).get(tid) if isinstance(tid, str) else None
            if sub is None or not sub["input"]:
                self.m.logger.write(rt.plugin_id, "warning", f"terminal.write rejected: typing into {tid} "
                                    "was not allowed by the user")
                return
            pane = self.ctx.terminals.get(tid)
            if pane is not None:
                pane.share_write(data)
        self._on_gui(run)

    def _drop(self, plugin_id: str, tid) -> bool:
        subs = self.watch.get(plugin_id, {})
        if not isinstance(tid, str) or subs.pop(tid, None) is None:
            return False
        if not subs:
            self.watch.pop(plugin_id, None)
        self.m.logger.write(plugin_id, "info", f"Stopped watching terminal {tid}")
        self._update_marker(tid)
        return True

    def release_terminals(self, plugin_id: str) -> None:
        """The plugin stopped: end every watch and typing grant it had (also called on crash/restart)."""
        def run() -> None:
            for tid in list(self.watch.get(plugin_id, {})):
                self._drop(plugin_id, tid)
        self._on_gui(run)

    def _update_marker(self, tid: str) -> None:
        pane = self.ctx.terminals.get(tid)
        if pane is None or not hasattr(pane, "share_marker"):
            return
        names, typing = [], False
        for pid, subs in self.watch.items():
            if tid in subs:
                names.append(self._plugin_name(pid))
                typing = typing or subs[tid]["input"]
        text = ""
        if names:
            text = "● Shared with " + ", ".join(names) + (" · can type" if typing else " · watch only")
        try:
            pane.share_marker(text)
        except RuntimeError:          # pane already deleted
            pass

    def _alive(self, sub: dict) -> bool:
        rt = sub["rt"]
        return rt.peer is sub["peer"] and rt.state in ("starting", "running")

    def _terminal_output(self, tid: str, data: str) -> None:
        queued = False
        for subs in self.watch.values():
            sub = subs.get(tid)
            if sub is not None:
                sub["buf"].append(data)
                queued = True
        if queued:
            if self._flush_timer is None:
                from PySide6.QtCore import QTimer
                self._flush_timer = QTimer(self.gui, singleShot=True, interval=TERMINAL_FLUSH_MS,
                                           timeout=self._flush_terminals)
            if not self._flush_timer.isActive():
                self._flush_timer.start()

    def _flush_terminals(self) -> None:
        for pid, subs in list(self.watch.items()):
            for tid, sub in list(subs.items()):
                if not self._alive(sub):
                    self._drop(pid, tid)
                    continue
                self._flush_one(tid, sub)

    def _flush_one(self, tid: str, sub: dict) -> None:
        if not sub["buf"]:
            return
        data, sub["buf"] = "".join(sub["buf"]), []
        info = self.ctx.terminals.info(tid) or {}
        size = {"cols": int(info.get("cols") or 80), "rows": int(info.get("rows") or 24)}
        for i in range(0, len(data), TERMINAL_CHUNK):
            sub["seq"] += 1
            sub["rt"].notify("terminal.output", {"terminal": tid, "data": data[i:i + TERMINAL_CHUNK],
                                                 "seq": sub["seq"], **size})

    def _terminal_closed(self, tid: str) -> None:
        for pid, subs in list(self.watch.items()):
            sub = subs.get(tid)
            if sub is None:
                continue
            if sub["buf"]:
                self._flush_terminals()
            if self._alive(sub):
                sub["rt"].notify("terminal.closed", {"terminal": tid})
            self._drop(pid, tid)

    # -- internet tunnel ------------------------------------------------------------------------------------
    def _providers(self) -> list:
        if self.tunnel_providers is not None:
            return list(self.tunnel_providers())
        from app.services.public_tunnel import available_providers
        return available_providers()

    def _tunnel_providers(self, rt, params, reply) -> None:
        self._require(rt, "open_public_tunnel")
        self._gui_reply(reply, lambda: [{"key": p.key, "name": p.name, "note": p.note} for p in self._providers()])

    def _tunnel_start(self, rt, params, reply) -> None:
        """Put 127.0.0.1:<port> on the internet with the user's tunnel agent, after the user confirms in a
        Termora dialog that names the provider. Termora stops it after the time limit, when the plugin stops or
        asks, and when Termora closes. State changes reach the plugin as ``tunnel.state`` notifications.

        A plugin in the Linux sandbox without access_network has no network, so it shares a Unix socket instead
        (``socket: true``): Termora forwards a 127.0.0.1 port to it. Which mode applies is decided by the
        plugin's sandbox plan, never by the plugin."""
        self._require(rt, "open_public_tunnel")
        plan = getattr(getattr(rt, "process", None), "sandbox", None)
        socket_mode = bool(plan is not None and getattr(plan, "tunnel_socket", False))
        use_socket = params.get("socket") is True
        try:
            port = 0 if use_socket else int(params.get("port"))
            minutes = int(params.get("minutes", 60))
        except (TypeError, ValueError):
            raise rpc.RpcError(rpc.INVALID_PARAMS, "port and minutes must be numbers.") from None
        if socket_mode and not use_socket:
            raise rpc.RpcError(rpc.INVALID_PARAMS, "This plugin runs in the sandbox without network access, so "
                               "Termora cannot reach a port it opens. Serve on ctx.tunnel.socket_path() and call "
                               "ctx.tunnel.start() without a port.")
        if use_socket and not socket_mode:
            raise rpc.RpcError(rpc.INVALID_PARAMS, "Sharing a Unix socket only works in the Linux sandbox without "
                               "network access. Pass the 127.0.0.1 port the plugin listens on instead.")
        if not use_socket and not 1024 <= port <= 65535:
            raise rpc.RpcError(rpc.INVALID_PARAMS, "port must be between 1024 and 65535.")
        if minutes not in TUNNEL_MINUTES:
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"minutes must be one of {', '.join(map(str, TUNNEL_MINUTES))}.")
        key = str(params.get("provider") or "")
        reason = str(params.get("reason") or "")[:400]
        if rt.plugin_id in self._pending_tunnel:
            raise rpc.RpcError(rpc.UNAVAILABLE, "Another internet sharing request of this plugin is waiting.")
        self._pending_tunnel.add(rt.plugin_id)

        def run() -> dict:
            try:
                old = self.tunnels.get(rt.plugin_id)
                if old is not None and old["tunnel"].active:
                    raise rpc.RpcError(rpc.UNAVAILABLE, "This plugin already has an internet link running.")
                provider = next((p for p in self._providers() if not key or p.key == key), None)
                if provider is None:
                    raise rpc.RpcError(rpc.INVALID_PARAMS, "That tunnel program (ngrok, cloudflared or loclx) is "
                                       "not installed. See Settings → Internet Sharing.")
                name = self._plugin_name(rt.plugin_id)
                self._check_source(rt, port, plan if socket_mode else None)     # before asking the user anything
                try:
                    approve = self.tunnel_approver or self._default_tunnel_approver
                    # unchecked: the plugin can reach the network (or there is no sandbox), so Termora cannot
                    # fully check what it puts online; the dialog says so.
                    ok = bool(approve(name, provider, port, minutes, reason, unchecked=not socket_mode))
                except Exception as e:  # noqa: BLE001 - a broken dialog must not approve anything
                    log.warning("Tunnel approval dialog failed: %s", e)
                    ok = False
                if not ok:
                    self.m.logger.write(rt.plugin_id, "warning", "User denied internet sharing")
                    raise rpc.RpcError(rpc.USER_DENIED, "The user did not allow sharing over the internet.")
                if self.m.state(rt.plugin_id)[0] not in ("starting", "running") or rt.peer is None:
                    raise rpc.RpcError(rpc.UNAVAILABLE, "The plugin stopped.")
                self._check_source(rt, port, plan if socket_mode else None)     # again: the dialog may
                forwarder = None                                                  # have been open a while
                if socket_mode:
                    if self.forwarder_factory is not None:
                        forwarder = self.forwarder_factory(rt, plan)
                    else:
                        from app.plugins.tunnel_forwarder import (
                            SocketForwarder,
                            unix_connector,
                        )
                        forwarder = SocketForwarder(unix_connector(plan.tunnel_socket_host, rt.process.pid),
                                                    name=rt.plugin_id)
                    try:
                        local_port = forwarder.start()
                    except OSError as e:
                        raise rpc.RpcError(rpc.INTERNAL_ERROR, f"Could not start the forwarder: {e}") from None
                else:
                    local_port = port
                if self.tunnel_factory is not None:
                    tunnel = self.tunnel_factory(self.gui)
                else:
                    from app.services.public_tunnel import PublicTunnel
                    tunnel = PublicTunnel(self.gui)
                from PySide6.QtCore import QTimer
                entry = {"rt": rt, "peer": rt.peer, "tunnel": tunnel, "port": port, "provider": provider,
                         "minutes": minutes, "timer": QTimer(self.gui, singleShot=True), "forwarder": forwarder}
                entry["timer"].timeout.connect(lambda: self._end_tunnel(
                    rt.plugin_id, f"Internet sharing stopped after the {_minutes_text(minutes)} time limit."))
                # state_changed comes from worker threads: hop to the GUI thread first
                tunnel.state_changed.connect(lambda state, text: self._on_gui(
                    lambda: self._tunnel_state(rt.plugin_id, entry, state, text)))
                self.tunnels[rt.plugin_id] = entry
                try:
                    tunnel.start(provider, local_port)
                except OSError as e:
                    self.tunnels.pop(rt.plugin_id, None)
                    _stop_forwarder(entry)
                    raise rpc.RpcError(rpc.INTERNAL_ERROR, f"Could not start {provider.name}: {e}") from None
                where = "its sandbox socket" if socket_mode else f"port {port}"
                self.ctx.log_activity("plugin", f"Plugin {name} started internet sharing via {provider.name} "
                                      f"({where}, {_minutes_text(minutes)})", "warning")
                self.m.logger.write(rt.plugin_id, "info", f"Internet sharing via {provider.name} from {where}")
                return {"provider": provider.key, "name": provider.name, "minutes": minutes}
            finally:
                self._pending_tunnel.discard(rt.plugin_id)
        self._gui_reply(reply, run)

    def _check_source(self, rt, port: int, plan) -> None:
        """What goes online must be the plugin's own: its Unix socket (sandbox) or a port it listens on."""
        if plan is None:
            self._check_port_owner(rt, port)
            return
        try:
            if self.socket_checker is not None:
                self.socket_checker(rt, plan)
            else:
                from app.plugins.tunnel_forwarder import check_plugin_socket
                check_plugin_socket(plan.tunnel_socket_host, rt.process.pid if rt.process else 0)
        except OSError as e:
            self.m.logger.write(rt.plugin_id, "warning", f"Internet sharing refused: {e}")
            raise rpc.RpcError(rpc.INVALID_PARAMS, f"{e} Listen on ctx.tunnel.socket_path() before starting "
                               "the tunnel.") from None

    def _check_port_owner(self, rt, port: int) -> None:
        """A plugin may only publish a port its own host process listens on (never another program's)."""
        from app.plugins.port_owner import plugin_owns_port
        pid = rt.process.pid if getattr(rt, "process", None) is not None else 0
        if not plugin_owns_port(port, pid):
            self.m.logger.write(rt.plugin_id, "warning", f"Internet sharing refused: port {port} is not the plugin's")
            raise rpc.RpcError(rpc.INVALID_PARAMS,
                               f"Port {port} is not served by this plugin (or Termora could not confirm it). "
                               "A plugin can only put a port on the internet that its own process listens on.")

    def _default_tunnel_approver(self, plugin_name: str, provider, port: int, minutes: int, reason: str,
                                 unchecked: bool = True) -> bool:
        from app.ui.components.plugins.approval import TunnelApprovalDialog
        return TunnelApprovalDialog(plugin_name, provider.name, provider.note, port, _minutes_text(minutes),
                                    reason, unchecked=unchecked).exec() == 1

    def _tunnel_state(self, plugin_id: str, entry: dict, state: str, text: str) -> None:
        if self.tunnels.get(plugin_id) is not entry:
            return                                  # an older tunnel of this plugin
        from app.services.public_tunnel import FAILED, RUNNING, STOPPED
        tunnel = entry["tunnel"]
        if state == RUNNING and entry["minutes"] and not entry["timer"].isActive():
            entry["timer"].start(entry["minutes"] * 60 * 1000)
        if state in (STOPPED, FAILED):
            entry["timer"].stop()
            _stop_forwarder(entry)
            self.tunnels.pop(plugin_id, None)
            self.ctx.log_activity("plugin", f"Plugin {self._plugin_name(plugin_id)} internet sharing ended")
        self._tell_tunnel(entry, state, tunnel.url if state == RUNNING else "", "" if state == RUNNING else text)

    def _tell_tunnel(self, entry: dict, state: str, url: str, message: str) -> None:
        rt = entry["rt"]
        if rt.peer is entry["peer"] and rt.state in ("starting", "running"):
            rt.notify("tunnel.state", {"state": state, "url": url, "message": message[:500],
                                       "provider": entry["provider"].name})

    def _end_tunnel(self, plugin_id: str, message: str) -> bool:
        entry = self.tunnels.pop(plugin_id, None)
        if entry is None:
            return False
        entry["timer"].stop()
        try:
            entry["tunnel"].stop()
        except Exception as e:  # noqa: BLE001 - stopping must never fail loudly
            log.warning("Stopping a plugin tunnel failed: %s", e)
        _stop_forwarder(entry)
        self.ctx.log_activity("plugin", f"Plugin {self._plugin_name(plugin_id)} internet sharing stopped")
        self.m.logger.write(plugin_id, "info", message)
        self._tell_tunnel(entry, "stopped", "", message)
        return True

    def _tunnel_stop(self, rt, params, reply) -> None:
        self._gui_reply(reply, lambda: self._end_tunnel(rt.plugin_id, "Internet sharing stopped."))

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


def _stop_forwarder(entry: dict) -> None:
    """Stop the Unix socket forwarder of a tunnel entry, if it has one (safe to call more than once)."""
    forwarder = entry.get("forwarder")
    if forwarder is None:
        return
    try:
        forwarder.stop()
    except Exception as e:  # noqa: BLE001 - stopping must never fail loudly
        log.warning("Stopping a plugin tunnel forwarder failed: %s", e)


def _minutes_text(minutes: int) -> str:
    if not minutes:
        return "no time limit"
    return f"{minutes} minutes" if minutes < 60 else ("1 hour" if minutes == 60 else f"{minutes // 60} hours")


def _find(spec: dict, element: str) -> dict:
    if spec.get("id") == element:
        return spec
    for c in spec.get("children", []):
        found = _find(c, element)
        if found:
            return found
    return {}
