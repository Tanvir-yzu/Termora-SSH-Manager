"""The share web server on its own (no Termora needed)."""
from __future__ import annotations

import pytest
from conftest import Stream, request

import live_share_server as ls


class Terminal:
    def __init__(self):
        self.written: list[str] = []
        self.seq = 0
        self.changes = 0
        self.requests: list[str] = []

    def snapshot(self) -> dict:
        return {"snapshot": "\x1b[0m$ ", "seq": self.seq, "cols": 90, "rows": 25}


@pytest.fixture
def term():
    return Terminal()


@pytest.fixture
def share(term):
    s = ls.LiveShare(term.snapshot, term.written.append, lambda: setattr(term, "changes", term.changes + 1),
                     on_request=lambda vs: term.requests.extend(v.name for v in vs), title="SSH: web1")
    s.start("127.0.0.1", 0)
    yield s
    s.stop()


def join(share, name="Rahim"):
    status, _h, body = request(share.url + "join", "POST", {"name": name})
    assert status == 200
    import json
    return json.loads(body)


def test_nothing_is_reachable_without_the_token(share):
    base = share.url.split("/s/")[0]
    assert request(base + "/")[0] == 404
    assert request(base + "/s/wrongtoken/")[0] == 404
    assert request(base + "/s/" + share.token[:-1] + "x/")[0] == 404
    assert request(base + "/s/" + share.token + "/join", "POST", {"name": "x"})[0] == 200
    assert request(base + "/s/wrong/join", "POST", {"name": "x"})[0] == 404


def test_viewer_page_is_served_with_strict_headers(share):
    status, headers, body = request(share.url)
    assert status == 200 and b"Termora Live Share" in body
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["Referrer-Policy"] == "no-referrer" and headers["Cache-Control"] == "no-store"
    assert request(share.url + "xterm.js")[0] == 200
    assert request(share.url + "../plugin.py")[0] == 404
    assert request(share.url + "live_share_server.py")[0] == 404
    status, headers, _ = request(share.url[:-1])                      # no trailing slash: redirect
    assert status == 302 and headers["Location"].endswith("/")


def test_waiting_viewer_sees_nothing_until_let_in(share, term):
    v = join(share)
    assert v["state"] == "waiting" and term.requests == ["Rahim"]
    s = Stream(share.url, v["id"], v["key"])
    s.wait_for(lambda m: m["type"] == "status" and m["state"] == "waiting")
    share.push_output("secret output", {"seq": 1, "cols": 90, "rows": 25})
    assert request(share.url + "input", "POST", {"id": v["id"], "key": v["key"], "data": "ls\r"})[0] == 403
    assert share.admit(v["id"])
    s.wait_for(lambda m: m["type"] == "status" and m["state"] == "watching" and m["title"] == "SSH: web1")
    snap = s.wait_for(lambda m: m["type"] == "snapshot")
    assert snap["data"] == "\x1b[0m$ " and (snap["cols"], snap["rows"]) == (90, 25)
    term.seq = 1
    share.push_output("hello\r\n", {"seq": 2, "cols": 100, "rows": 30})
    out = s.wait_for(lambda m: m["type"] == "output")
    assert out["data"] == "hello\r\n" and out["cols"] == 100
    assert all("secret output" not in str(m) for m in s.messages)
    s.close()


def test_typing_only_after_the_host_allows_it(share, term):
    v = join(share)
    share.admit(v["id"])
    body = {"id": v["id"], "key": v["key"], "data": "whoami\r"}
    assert request(share.url + "input", "POST", body)[0] == 403
    assert share.set_typing(v["id"], True)
    assert request(share.url + "input", "POST", body)[0] == 204
    assert term.written == ["whoami\r"]
    other = join(share, "Karim")                                   # another viewer cannot use Rahim's id
    assert request(share.url + "input", "POST", {"id": v["id"], "key": other["key"], "data": "x"})[0] == 403
    share.stop_all_typing()
    assert request(share.url + "input", "POST", body)[0] == 403
    assert term.written == ["whoami\r"]


