"""Isolated runtime + JSON-RPC: real plugin processes, authentication, timeouts, termination, crashes."""
from __future__ import annotations

import socket
import threading
import time

import pytest

from app.plugins import rpc
from tests.plugins.conftest import make_plugin


# ------------------------------------------------------------------------------ JSON-RPC transport
def test_rpc_request_reply_error_timeout_notification():
    a, b = socket.socketpair()
    got = []

    def on_request(method, params, reply):
        if method == "add":
            reply(result=params["x"] + params["y"])
        elif method == "slow":
            threading.Timer(0.5, lambda: reply(result="late")).start()
        else:
            raise rpc.RpcError(rpc.METHOD_NOT_FOUND, "nope")

    server = rpc.Peer(a, on_request, lambda m, p: got.append((m, p)), name="srv")
    client = rpc.Peer(b, lambda *a: None, lambda m, p: None, name="cli")
    server.start()
    client.start()
    assert client.request("add", {"x": 2, "y": 3}) == 5
    with pytest.raises(rpc.RpcError) as e:
        client.request("missing")
    assert e.value.code == rpc.METHOD_NOT_FOUND
    with pytest.raises(rpc.RpcError) as e:
        client.request("slow", timeout=0.1)
    assert e.value.code == rpc.TIMEOUT
    client.notify("hello", {"a": 1})
    deadline = time.time() + 2
    while not got and time.time() < deadline:
        time.sleep(0.01)
    assert got == [("hello", {"a": 1})]
    client.close()
    with pytest.raises(rpc.RpcError) as e:
        client.request("add", {"x": 1, "y": 1})
    assert e.value.code == rpc.UNAVAILABLE


def test_oversized_and_garbage_frames_close_the_connection():
    a, b = socket.socketpair()
    closed = threading.Event()
    peer = rpc.Peer(a, lambda *x: None, lambda *x: None, lambda r: closed.set())
    peer.start()
    b.sendall((rpc.MAX_FRAME + 1).to_bytes(4, "big"))
    assert closed.wait(2) and peer.closed


def test_accept_rejects_wrong_token_then_accepts_right_one(qtbot, tmp_path):
    from app.plugins.runtime import PluginRuntime
    rt = PluginRuntime("com.test.auth", tmp_path, "plugin.py", tmp_path, None, None, lambda *a: None)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(2)
    port = listener.getsockname()[1]
    results = {}

    def client(token, key):
        s = socket.create_connection(("127.0.0.1", port))
        rpc.send_frame(s, {"jsonrpc": "2.0", "id": 0, "method": "auth",
                           "params": {"token": token, "plugin": "com.test.auth"}})
        try:
            results[key] = rpc.recv_frame(s).get("result")
        except (rpc.ConnectionClosed, OSError):
            results[key] = "rejected"
        s.close()

    bad = threading.Thread(target=client, args=("0" * 64, "bad"))
    bad.start()
    bad.join(5)
    good = threading.Thread(target=client, args=("a" * 64, "good"))
    good.start()
    sock = rt._accept(listener, "a" * 64)
    good.join(5)
    sock.close()
    listener.close()
    assert results == {"bad": "rejected", "good": "ok"}


# ------------------------------------------------------------------------------ real plugin processes
def _install(manager, tmp_path, code, **kw):
    folder = make_plugin(tmp_path / "src" / kw.get("plugin_id", "com.test.sample"), code=code, **kw)
    return manager.install_bundled(folder)


def test_plugin_process_starts_authenticates_and_stops(qtbot, manager, tmp_path):
    p = _install(manager, tmp_path, "def activate(ctx):\n    ctx.log.info('activated in ' + ctx.plugin_id)\n")
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "running", timeout=30000)
    rt = manager.runtimes.get(p.id)
    assert rt.process.restricted                             # Job Object (Windows) / rlimits (Linux)
    assert manager.ping(p.id)
    qtbot.waitUntil(lambda: any("activated in com.test.sample" in e["message"] for e in manager.logger.entries(p.id)),
                    timeout=10000)
    pid_proc = rt.process
    manager.set_enabled(p.id, False)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "stopped", timeout=15000)
    assert not pid_proc.running()


def test_secrets_are_not_in_the_plugin_environment(qtbot, manager, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("SSH_ASKPASS", "x")
    code = """
import os
def activate(ctx):
    ctx.log.info("ENV:" + ",".join(sorted(k for k in os.environ if "KEY" in k or "ASKPASS" in k or "TOKEN" in k)))
"""
    p = _install(manager, tmp_path, code)
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: any(e["message"].startswith("ENV:") for e in manager.logger.entries(p.id)), timeout=30000)
    line = next(e["message"] for e in manager.logger.entries(p.id) if e["message"].startswith("ENV:"))
    assert line == "ENV:", line                              # no API keys, no askpass, launch token removed


def test_unresponsive_plugin_is_killed_on_stop(qtbot, manager, tmp_path):
    code = """
import time
def activate(ctx):
    @ctx.on_shutdown
    def hang():
        time.sleep(60)
"""
    p = _install(manager, tmp_path, code)
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "running", timeout=30000)
    proc = manager.runtimes.get(p.id).process
    t0 = time.monotonic()
    manager.stop_sync(p.id)
    assert time.monotonic() - t0 < 10 and not proc.running()


def test_crash_is_detected_and_restarted_then_marked_failed(qtbot, manager, tmp_path, monkeypatch):
    import app.plugins.runtime as runtime_mod
    monkeypatch.setattr(runtime_mod, "RESTART_DELAYS", (0.2, 0.2, 0.2))
    code = """
import os, threading
def activate(ctx):
    threading.Timer(0.5, lambda: os._exit(7)).start()
"""
    p = _install(manager, tmp_path, code)
    states = []
    manager.state_changed.connect(lambda pid, st, msg: states.append(st))
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "failed", timeout=60000)
    assert states.count("crashed") == 3 and states.count("running") >= 3
    assert "crashed repeatedly" in manager.state(p.id)[1]
    assert "exited unexpectedly (code 7)" in manager.registry.get(p.id).last_error


def test_plugin_with_import_error_fails_cleanly(qtbot, manager, tmp_path):
    p = _install(manager, tmp_path, "import does_not_exist\ndef activate(ctx):\n    pass\n")
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "failed", timeout=30000)
    assert "ModuleNotFoundError" in manager.state(p.id)[1] or "does_not_exist" in manager.state(p.id)[1]
    assert not manager.runtimes.get(p.id).process.running()


def test_blocked_imports_and_network_guard(qtbot, manager, tmp_path):
    code = """
import socket
def activate(ctx):
    out = []
    for mod in ("keyring", "app.security.credentials", "app.core.context"):
        try:
            __import__(mod)
            out.append(mod + "=imported")
        except ImportError:
            out.append(mod + "=blocked")
    try:
        socket.create_connection(("192.0.2.1", 80), timeout=1)
        out.append("net=open")
    except PermissionError:
        out.append("net=blocked")
    except OSError:
        out.append("net=oserror")
    ctx.log.info("RESULT " + " ".join(out))
"""
    p = _install(manager, tmp_path, code)
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: any(e["message"].startswith("RESULT") for e in manager.logger.entries(p.id)),
                    timeout=30000)
    line = next(e["message"] for e in manager.logger.entries(p.id) if e["message"].startswith("RESULT"))
    assert line == ("RESULT keyring=blocked app.security.credentials=blocked app.core.context=blocked "
                    "net=blocked"), line
