"""A stand-in for Termora so the plugin can be tested without the app (standard library only).

It provides the ``termora_plugin`` module (same ``ui`` builders and errors as Termora's SDK), a context with
panels, notifications and ``ctx.terminals``, and checks panel specs and updates the way Termora does.
"""
from __future__ import annotations

import importlib
import re
import sys
import threading
import types

ELEMENT_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,63}$")
TYPES = {"column", "row", "heading", "text", "button", "input", "textarea", "checklist", "select", "status",
         "outputs", "divider"}
NEEDS_ID = {"button", "input", "textarea", "checklist", "select", "status", "outputs"}
PROPS = {"heading": {"text"}, "text": {"text", "style"}, "button": {"label", "style", "enabled"},
         "input": {"label", "value", "placeholder", "enabled", "readonly", "copy", "size"},
         "textarea": {"label", "value", "placeholder", "rows", "monospace", "enabled"},
         "checklist": {"label", "items"}, "select": {"label", "options", "value"}, "status": {"text", "level"},
         "outputs": {"tabs"}, "divider": set(), "column": set(), "row": set()}


class PluginError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class PermissionDenied(PluginError):
    pass


class UserDenied(PluginError):
    pass


class ui:  # same builders as Termora's SDK (app/plugins/host/sdk.py)
    @staticmethod
    def _node(kind, children=(), **props):
        node = {"type": kind, **{k: v for k, v in props.items() if v is not None}}
        if children:
            node["children"] = list(children)
        return node

    column = staticmethod(lambda *c, id=None: ui._node("column", c, id=id))
    row = staticmethod(lambda *c, id=None: ui._node("row", c, id=id))
    heading = staticmethod(lambda text, id=None: ui._node("heading", text=text, id=id))
    text = staticmethod(lambda text, id=None, style=None: ui._node("text", text=text, id=id, style=style))
    button = staticmethod(lambda id, label, style=None, enabled=True:
                          ui._node("button", id=id, label=label, style=style, enabled=enabled))
    input = staticmethod(lambda id, label="", value="", placeholder="":
                         ui._node("input", id=id, label=label, value=value, placeholder=placeholder))
    checklist = staticmethod(lambda id, items, label="": ui._node("checklist", id=id, label=label, items=items))
    select = staticmethod(lambda id, options, value="", label="":
                          ui._node("select", id=id, options=options, value=value, label=label))
    status = staticmethod(lambda id, text="", level="info": ui._node("status", id=id, text=text, level=level))
    divider = staticmethod(lambda: ui._node("divider"))


def check_spec(spec, depth=0, ids=None) -> dict:
    ids = {} if ids is None else ids
    assert isinstance(spec, dict) and spec.get("type") in TYPES, spec
    assert depth <= 6, "too deep"
    kind = spec["type"]
    if "id" in spec:
        assert ELEMENT_ID.match(spec["id"]) and spec["id"] not in ids, spec
        ids[spec["id"]] = spec
    else:
        assert kind not in NEEDS_ID, f"{kind} needs an id"
    for k in spec:
        assert k in PROPS[kind] | {"type", "id", "children"}, f"{kind} has no property {k}"
    for c in spec.get("children", []):
        check_spec(c, depth + 1, ids)
    return ids


class Panel:
    def __init__(self, ctx, pid):
        self.ctx, self.id = ctx, pid
        self.spec = None
        self.elements: dict = {}
        self.handlers: dict = {}
        self.lock = threading.Lock()

    def render(self, spec):
        self.elements = check_spec(spec)
        self.spec = spec

    def update(self, element_id, **props):
        with self.lock:
            el = self.elements.get(element_id)
            assert el is not None, f"unknown element {element_id}"
            for k in props:
                assert k in PROPS[el["type"]], f"{el['type']} cannot update {k}"
            el.update(props)

    def on(self, element_id, event="click"):
        def deco(fn):
            assert element_id in self.elements or self.spec is None, element_id
            self.handlers[(element_id, event)] = fn
            return fn
        return deco

    def get(self, element_id) -> dict:
        return self.elements[element_id]

    def values(self) -> dict:
        out = {}
        for eid, el in self.elements.items():
            if el["type"] in ("input", "select"):
                out[eid] = el.get("value", "")
            elif el["type"] == "checklist":
                out[eid] = [it["value"] for it in el.get("items", []) if it.get("checked")]
        return out

    def click(self, element_id, **values):
        el = self.elements[element_id]
        assert el.get("enabled", True), f"{element_id} is disabled"
        v = self.values()
        v.update(values)
        return self.handlers[(element_id, "click")](v)


