"""Share over the internet: the plugin's panel flow with a fake tunnel (tests/fake_termora.py), and the
listener the tunnel forwards to, reached over real HTTP the way ngrok / cloudflared would reach it."""
from __future__ import annotations

import json
import threading

import pytest
from conftest import Stream, request, wait_until
from fake_termora import ALL, load

TUNNEL_URL = "https://demo-1234.trycloudflare.com"


@pytest.fixture
def env():
    ctx, plugin = load()
    yield ctx, plugin, ctx.panel("main")
    ctx.shutdown()


def start_share(panel, port, **values):
    values.setdefault("address", "127.0.0.1 (this computer only)")
    panel.click("start", port=str(port), **values)


def go_public(ctx, plugin, panel, **values):
    panel.click("internet", **values)
    wait_until(lambda: ctx.tunnel.calls and ctx.tunnel.active)
    port = ctx.tunnel.calls[-1][0]
    ctx.tunnel.emit("running", TUNNEL_URL)
    wait_until(lambda: panel.get("public_link")["value"])
    return port


def local_url(plugin, port):
    """What the tunnel agent asks for: the public listener on 127.0.0.1 with the same /s/<token>/ path."""
    return f"http://127.0.0.1:{port}/s/{plugin.share.token}/"


def test_off_by_default_and_needs_a_running_share(env):
    ctx, plugin, panel = env
    assert panel.get("provider")["options"] == ["Cloudflare quick tunnel"]
    assert panel.get("duration")["value"] == "Stop after 1 hour"
    assert panel.get("internet")["enabled"] is False and panel.get("internet_stop")["enabled"] is False
    assert panel.get("public_link")["value"] == ""
    start_share(panel, 18801)
    assert panel.get("internet")["enabled"] is True              # offered, never started by itself
    assert not ctx.tunnel.calls and plugin.share.public_server is None


def test_internet_viewer_waits_even_with_auto_admit_and_the_host_sees_where_from(env):
    ctx, plugin, panel = env
    start_share(panel, 18802, admission="Let people with the link watch at once")
    port = go_public(ctx, plugin, panel, duration="Stop after 30 minutes")
    tport, provider, minutes, reason = ctx.tunnel.calls[0]
    assert (provider, minutes) == ("cloudflared", 30) and "SSH: web1" in reason
    assert tport != 18802                                         # its own loopback listener, not the LAN one
    assert panel.get("public_link")["value"] == f"{TUNNEL_URL}/s/{plugin.share.token}/"
    assert panel.get("internet_state")["level"] == "warning" and panel.get("internet_stop")["enabled"]
    # a friend on the internet; the tunnel forwards from 127.0.0.1 with their address in X-Forwarded-For
    url = local_url(plugin, port)
    assert request(url[:-1])[0] == 302                            # /s/<token> -> /s/<token>/ (same host)
    assert request(url)[0] == 200 and request(url + "viewer.js")[0] == 200
    assert request(f"http://127.0.0.1:{port}/s/wrong-token/")[0] == 404
    status, _h, body = request(url + "join", "POST", {"name": "Karim"}, headers={"X-Forwarded-For": "203.0.113.9, 10.0.0.1"})
    v = json.loads(body)
    assert status == 200 and v["state"] == "waiting"              # never auto-admitted from the internet
    item = panel.get("viewers")["items"][0]
    # L5: the origin comes first; the reported address is in the detail line
    assert item["label"] == "INTERNET · Karim" and "203.0.113.9" in item["detail"]
    assert "INTERNET" in ctx.notifications[-1][1]
    s = Stream(url, v["id"], v["key"])
    assert s.response.getheader("Cache-Control") == "no-store, no-transform"
    assert s.response.getheader("X-Accel-Buffering") == "no"
    s.wait_for(lambda m: m["type"] == "status" and m["state"] == "waiting")
    panel.click("admit", viewers=[v["id"]])
    s.wait_for(lambda m: m["type"] == "snapshot")
    body = {"id": v["id"], "key": v["key"], "data": "id\r"}
    assert request(url + "input", "POST", body)[0] == 403         # watch-only until the host allows typing
    # a LAN viewer at the same time is still auto-admitted
    _s, _h, lan = request(panel.get("link")["value"] + "join", "POST", {"name": "Rahim"})
    assert json.loads(lan)["state"] == "watching"
    # stopping internet sharing removes the internet viewer only, and closes its listener
    panel.click("internet_stop")
    s.wait_for(lambda m: m["type"] == "ended" and "internet" in m["reason"])
    assert ctx.tunnel.stops == 1 and not ctx.tunnel.active
    assert [i["label"] for i in panel.get("viewers")["items"]] == ["LAN · Rahim"]          # L5: origin first
    assert panel.get("public_link")["value"] == "" and panel.get("internet")["enabled"]
    with pytest.raises(OSError):
        request(url)