def test_remove_and_stop_end_the_stream_and_kill_the_link(share):
    v = join(share)
    share.admit(v["id"])
    s = Stream(share.url, v["id"], v["key"])
    s.wait_for(lambda m: m["type"] == "snapshot")
    share.remove(v["id"])
    s.wait_for(lambda m: m["type"] == "ended" and "removed" in m["reason"])
    assert s.closed.wait(3)
    assert request(share.url + "join", "POST", {"name": "again"})[0] == 200    # link still works while sharing
    w = join(share, "Late")
    s2 = Stream(share.url, w["id"], w["key"])
    s2.wait_for(lambda m: m["type"] == "status")
    url = share.url
    share.stop()
    s2.wait_for(lambda m: m["type"] == "ended")
    assert share.token == "" and share.list() == []
    with pytest.raises(OSError):
        request(url)


def test_viewer_limit_and_name_cleaning(share, monkeypatch):
    monkeypatch.setattr(ls, "JOINS_PER_MINUTE", 100)
    for i in range(ls.MAX_VIEWERS):
        share.admit(join(share, f"<b>{i}</b>")["id"])
    assert request(share.url + "join", "POST", {"name": "one too many"})[0] == 429
    assert all("<" not in v.name for v in share.list())
    assert ls.clean_name("\x1b[31mx" + "y" * 50) == "31mx" + "y" * 28


def test_auto_admit_and_output_already_in_the_snapshot_is_skipped(term):
    share = ls.LiveShare(term.snapshot, term.written.append, lambda: None, auto_admit=True)
    share.start("127.0.0.1", 0)
    try:
        term.seq = 5
        v = join(share)
        assert v["state"] == "watching"
        s = Stream(share.url, v["id"], v["key"])
        s.wait_for(lambda m: m["type"] == "snapshot" and m["seq"] == 5)
        share.push_output("old", {"seq": 5})            # covered by the snapshot
        share.push_output("new", {"seq": 6})
        s.wait_for(lambda m: m["type"] == "output")
        assert [m["data"] for m in s.messages if m["type"] == "output"] == ["new"]
        s.close()
    finally:
        share.stop()


def test_slow_viewer_gets_a_fresh_screen_instead_of_unbounded_memory(share, monkeypatch):
    monkeypatch.setattr(ls, "MAX_QUEUE", 5)
    v = join(share)
    share.admit(v["id"])
    viewer = share.viewers[v["id"]]
    for i in range(20):
        share.push_output(f"line {i}\r\n", {"seq": i + 1})
    assert viewer.queue.qsize() <= 7
    s = Stream(share.url, v["id"], v["key"])
    s.wait_for(lambda m: m["type"] == "snapshot")
    s.close()


def test_bad_requests_are_refused(share):
    assert request(share.url + "join", "POST")[0] == 400
    v = join(share)
    share.admit(v["id"])
    share.set_typing(v["id"], True)
    big = {"id": v["id"], "key": v["key"], "data": "x" * (ls.MAX_INPUT + 1)}
    assert request(share.url + "input", "POST", big)[0] == 403
    assert request(share.url + "events")[0] == 403
    assert request(share.url + "events?id=" + v["id"] + "&key=nope")[0] == 403


def test_lan_addresses_are_private_ipv4():
    import ipaddress
    for ip in ls.lan_addresses():
        addr = ipaddress.ip_address(ip)
        assert addr.version == 4 and addr.is_private and not addr.is_loopback


def _idle_connections_are_capped(server_cls, start, port_of, stop):
    """L3: with every slot taken by idle sockets, the next connection is closed at once."""
    import socket
    import time
    old = server_cls.max_connections
    server_cls.max_connections = 2
    try:
        srv = start()
        try:
            idle = [socket.create_connection(("127.0.0.1", port_of(srv)), timeout=5) for _ in range(2)]
            time.sleep(0.3)                                    # let the server accept both
            extra = socket.create_connection(("127.0.0.1", port_of(srv)), timeout=5)
            extra.settimeout(5)
            assert extra.recv(1) == b"", "the extra connection was closed by the server"
            extra.close()
            for s in idle:
                s.close()
            time.sleep(0.3)                                    # slots come back when requests end
            ok = socket.create_connection(("127.0.0.1", port_of(srv)), timeout=5)
            ok.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            ok.settimeout(5)
            assert ok.recv(12).startswith(b"HTTP/1."), "a free slot serves requests again"
            ok.close()
        finally:
            stop(srv)
    finally:
        server_cls.max_connections = old


