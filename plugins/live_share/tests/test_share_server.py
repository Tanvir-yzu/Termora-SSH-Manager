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
                     on_request=lambda v: term.requests.append(v.name), title="SSH: web1")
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


def test_viewer_limit_and_name_cleaning(share):
    for i in range(ls.MAX_VIEWERS):
        join(share, f"<b>{i}</b>")
    assert request(share.url + "join", "POST", {"name": "one too many"})[0] == 429
    assert all("<" not in v.name for v in share.list())
    assert ls.clean_name("\x1b[31mx" + "y" * 50) == "[31mx" + "y" * 27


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