def test_user_says_no_in_termora(env):
    ctx, plugin, panel = env
    ctx.tunnel.approve = False
    start_share(panel, 18803)
    panel.click("internet")
    wait_until(lambda: panel.get("internet_state")["text"] == "Internet sharing was not turned on.")
    assert plugin.share.public_server is None and plugin.internet_share is None
    assert panel.get("internet")["enabled"] and panel.get("public_link")["value"] == ""


def test_time_limit_or_failure_turns_it_off(env):
    ctx, plugin, panel = env
    start_share(panel, 18804)
    port = go_public(ctx, plugin, panel)
    ctx.tunnel.emit("stopped", "", "Internet sharing stopped after the 1 hour time limit.")
    wait_until(lambda: plugin.share.public_server is None)
    assert "time limit" in panel.get("internet_state")["text"] and panel.get("public_link")["value"] == ""
    with pytest.raises(OSError):
        request(local_url(plugin, port))
    go_public(ctx, plugin, panel)                                  # it can be turned on again for this share
    ctx.tunnel.emit("failed", "", "ngrok needs your free account token.")
    wait_until(lambda: panel.get("internet_state")["level"] == "error")
    assert "authtoken" in panel.get("internet_state")["text"] or "token" in panel.get("internet_state")["text"]
    assert plugin.share.public_server is None


def test_stopping_the_share_or_the_plugin_stops_the_tunnel(env):
    ctx, plugin, panel = env
    start_share(panel, 18805)
    go_public(ctx, plugin, panel)
    panel.click("stop")
    assert ctx.tunnel.stops == 1 and not ctx.tunnel.active and panel.get("internet")["enabled"] is False
    start_share(panel, 18806)
    go_public(ctx, plugin, panel)
    ctx.shutdown()
    assert ctx.tunnel.stops == 2 and not ctx.tunnel.active


def test_share_stopped_while_termora_was_asking(env):
    ctx, plugin, panel = env
    ctx.tunnel.gate = threading.Event()
    start_share(panel, 18807)
    panel.click("internet")
    wait_until(lambda: ctx.tunnel.calls)
    panel.click("stop")                                            # the host stops before answering
    ctx.tunnel.gate.set()                                          # ...then says yes in Termora
    wait_until(lambda: ctx.tunnel.stops >= 2)                      # the late tunnel is stopped at once
    assert not ctx.tunnel.active


def test_without_a_tunnel_program_or_permission_the_panel_explains(env):
    ctx, plugin, panel = env
    ctx.tunnel.available = []
    panel.click("refresh")
    assert "cloudflared" in panel.get("internet_state")["text"]
    start_share(panel, 18808)
    assert panel.get("internet")["enabled"] is False
    ctx2, _p = load(granted=ALL - {"open_public_tunnel"})
    assert "open_public_tunnel" in ctx2.panel("main").get("internet_state")["text"]
    ctx2.shutdown()


def test_old_termora_without_internet_sharing_still_works(env, monkeypatch):
    import fake_termora
    monkeypatch.delattr(fake_termora.Context, "tunnel", raising=False)
    orig = fake_termora.Context.__init__

    def no_tunnel(self, granted):
        orig(self, granted)
        del self.tunnel
    monkeypatch.setattr(fake_termora.Context, "__init__", no_tunnel)
    ctx, plugin = load()
    panel = ctx.panel("main")
    assert "newer Termora" in panel.get("internet_state")["text"]
    start_share(panel, 18809)
    assert plugin.share.running and panel.get("internet")["enabled"] is False
    ctx.shutdown()



def test_typing_for_an_internet_viewer_always_asks_termora_again(env):
    """Info item: approval given for a LAN viewer does not silently extend to someone from the internet."""
    ctx, plugin, panel = env
    start_share(panel, 18809, admission="Let people with the link watch at once")
    lan = plugin.share.join("Rahim", "192.168.0.5")
    panel.click("allow_typing", viewers=[lan.id])
    wait_until(lambda: plugin.share.anyone_typing())
    assert len(ctx.terminals.approvals) == 1
    web = plugin.share.join("Karim", "203.0.113.9", public=True)
    plugin.share.admit(web.id)
    ctx.terminals.approve = False
    panel.click("allow_typing", viewers=[web.id])
    wait_until(lambda: panel.get("state")["text"].startswith("Typing was not allowed"))
    assert len(ctx.terminals.approvals) == 2 and "INTERNET · Karim" in ctx.terminals.approvals[1][1]
    assert not plugin.share.anyone_typing(), "after a refusal nobody keeps typing"
    ctx.terminals.approve = True
    panel.click("allow_typing", viewers=[web.id])
    wait_until(lambda: plugin.share.viewers[web.id].typing)
    assert len(ctx.terminals.approvals) == 3
