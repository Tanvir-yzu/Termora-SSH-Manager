"""Declarative UI protocol: what a plugin may ask Termora to display.

Plugins never touch Qt widgets; they send JSON specs that Termora validates here and renders with its own
widgets (app/ui/components/plugins/declarative.py). Specs are limited in depth, size and element types.
"""
from __future__ import annotations

import re

from app.core.errors import ValidationError

TYPES = {"column", "row", "heading", "text", "button", "input", "textarea", "checklist", "select", "status",
         "outputs", "divider"}
CONTAINERS = {"column", "row"}
LEVELS = ("info", "success", "warning", "error", "running")
TAB_STATUS = ("queued", "running", "ok", "failed", "cancelled", "")
MAX_DEPTH = 6
MAX_NODES = 400
MAX_TEXT = 200_000
_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,63}$")

# props each element type may carry (beyond type/id/children) and how to clean them
_PROPS = {
    "heading": {"text"}, "text": {"text", "style"}, "button": {"label", "style", "enabled"},
    "input": {"label", "value", "placeholder", "enabled", "readonly", "copy", "size"},
    "textarea": {"label", "value", "placeholder", "rows", "monospace", "enabled"},
    "checklist": {"label", "items"}, "select": {"label", "options", "value"}, "status": {"text", "level"},
    "outputs": {"tabs"}, "divider": set(), "column": set(), "row": set(),
}
_NEEDS_ID = {"button", "input", "textarea", "checklist", "select", "status", "outputs"}


def _str(v, limit: int) -> str:
    s = "" if v is None else str(v)
    return s.replace("\x00", "")[:limit]


def clean_props(kind: str, props: dict) -> dict:
    out = {}
    for k, v in props.items():
        if k not in _PROPS.get(kind, set()):
            continue
        if k in ("text", "label", "placeholder", "value"):
            out[k] = _str(v, MAX_TEXT if kind in ("text", "textarea") else 2000)
        elif k == "style":
            out[k] = v if v in ("primary", "danger", "ghost", "muted", "mono", "subtle", "warning") else None
        elif k == "level":
            out[k] = v if v in LEVELS else "info"
        elif k == "size":
            out[k] = v if v == "short" else None      # "short": a field for a few characters, like a port
        elif k in ("enabled", "monospace", "readonly", "copy"):
            out[k] = bool(v)
        elif k == "rows":
            out[k] = max(1, min(30, int(v))) if isinstance(v, (int, float)) else 4
        elif k == "options":
            if not isinstance(v, list):
                raise ValidationError("select options must be a list.")
            out[k] = [_str(o, 200) for o in v[:200]]
        elif k == "items":
            if not isinstance(v, list):
                raise ValidationError("checklist items must be a list.")
            items = []
            for it in v[:500]:
                if not isinstance(it, dict):
                    raise ValidationError("checklist items must be objects.")
                items.append({"value": _str(it.get("value"), 200), "label": _str(it.get("label"), 300),
                              "checked": bool(it.get("checked")), "detail": _str(it.get("detail"), 300)})
            out[k] = items
        elif k == "tabs":
            if not isinstance(v, list):
                raise ValidationError("output tabs must be a list.")
            tabs = []
            for t in v[:100]:
                if not isinstance(t, dict):
                    raise ValidationError("output tabs must be objects.")
                tabs.append({"id": _str(t.get("id"), 64), "title": _str(t.get("title"), 120),
                             "text": _str(t.get("text"), MAX_TEXT),
                             "status": t.get("status") if t.get("status") in TAB_STATUS else ""})
            out[k] = tabs
    return out


def validate_spec(spec, _depth: int = 0, _count: list | None = None) -> dict:
    """Validated, cleaned copy of a panel spec."""
    count = _count if _count is not None else [0]
    if not isinstance(spec, dict):
        raise ValidationError("UI elements must be objects.")
    kind = spec.get("type")
    if kind not in TYPES:
        raise ValidationError(f"Unknown UI element type '{kind}'.")
    count[0] += 1
    if count[0] > MAX_NODES:
        raise ValidationError("The panel has too many elements.")
    if _depth > MAX_DEPTH:
        raise ValidationError("The panel is nested too deeply.")
    node: dict = {"type": kind}
    eid = spec.get("id")
    if eid is not None:
        if not isinstance(eid, str) or not _ID.match(eid):
            raise ValidationError(f"Invalid element id '{eid}'.")
        node["id"] = eid
    elif kind in _NEEDS_ID:
        raise ValidationError(f"'{kind}' elements need an id.")
    node.update({k: v for k, v in clean_props(kind, spec).items() if v is not None})
    if kind in CONTAINERS:
        children = spec.get("children") or []
        if not isinstance(children, list):
            raise ValidationError("'children' must be a list.")
        node["children"] = [validate_spec(c, _depth + 1, count) for c in children]
    return node


def collect_ids(spec: dict) -> set[str]:
    ids = {spec["id"]} if "id" in spec else set()
    for c in spec.get("children", []):
        ids |= collect_ids(c)
    return ids
