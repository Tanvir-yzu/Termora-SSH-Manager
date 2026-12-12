"""Minimal local test double for the Termora Plugin API used by this plugin."""

import sys
import types


class PluginError(Exception):
    pass


class PermissionDenied(PluginError):
    pass


class UserDenied(PluginError):
    pass


class Element:
    def __init__(self, kind, **props):
        self.kind = kind
        self.props = props
        self.children = []


class UI:
    @staticmethod
    def column(*children, id=None):
        return Element("column", id=id, children=list(children))

    @staticmethod
    def row(*children, id=None):
        return Element("row", id=id, children=list(children))

    @staticmethod
    def heading(text, id=None):
        return Element("heading", text=text, id=id)

    @staticmethod
    def text(text, id=None, style=None):
        return Element("text", text=text, id=id, style=style)

    @staticmethod
    def button(id, label, style=None, enabled=True):
        return Element("button", id=id, label=label, style=style, enabled=enabled)

    @staticmethod
    def input(id, label="", value="", placeholder=""):
        return Element("input", id=id, label=label, value=value, placeholder=placeholder)

    @staticmethod
    def status(id, text="", level="info"):
        return Element("status", id=id, text=text, level=level)


class Panel:
    def __init__(self):
        self.spec = None
        self.handlers = {}

    def render(self, spec):
        self.spec = spec

    def update(self, element_id, **props):
        element = self.find(element_id)
        if element is None:
            raise AssertionError(f"Unknown panel element: {element_id}")
        element.props.update(props)

    def find(self, element_id):
        def walk(node):
            if node.props.get("id") == element_id:
                return node
            for child in node.props.get("children", []):
                found = walk(child)
                if found:
                    return found
            return None
        return walk(self.spec) if self.spec else None

    def on(self, element_id, event="click"):
        def decorator(fn):
            self.handlers[(element_id, event)] = fn
            return fn
        return decorator


class FakeTermora:
    def __init__(self, plugin_dir, granted=None, settings=None):
        self.plugin_dir = plugin_dir
        self.granted = set(granted if granted is not None else {"register_sidebar"})
        self.settings = dict(settings or {})
        self.panel_obj = Panel()
        self.logs = []
        self.warnings = []
        self.panels = {"game": self.panel_obj}
        self.updates = []

    def install_module(self):
        module = types.ModuleType("termora_plugin")
        module.PluginError = PluginError
        module.PermissionDenied = PermissionDenied
        module.UserDenied = UserDenied
        module.PluginContext = object
        module.ui = UI

        class Log:
            def __init__(inner):
                pass
            def debug(inner, msg): self.logs.append(("debug", str(msg)))
            def info(inner, msg): self.logs.append(("info", str(msg)))
            def warning(inner, msg): self.logs.append(("warning", str(msg)))
            def error(inner, msg): self.logs.append(("error", str(msg)))

        class Settings:
            def get(inner, key, default=None):
                return self.settings.get(key, default)

        class Context:
            plugin_id = "com.tanvir.number_game"
            data_dir = str(self.plugin_dir)
            permissions = self.granted
            log = Log()
            settings = Settings()
            def panel(inner, panel_id):
                if "register_sidebar" not in self.granted:
                    raise PermissionDenied("register_sidebar permission required")
                return self.panel_obj

        module.Context = Context
        sys.modules["termora_plugin"] = module
        return Context()

    def activate(self):
        import importlib
        self.ctx = self.install_module()
        sys.modules.pop("plugin", None)
        self.plugin = importlib.import_module("plugin")
        self.plugin.activate(self.ctx)

    def click(self, panel, element, event="click", **values):
        del panel
        handler = self.panel_obj.handlers[(element, event)]
        handler(values)

    def find(self, panel, element):
        del panel
        return self.panel_obj.find(element)
