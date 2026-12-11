"""``termora_plugin`` — the API a plugin sees (module installed as ``termora_plugin`` in the plugin process).

A plugin's entry file defines ``activate(ctx)``::

    import termora_plugin as tp

    def activate(ctx: tp.PluginContext):
        ctx.log.info("hello")

        @ctx.on("on_server_select")
        def selected(server):
            ctx.panel("main").update("who", text=f"Selected {server['name']}")

        @ctx.command("say_hello")
        def hello(context):
            ctx.notify("Hello", f"from {ctx.plugin_id}")

        ctx.panel("main").render(tp.ui.column(tp.ui.heading("Hello"), tp.ui.text("…", id="who")))

Everything goes through Termora: the plugin never sees passwords, private keys or API keys, and each call
is checked against the permissions the user granted (``PermissionDenied`` otherwise).
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any


class PluginError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class PermissionDenied(PluginError):
    pass


class UserDenied(PluginError):
    pass


# ------------------------------------------------------------------------------------------------ UI builders
class ui:
    """Declarative UI elements. Termora renders them with its own widgets."""

    @staticmethod
    def _node(kind: str, children=(), **props) -> dict:
        node = {"type": kind, **{k: v for k, v in props.items() if v is not None}}
        if children:
            node["children"] = list(children)
        return node

    @staticmethod
    def column(*children, id: str | None = None) -> dict:
        return ui._node("column", children, id=id)

    @staticmethod
    def row(*children, id: str | None = None) -> dict:
        return ui._node("row", children, id=id)

    @staticmethod
    def heading(text: str, id: str | None = None) -> dict:
        return ui._node("heading", text=text, id=id)

    @staticmethod
    def text(text: str, id: str | None = None, style: str | None = None) -> dict:
        return ui._node("text", text=text, id=id, style=style)

    @staticmethod
    def button(id: str, label: str, style: str | None = None, enabled: bool = True) -> dict:
        return ui._node("button", id=id, label=label, style=style, enabled=enabled)

    @staticmethod
    def input(id: str, label: str = "", value: str = "", placeholder: str = "") -> dict:
        return ui._node("input", id=id, label=label, value=value, placeholder=placeholder)

    @staticmethod
    def textarea(id: str, label: str = "", value: str = "", placeholder: str = "", rows: int = 4,
                 monospace: bool = False) -> dict:
        return ui._node("textarea", id=id, label=label, value=value, placeholder=placeholder, rows=rows,
                        monospace=monospace)

    @staticmethod
    def checklist(id: str, items: list[dict], label: str = "") -> dict:
        return ui._node("checklist", id=id, label=label, items=items)

    @staticmethod
    def select(id: str, options: list[str], value: str = "", label: str = "") -> dict:
        return ui._node("select", id=id, options=options, value=value, label=label)

    @staticmethod
    def status(id: str, text: str = "", level: str = "info") -> dict:
        return ui._node("status", id=id, text=text, level=level)

    @staticmethod
    def outputs(id: str, tabs: list[dict] | None = None) -> dict:
        """Tabbed output panes: tabs = [{"id": .., "title": .., "text": .., "status": "running|ok|failed"}]."""
        return ui._node("outputs", id=id, tabs=tabs or [])

    @staticmethod
    def divider() -> dict:
        return ui._node("divider")


# ------------------------------------------------------------------------------------------------ context
class _Log:
    def __init__(self, ctx: PluginContext):
        self._ctx = ctx

    def _write(self, level: str, message: str) -> None:
        self._ctx._notify("log.write", {"level": level, "message": str(message)})

    def debug(self, message: str) -> None:
        self._write("debug", message)

    def info(self, message: str) -> None:
        self._write("info", message)

    def warning(self, message: str) -> None:
        self._write("warning", message)

    def error(self, message: str) -> None:
        self._write("error", message)


class Panel:
    def __init__(self, ctx: PluginContext, panel_id: str):
        self._ctx = ctx
        self.id = panel_id

    def render(self, spec: dict) -> None:
        """Replace the whole panel content (declarative spec built with ``ui``)."""
        self._ctx._request("ui.render", {"panel": self.id, "spec": spec})

    def update(self, element_id: str, **props) -> None:
        """Change properties of one element (text, value, enabled, items, tabs, level…)."""
        self._ctx._notify("ui.update", {"panel": self.id, "element": element_id, "props": props})

    def on(self, element_id: str, event: str = "click") -> Callable:
        """Decorator: ``@panel.on("run")`` → ``fn(values)`` where values = current input values of the panel."""
        def deco(fn: Callable) -> Callable:
            self._ctx._ui_handlers[(self.id, element_id, event)] = fn
            return fn
        return deco


class _Servers:
    def __init__(self, ctx: PluginContext):
        self._ctx = ctx

    def list(self) -> list[dict]:
        """Saved servers (id, name, host, port, username, group, tags, favorite). Needs read_servers."""
        return self._ctx._request("servers.list", {})

    def get(self, server_id: int) -> dict:
        return self._ctx._request("servers.get", {"id": int(server_id)})


class SshJob:
    """A command running on several servers. ``on_update(fn)`` receives one dict per server as results
    arrive: {"server_id", "status": queued|running|ok|failed|cancelled, "exit_code", "output", "error"}."""

    def __init__(self, ctx: PluginContext, job_id: str):
        self._ctx = ctx
        self.id = job_id

    def on_update(self, fn: Callable[[dict], None]) -> Callable:
        with self._ctx._lock:
            self._ctx._job_handlers[self.id] = fn
            backlog = self._ctx._job_backlog.pop(self.id, [])
        for update in backlog:                    # updates that arrived before the handler was set
            fn(update)
        return fn

    def cancel(self) -> None:
        self._ctx._request("ssh.cancel", {"job": self.id})


class _Ssh:
    def __init__(self, ctx: PluginContext):
        self._ctx = ctx

    def run_many(self, server_ids: list[int], command: str, timeout: float = 120) -> SshJob:
        """Run ``command`` on several servers through Termora's SSH service. Termora shows the command and
        the servers to the user, who must approve it (UserDenied otherwise). Needs execute_command."""
        res = self._ctx._request("ssh.run_many", {"servers": [int(s) for s in server_ids], "command": command,
                                                  "timeout": float(timeout)}, timeout=600)
        return SshJob(self._ctx, res["job"])


class _Sftp:
    def __init__(self, ctx: PluginContext):
        self._ctx = ctx

    def list_dir(self, server_id: int, path: str) -> list[dict]:
        """Directory listing (name, size, is_dir, modified). Needs access_sftp."""
        return self._ctx._request("sftp.list", {"server": int(server_id), "path": path}, timeout=120)


class _Settings:
    def __init__(self, ctx: PluginContext):
        self._ctx = ctx
        self.values: dict = {}

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._ctx._request("settings.set", {"key": key, "value": value})
        self.values[key] = value


class PluginContext:
    def __init__(self, peer, plugin_id: str, data_dir: str):
        self._peer = peer
        self.plugin_id = plugin_id
        self.data_dir = data_dir            # a folder the plugin may write to
        self.permissions: set[str] = set()
        self.log = _Log(self)
        self.servers = _Servers(self)
        self.ssh = _Ssh(self)
        self.sftp = _Sftp(self)
        self.settings = _Settings(self)
        self._hooks: dict[str, list[Callable]] = {}
        self._commands: dict[str, Callable] = {}
        self._ui_handlers: dict[tuple, Callable] = {}
        self._job_handlers: dict[str, Callable] = {}
        self._job_backlog: dict[str, list[dict]] = {}
        self._panels: dict[str, Panel] = {}
        self._settings_handlers: list[Callable] = []
        self._shutdown_handlers: list[Callable] = []
        self._lock = threading.Lock()

    # -- transport ----------------------------------------------------------------------------------------
    def _request(self, method: str, params: dict, timeout: float = 30.0):
        from app.plugins import rpc
        try:
            return self._peer.request(method, params, timeout=timeout)
        except rpc.RpcError as e:
            if e.code == rpc.PERMISSION_DENIED:
                raise PermissionDenied(e.code, e.message) from None
            if e.code == rpc.USER_DENIED:
                raise UserDenied(e.code, e.message) from None
            raise PluginError(e.code, e.message) from None

    def _notify(self, method: str, params: dict) -> None:
        self._peer.notify(method, params)

    # -- registration -------------------------------------------------------------------------------------
    def on(self, hook: str) -> Callable:
        """Decorator for hooks: on_server_connect, on_server_disconnect, on_terminal_open, on_command_run,
        on_server_select (only delivered when declared in the manifest and permitted)."""
        def deco(fn: Callable) -> Callable:
            self._hooks.setdefault(hook, []).append(fn)
            return fn
        return deco

    def command(self, command_id: str) -> Callable:
        """Decorator: handler for a command declared in the manifest. ``fn(context)``; context has
        {"source": "menu"|"server"|"terminal", "server": {...}?}."""
        def deco(fn: Callable) -> Callable:
            self._commands[command_id] = fn
            return fn
        return deco

    def panel(self, panel_id: str) -> Panel:
        if panel_id not in self._panels:
            self._panels[panel_id] = Panel(self, panel_id)
        return self._panels[panel_id]

    def on_settings_changed(self, fn: Callable[[dict], None]) -> Callable:
        self._settings_handlers.append(fn)
        return fn

    def on_shutdown(self, fn: Callable[[], None]) -> Callable:
        self._shutdown_handlers.append(fn)
        return fn

    def add_menu_item(self, item_id: str, title: str, command: str) -> None:
        self._request("contrib.add", {"kind": "menu_items", "item": {"id": item_id, "title": title,
                                                                     "command": command}})

    def add_context_menu(self, item_id: str, title: str, command: str, context: str) -> None:
        self._request("contrib.add", {"kind": "context_menus", "item": {"id": item_id, "title": title,
                                                                        "command": command, "context": context}})

    def register_command(self, command_id: str, title: str, fn: Callable) -> None:
        self._commands[command_id] = fn
        self._request("contrib.add", {"kind": "commands", "item": {"id": command_id, "title": title}})

    def add_sidebar_panel(self, panel_id: str, title: str, icon: str = "grid") -> Panel:
        self._request("contrib.add", {"kind": "sidebar_panels", "item": {"id": panel_id, "title": title,
                                                                         "icon": icon}})
        return self.panel(panel_id)

    # -- actions ------------------------------------------------------------------------------------------
    def notify(self, title: str, message: str = "", level: str = "info") -> None:
        """Show a Termora notification. Needs show_notifications."""
        self._request("notify", {"title": title, "message": message, "level": level})
