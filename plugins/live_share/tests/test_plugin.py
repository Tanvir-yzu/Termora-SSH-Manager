"""The plugin's panel and flow, with a fake Termora (tests/fake_termora.py) and real HTTP viewers."""
from __future__ import annotations

import json

import pytest
from conftest import Stream, request, wait_until
from fake_termora import ALL, load


@pytest.fixture
def env():
    ctx, plugin = load()
    yield ctx, plugin, ctx.panel("main")
    ctx.shutdown()


def start(panel, **values):
    values.setdefault("address", "127.0.0.1 (this computer only)")
    values.setdefault("port", "18799")
    panel.click("start", **values)


def join(panel, name="Rahim"):
    url = panel.get("link")["value"]
    status, _h, body = request(url + "join", "POST", {"name": name})
    assert status == 200
    return url, json.loads(body)


def test_panel_lists_terminals_and_starts_on_the_lan_address_by_default(env):
    ctx, plugin, panel = env
    assert panel.get("terminal")["options"] == ["SSH: web1  [t1]"]
    address = panel.get("address")
    assert address["value"] == address["options"][0]
    assert not address["value"].startswith("0.0.0.0")           # all networks is never the default
    assert address["options"][-1].startswith("0.0.0.0")
    assert panel.get("admission")["value"].startswith("Ask me")  # people wait for the host by default
    assert panel.get("stop")["enabled"] is False


def test_port_must_be_valid(env):
    ctx, plugin, panel = env
    panel.click("start", port="80")
    assert panel.get("state")["level"] == "error" and plugin.share is None
    panel.click("start", port="abc")
    assert plugin.share is None


def test_full_flow_watch_let_in_type_and_stop(env):
    ctx, plugin, panel = env
    start(panel, port="18790")
    assert plugin.share is not None and plugin.share.running
    assert panel.get("stop")["enabled"] and not panel.get("start")["enabled"]
    url, v = join(panel)
    assert v["state"] == "waiting"
    assert ctx.notifications and "Rahim" in ctx.notifications[0][1]
    items = panel.get("viewers")["items"]
    # L5: origin first, the address moved to the detail line
    assert items[0]["label"] == "LAN · Rahim" and "asking" in items[0]["detail"] and "127.0.0.1" in items[0]["detail"]
    assert panel.get("admit")["enabled"]
    s = Stream(url, v["id"], v["key"])
    s.wait_for(lambda m: m["type"] == "status" and m["state"] == "waiting")
    ctx.terminals.emit("t1", "not for waiting viewers")
    panel.click("admit", viewers=[v["id"]])
    s.wait_for(lambda m: m["type"] == "snapshot" and "user@web1" in m["data"])
    ctx.terminals.emit("t1", "ls\r\n")
    s.wait_for(lambda m: m["type"] == "output" and m["data"] == "ls\r\n")
    assert all("not for waiting" not in str(m) for m in s.messages)
    # typing: refused until the host allows it and Termora approves
    body = {"id": v["id"], "key": v["key"], "data": "uptime\r"}
    assert request(url + "input", "POST", body)[0] == 403
    panel.click("allow_typing", viewers=[v["id"]])
    wait_until(lambda: plugin.share.anyone_typing())
    assert ctx.terminals.approvals[0][0] == "t1" and "Rahim" in ctx.terminals.approvals[0][1]
    s.wait_for(lambda m: m["type"] == "status" and m["typing"] is True)
    assert request(url + "input", "POST", body)[0] == 204
    assert ctx.terminals.written == ["uptime\r"]
    assert "can type" in panel.get("viewers")["items"][0]["detail"]
    # take it back: Termora's grant is given back too
    panel.click("watch_only", viewers=[v["id"]])
    assert request(url + "input", "POST", body)[0] == 403
    assert ctx.terminals.revoked == ["t1"]
    panel.click("stop")
    s.wait_for(lambda m: m["type"] == "ended")
    assert plugin.share is None and panel.get("link")["value"] == ""
    assert "t1" not in ctx.terminals.handlers                    # stopped watching the terminal
    with pytest.raises(OSError):
        request(url)


def test_denied_typing_keeps_everyone_watch_only(env):
    ctx, plugin, panel = env
    ctx.terminals.approve = False
    start(panel, port="18791", admission="Let people with the link watch at once")
    url, v = join(panel)
    assert v["state"] == "watching"
    panel.click("allow_typing", viewers=[v["id"]])
    wait_until(lambda: panel.get("state")["text"].startswith("Typing was not allowed"))
    assert not plugin.share.anyone_typing()
    assert request(url + "input", "POST", {"id": v["id"], "key": v["key"], "data": "x"})[0] == 403


def test_closing_the_terminal_or_the_plugin_ends_the_share(env):
    ctx, plugin, panel = env
    start(panel, port="18792", admission="Let people with the link watch at once")
    url, v = join(panel)
    s = Stream(url, v["id"], v["key"])
    s.wait_for(lambda m: m["type"] == "snapshot")
    ctx.terminals.close("t1")
    s.wait_for(lambda m: m["type"] == "ended" and "closed the terminal" in m["reason"])
    assert plugin.share is None and "closed" in panel.get("state")["text"]

    ctx.terminals.terms["t2"] = {"id": "t2", "title": "Local", "kind": "cmd", "server": None, "cols": 80,
                                 "rows": 24, "running": True, "watching": False}
    panel.click("refresh")
    start(panel, terminal="Local  [t2]", port="18793")
    url = panel.get("link")["value"]
    ctx.shutdown()                                             # plugin stops (panel gone, app closing)
    assert plugin.share is None
    with pytest.raises(OSError):
        request(url)


def test_remove_and_late_joiner_gets_the_current_screen(env):
    ctx, plugin, panel = env
    start(panel, port="18794", admission="Let people with the link watch at once")
    url, a = join(panel, "A")
    calls = ctx.terminals.watch_calls
    ctx.terminals.emit("t1", "before B\r\n")
    url, b = join(panel, "B")
    assert ctx.terminals.watch_calls == calls + 1               # B got a fresh snapshot
    sb = Stream(url, b["id"], b["key"])
    sb.wait_for(lambda m: m["type"] == "snapshot")
    panel.click("remove", viewers=[a["id"]])
    assert [i["label"].split(" · ")[1] for i in panel.get("viewers")["items"]] == ["B"]
    assert request(url + "input", "POST", {"id": a["id"], "key": a["key"], "data": "x"})[0] == 403


def test_without_terminal_permissions_the_panel_explains(monkeypatch):
    ctx, plugin = load(granted=ALL - {"read_terminal_screen"})
    panel = ctx.panel("main")
    assert panel.get("terminal")["options"] == ["(no open terminal)"]
    panel.click("refresh")
    assert "read_terminal_screen" in panel.get("state")["text"]
    ctx.shutdown()


def test_manifest_matches_what_the_plugin_uses():
    from conftest import PLUGIN_DIR
    m = json.loads((PLUGIN_DIR / "termora-plugin.json").read_text("utf-8"))
    assert set(m["permissions"]) == ALL
    assert m["contributes"]["sidebar_panels"][0]["id"] == "main"