class FakeTerminals:
    """``ctx.terminals`` with one or more pretend terminals."""

    def __init__(self, ctx, granted):
        self.ctx = ctx
        self.granted = granted
        self.terms = {"t1": {"id": "t1", "title": "SSH: web1", "kind": "ssh", "server": None, "cols": 100,
                             "rows": 30, "running": True, "watching": False}}
        self.handlers: dict = {}
        self.input_allowed: set = set()
        self.approve = True
        self.approvals: list = []
        self.written: list = []
        self.seq = 0
        self.watch_calls = 0
        self.revoked: list = []

    def _need(self, perm):
        if perm not in self.granted:
            raise PermissionDenied(-32001, f"The '{perm}' permission was not granted.")

    def list(self):
        self._need("read_terminal_screen")
        return [dict(t, watching=t["id"] in self.handlers) for t in self.terms.values()]

    def watch(self, tid, on_output, on_closed=None):
        self._need("read_terminal_screen")
        if tid not in self.terms:
            raise PluginError(-32602, f"No open terminal with id {tid}")
        self.watch_calls += 1
        self.handlers[tid] = (on_output, on_closed)
        return {**self.terms[tid], "watching": True, "snapshot": "\x1b[0muser@web1:~$ ", "seq": self.seq}

    def unwatch(self, tid):
        self.handlers.pop(tid, None)
        self.input_allowed.discard(tid)

    def request_input(self, tid, reason=""):
        self._need("send_terminal_input")
        self.approvals.append((tid, reason))
        if not self.approve:
            raise UserDenied(-32003, "The user did not allow typing into this terminal.")
        self.input_allowed.add(tid)
        return True

    def revoke_input(self, tid):
        self.input_allowed.discard(tid)
        self.revoked.append(tid)

    def write(self, tid, data):
        if "send_terminal_input" in self.granted and tid in self.input_allowed:
            self.written.append(data)

    # -- driving the fake from tests ---------------------------------------------------------------------------
    def emit(self, tid, data):
        self.seq += 1
        handler = self.handlers.get(tid)
        if handler:
            handler[0](data, {"cols": 100, "rows": 30, "seq": self.seq})

    def close(self, tid):
        self.terms.pop(tid, None)
        handler = self.handlers.pop(tid, None)
        if handler and handler[1]:
            handler[1]()


class FakeTunnel:
    """``ctx.tunnel``: the user's tunnel program, driven by the test (no ngrok/cloudflared needed)."""

    def __init__(self, ctx, granted):
        self.ctx, self.granted = ctx, granted
        self.available = [{"key": "cloudflared", "name": "Cloudflare quick tunnel", "note": "No account needed."}]
        self.approve = True
        self.calls: list = []           # (port, provider, minutes, reason)
        self.on_state = None
        self.active = False
        self.stops = 0
        self.gate = None                # a threading.Event the user "answers" with, when a test wants to wait

    def _need(self):
        if "open_public_tunnel" not in self.granted:
            raise PermissionDenied(-32001, "The 'open_public_tunnel' permission was not granted.")

    def providers(self):
        self._need()
        return list(self.available)

    def start(self, port, provider="", minutes=60, reason="", on_state=None):
        self._need()
        if minutes not in (0, 30, 60, 240) or not 1024 <= port <= 65535:
            raise PluginError(-32602, "bad port or time limit")
        self.calls.append((port, provider, minutes, reason))
        self.on_state = on_state
        if self.gate is not None:
            self.gate.wait(10)
        if not self.approve:
            raise UserDenied(-32003, "The user did not allow internet sharing.")
        self.active = True
        on_state("starting", "", "Connecting to Cloudflare quick tunnel…")
        return {"provider": provider, "name": "Cloudflare quick tunnel", "minutes": minutes}

    def stop(self):
        self.stops += 1
        was, self.active = self.active, False
        if was and self.on_state:
            self.on_state("stopped", "", "Internet sharing stopped.")
        return was

    # -- driving the fake from tests ---------------------------------------------------------------------------
    def emit(self, state, url="", message=""):
        if state in ("stopped", "failed"):
            self.active = False
        self.on_state(state, url, message)


class Log:
    def __init__(self):
        self.lines = []

    def __getattr__(self, level):
        return lambda msg: self.lines.append((level, str(msg)))


class Context:
    def __init__(self, granted):
        self.plugin_id = "com.tanvir.live_share"
        self.permissions = set(granted)
        self.log = Log()
        self.terminals = FakeTerminals(self, self.permissions)
        self.tunnel = FakeTunnel(self, self.permissions)
        self.notifications = []
        self._panels = {}
        self._shutdown = []

    def panel(self, pid):
        return self._panels.setdefault(pid, Panel(self, pid))

    def notify(self, title, message="", level="info"):
        if "show_notifications" not in self.permissions:
            raise PermissionDenied(-32001, "The 'show_notifications' permission was not granted.")
        self.notifications.append((title, message))

    def on_shutdown(self, fn):
        self._shutdown.append(fn)
        return fn

    def shutdown(self):
        for fn in self._shutdown:
            fn()


ALL = {"register_sidebar", "read_terminal_screen", "send_terminal_input", "access_network", "show_notifications",
       "open_public_tunnel"}


def load(granted=ALL):
    """Import the plugin with the fake SDK and activate it; returns (ctx, plugin)."""
    module = types.ModuleType("termora_plugin")
    for name in ("ui", "PluginError", "PermissionDenied", "UserDenied"):
        setattr(module, name, globals()[name])
    sys.modules["termora_plugin"] = module
    sys.modules.pop("plugin", None)
    plugin_module = importlib.import_module("plugin")
    ctx = Context(granted)
    plugin = plugin_module.activate(ctx)
    return ctx, plugin
