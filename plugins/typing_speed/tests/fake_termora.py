"""Small local Termora API test double for this plugin's tests."""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any


class PluginError(Exception):
    code = "plugin_error"


class PermissionDenied(PluginError):
    code = "permission_denied"


class UserDenied(PluginError):
    code = "user_denied"


class _Log:
    def __init__(self, owner):
        self.owner = owner

    def debug(self, msg): self.owner.logs.append(("debug", str(msg)))
    def info(self, msg): self.owner.logs.append(("info", str(msg)))
    def warning(self, msg): self.owner.logs.append(("warning", str(msg)))
    def error(self, msg): self.owner.logs.append(("error", str(msg)))


class _UI:
    @staticmethod
    def column(*children, id=None): return {"type": "column", "children": list(children), "id": id}
    @staticmethod
    def row(*children, id=None): return {"type": "row", "children": list(children), "id": id}
    @staticmethod
    def heading(text, id=None): return {"type": "heading", "text": text, "id": id}
    @staticmethod
    def text(text, id=None, style=None): return {"type": "text", "text": text, "id": id, "style": style}
    @staticmethod
    def button(id, label, style=None, enabled=True): return {"type": "button", "id": id, "label": label, "style": style, "enabled": enabled}
    @staticmethod
    def input(id, label="", value="", placeholder=""): return {"type": "input", "id": id, "label": label, "value": value, "placeholder": placeholder}
    @staticmethod
    def select(id, options, value="", label=""): return {"type": "select", "id": id, "options": options, "value": value, "label": label}
    @staticmethod
    def status(id, text="", level="info"): return {"type": "status", "id": id, "text": text, "level": level}
    @staticmethod
    def outputs(id, tabs=None): return {"type": "outputs", "id": id, "tabs": tabs or []}
    @staticmethod
    def divider(): return {"type": "divider"}


class _Panel:
    def __init__(self, owner, panel_id):
        self.owner, self.panel_id = owner, panel_id
        self.spec = None
        self.handlers = {}

    def render(self, spec):
        if "register_sidebar" not in self.owner.permissions:
            raise PermissionDenied("register_sidebar permission is required")
        self.spec = spec
        self.owner.panels[self.panel_id] = self
        self._index(spec)

    def _index(self, node):
        if isinstance(node, dict):
            element_id = node.get("id")
            if element_id:
                self.owner.elements[(self.panel_id, element_id)] = node
            for child in node.get("children", []):
                self._index(child)

    def update(self, element_id, **props):
        element = self.owner.elements.get((self.panel_id, element_id))
        if element is None:
            self.owner.warnings.append((self.panel_id, element_id))
            return
        element.update(props)
        self.owner.updates.append((self.panel_id, element_id, props))

    def on(self, element_id, event="click"):
        def decorator(fn):
            self.handlers[(element_id, event)] = fn
            return fn
        return decorator


class _Servers:
    def list(self): raise PermissionDenied("read_servers not granted")
    def get(self, server_id): raise PermissionDenied("read_servers not granted")


class _SSH:
    def run_many(self, *args, **kwargs): raise PermissionDenied("execute_command not granted")


class _SFTP:
    def list_dir(self, *args): raise PermissionDenied("access_sftp not granted")


class PluginContext:
    pass


class FakeTermora:
    def __init__(self, plugin_dir, granted=None, settings=None, servers=None,
                 ssh=None, sftp=None, approve=True):
        self.plugin_dir = Path(plugin_dir)
        manifest = json.loads((self.plugin_dir / "termora-plugin.json").read_text(encoding="utf-8"))
        self.permissions = set(granted if granted is not None else manifest.get("permissions", []))
        self.logs, self.warnings, self.updates = [], [], []
        self.panels, self.elements, self.notifications = {}, {}, []
        self.setting_writes, self.settings = [], dict(settings or {})
        self.ssh_runs, self.sftp_calls = [], []
        self.data_dir = str(self.plugin_dir / ".test_data")
        self.shutdown_handlers = []
        self.approve = approve
        self._module = None
        self.ctx = PluginContext()
        self.ctx.plugin_id = manifest["id"]
        self.ctx.data_dir = self.data_dir
        self.ctx.permissions = self.permissions
        self.ctx.log = _Log(self)
        self.ctx.ui = _UI
        self.ctx.panel = lambda panel_id: _Panel(self, panel_id)
        self.ctx.on_shutdown = self._on_shutdown
        self.ctx.on = self._on
        self.ctx.command = self._command
        self.ctx.servers = _Servers()
        self.ctx.ssh = _SSH()
        self.ctx.sftp = _SFTP()
        self.ctx.settings = types.SimpleNamespace(
            get=lambda key, default=None: self.settings.get(key, default),
            set=self._set_setting,
        )
        self.ctx.notify = self._notify
        self.ctx.register_command = lambda *a: None
        self.ctx.add_menu_item = lambda *a: None
        self.ctx.add_context_menu = lambda *a: None
        self.ctx.add_sidebar_panel = lambda *a: self.ctx.panel(a[0])
        self._handlers = {}
        self._hooks = {}

    def _on_shutdown(self, fn):
        self.shutdown_handlers.append(fn)
        return fn

    def _on(self, hook):
        def decorator(fn):
            self._hooks[hook] = fn
            return fn
        return decorator

    def _command(self, command_id):
        def decorator(fn):
            self._handlers[command_id] = fn
            return fn
        return decorator

    def _set_setting(self, key, value):
        self.settings[key] = value
        self.setting_writes.append((key, value))

    def _notify(self, *args, **kwargs):
        self.notifications.append((args, kwargs))

    def activate(self):
        module = types.ModuleType("termora_plugin")
        module.PluginContext = PluginContext
        module.PluginError = PluginError
        module.PermissionDenied = PermissionDenied
        module.UserDenied = UserDenied
        module.ui = _UI
        old = sys.modules.get("termora_plugin")
        sys.modules["termora_plugin"] = module
        try:
            spec = importlib.util.spec_from_file_location("typing_speed_plugin", self.plugin_dir / "plugin.py")
            loaded = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(loaded)
            self._module = loaded
            loaded.activate(self.ctx)
        finally:
            if old is None:
                sys.modules.pop("termora_plugin", None)
            else:
                sys.modules["termora_plugin"] = old
        return self

    def find(self, panel, element):
        return self.elements[(panel, element)]

    def click(self, panel, element, event="click", **values):
        target = self.panels[panel]
        current = {}
        for (p, eid), item in self.elements.items():
            if p == panel and item.get("type") in ("input", "select"):
                current[eid] = item.get("value", "")
        current.update(values)
        handler = target.handlers[(element, event)]
        return handler(current)

    def fire(self, hook, payload):
        return self._hooks[hook](payload)

    def run_command(self, command_id, context):
        return self._handlers[command_id](context)

    def change_settings(self, **values):
        self.settings.update(values)

    def shutdown(self):
        for fn in self.shutdown_handlers:
            fn()