def test_handler_timeout_is_longer_than_the_keepalive():
    """L3: a silent client is dropped after 30 s, but the event stream (keep-alive every 15 s) survives."""
    assert ls._Handler.timeout == ls.SOCKET_TIMEOUT == 30
    assert ls.KEEPALIVE_SECONDS < ls.SOCKET_TIMEOUT


def test_live_share_caps_concurrent_connections(term):
    def start():
        s = ls.LiveShare(term.snapshot, term.written.append, lambda: None, title="t")
        s.start("127.0.0.1", 0)
        return s
    _idle_connections_are_capped(ls._Server, start, lambda s: int(s.url.split(":")[2].split("/")[0]),
                                 lambda s: s.stop())



# ----------------------------------------------------------------------------------------- L4: waiting room
def test_waiting_room_is_capped(share):
    for i in range(ls.MAX_WAITING):
        join(share, f"w{i}")
    assert ls.MAX_WAITING == 3
    assert request(share.url + "join", "POST", {"name": "fourth"})[0] == 429
    share.admit(share.list()[0].id)                    # a place frees up once the host lets someone in
    join(share, "now ok")


def test_joins_are_rate_limited_per_ip(share):
    for i in range(ls.JOINS_PER_MINUTE):
        v = join(share, f"j{i}")
        share.remove(v["id"])                           # keep the waiting room empty
    assert ls.JOINS_PER_MINUTE == 5
    assert request(share.url + "join", "POST", {"name": "sixth"})[0] == 429
    assert share.join("other", "192.168.0.9") is not None, "another IP has its own budget"


def test_internet_visitors_share_one_join_budget(share):
    for i in range(ls.JOINS_PER_MINUTE):
        v = share.join(f"i{i}", f"203.0.113.{i}", public=True)    # reported IPs differ (headers)
        assert v is not None
        share.remove(v.id)
    assert share.join("spoofed", "198.51.100.1", public=True) is None


def test_waiting_people_without_a_stream_are_dropped_after_a_minute(share):
    v = join(share)
    viewer = share.viewers[v["id"]]
    assert share.sweep_waiting(now=viewer.joined + ls.WAITING_TIMEOUT - 1) == 0
    assert share.sweep_waiting(now=viewer.joined + ls.WAITING_TIMEOUT + 1) == 1
    assert v["id"] not in share.viewers
    w = join(share, "connected")
    s = Stream(share.url, w["id"], w["key"])
    s.wait_for(lambda m: m["type"] == "status")
    assert share.sweep_waiting(now=share.viewers[w["id"]].joined + 3600) == 0, "an open stream keeps the place"
    s.close()


def test_several_quick_joins_give_one_combined_notification(term, monkeypatch):
    import time
    monkeypatch.setattr(ls, "REQUEST_BATCH_SECONDS", 0.5)
    calls = []
    share = ls.LiveShare(term.snapshot, term.written.append, lambda: None,
                         on_request=lambda vs: calls.append([v.name for v in vs]))
    share.start("127.0.0.1", 0)
    try:
        share.join("A", "10.0.0.1")
        share.join("B", "10.0.0.2")
        share.join("C", "10.0.0.3")
        assert calls == [["A"]], "the first one is announced at once"
        deadline = time.time() + 5
        while len(calls) < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert calls == [["A"], ["B", "C"]]
    finally:
        share.stop()



# ----------------------------------------------------------------------------------------- L5: names and origin
def test_clean_name_removes_disguising_characters():
    assert ls.clean_name("Rahim\u202e moc.evil") == "Rahim moc.evil"          # bidi override (Cf)
    assert ls.clean_name("a\u200bb\u200dc\ufeffd") == "abcd"               # zero-width (Cf)
    assert ls.clean_name("x\u2028y\u2029z\x85w") == "xyzw"                  # Zl, Zp, C1 control
    assert ls.clean_name("Bob (LAN, 192.168.0.2) [host]") == "Bob LAN, 192.168.0.2 host"
    assert ls.clean_name("\u202e\u200b") == "Guest"
    assert ls.clean_name("Café 日本") == "Café 日本"


def test_origin_is_shown_first(share):
    lan = share.join("Rahim", "192.168.0.5")
    web = share.join("INTERNET-looking LAN", "203.0.113.4", public=True)
    assert lan.label == "LAN · Rahim"
    assert web.label == "INTERNET · INTERNET-looking LAN"
