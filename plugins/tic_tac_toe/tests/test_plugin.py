"""UI and event wiring tests with a test double that mirrors termora_plugin's API v1 signatures:
ui builders return dicts, column/row take children as arguments, buttons use ``label``,
Panel.render takes one spec dict and handlers are called with the panel's values."""
import importlib.util
from pathlib import Path
import sys
import types

ROOT = Path(__file__).resolve().parents[1]


class UI:
    @staticmethod
    def _node(kind, children=(), **props):
        node = {"type": kind, **{k: v for k, v in props.items() if v is not None}}
        if children:
            node["children"] = list(children)
        return node

    @staticmethod
    def column(*children, id=None):
        return UI._node("column", children, id=id)

    @staticmethod
    def row(*children, id=None):
        return UI._node("row", children, id=id)

    @staticmethod
    def heading(text, id=None):
        return UI._node("heading", text=text, id=id)

    @staticmethod
    def text(text, id=None, style=None):
        return UI._node("text", text=text, id=id, style=style)

    @staticmethod
    def button(id, label, style=None, enabled=True):
        return UI._node("button", id=id, label=label, style=style, enabled=enabled)

    @staticmethod
    def status(id, text="", level="info"):
        return UI._node("status", id=id, text=text, level=level)

    @staticmethod
    def divider():
        return UI._node("divider")


class Panel:
    def __init__(self):
        self.elements = {}
        self.handlers = {}

    def render(self, spec):
        assert isinstance(spec, dict), "render() takes one spec dict"

        def visit(node):
            assert isinstance(node, dict), "children must be ui nodes, not lists"
            if node.get("id"):
                self.elements[node["id"]] = node
            for child in node.get("children", []):
                visit(child)

        visit(spec)

    def update(self, element_id, **props):
        self.elements[element_id].update(props)

    def on(self, element_id, event="click"):
        def decorator(fn):
            self.handlers[(element_id, event)] = fn
            return fn
        return decorator

    def click(self, element_id):
        self.handlers[(element_id, "click")]({})


class Context:
    def __init__(self):
        self._panel = Panel()
        self.log = types.SimpleNamespace(warning=lambda message: None)

    def panel(self, panel_id):
        assert panel_id == "main"
        return self._panel


def load_plugin():
    fake = types.ModuleType("termora_plugin")
    fake.PermissionDenied = type("PermissionDenied", (Exception,), {})
    fake.ui = UI
    sys.modules["termora_plugin"] = fake
    spec = importlib.util.spec_from_file_location("tic_tac_toe_plugin_under_test", ROOT / "plugin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def started():
    plugin = load_plugin()
    ctx = Context()
    plugin.activate(ctx)
    return ctx._panel


def marks(panel):
    return [panel.elements["cell_%d" % i]["label"] for i in range(9)]


def test_activation_renders_board_and_registers_events():
    panel = started()
    assert all("cell_%d" % i in panel.elements for i in range(9))
    assert ("cell_0", "click") in panel.handlers
    assert ("new_game", "click") in panel.handlers
    assert ("reset", "click") in panel.handlers


def test_player_move_and_computer_response():
    panel = started()
    panel.click("cell_4")
    assert marks(panel).count("X") == 1
    assert marks(panel).count("O") == 1


def test_new_game_clears_board():
    panel = started()
    panel.click("cell_0")
    panel.click("new_game")
    assert marks(panel) == [" "] * 9
    assert panel.elements["game_status"]["text"] == "Your turn — you are X."


def test_occupied_square_is_ignored():
    panel = started()
    panel.click("cell_0")
    before = marks(panel)
    panel.click("cell_0")
    assert marks(panel) == before


def test_full_game_never_lets_human_win():
    panel = started()
    for _ in range(9):
        free = [i for i, m in enumerate(marks(panel)) if m == " "]
        if not free or "win" in panel.elements["game_status"]["text"].lower() or "draw" in panel.elements["game_status"]["text"].lower():
            break
        panel.click("cell_%d" % free[0])
    assert panel.elements["game_status"]["text"] != "You win! Great game."
