"""Permissions, Core API, hooks and declarative UI — real plugin processes, SSH execution stubbed."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from app.models.models import AuthMethod, Server
from tests.plugins.conftest import make_plugin


def start(qtbot, manager, tmp_path, code, permissions=(), grant=(), hooks=(), contributes=None,
          plugin_id="com.test.api"):
    folder = make_plugin(tmp_path / "src" / plugin_id, plugin_id=plugin_id, code=code,
                         permissions=list(permissions), hooks=list(hooks), contributes=contributes or {})
    p = manager.install_bundled(folder)
    if permissions:
        manager.set_permissions(p.id, {perm: perm in grant for perm in permissions})
    manager.set_enabled(p.id, True)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "running", timeout=30000)
    return p


def log_lines(manager, pid, prefix):
    return [e["message"] for e in reversed(manager.logger.entries(pid)) if e["message"].startswith(prefix)]


def wait_log(qtbot, manager, pid, prefix, n=1, timeout=20000):
    qtbot.waitUntil(lambda: len(log_lines(manager, pid, prefix)) >= n, timeout=timeout)
    return log_lines(manager, pid, prefix)


@pytest.fixture
def servers(ctx):
    a = ctx.servers.create(Server(name="web1", host="10.0.0.1", username="root", auth_method=AuthMethod.PASSWORD,
                                  private_key_path=r"C:\secret\id_ed25519", extra_options="ProxyJump=bastion"))
    b = ctx.servers.create(Server(name="db1", host="10.0.0.2", username="admin", auth_method=AuthMethod.AGENT))
    ctx.credentials.set_password(a.id, "hunter2-super-secret")
    return a, b


# ------------------------------------------------------------------------------ permission enforcement
def test_read_servers_is_denied_until_granted_and_never_leaks_secrets(qtbot, manager, tmp_path, servers):
    code = """
import json
import termora_plugin as tp
def activate(ctx):
    try:
        ctx.log.info("SERVERS " + json.dumps(ctx.servers.list()))
    except tp.PermissionDenied as e:
        ctx.log.info("DENIED " + str(e))
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["read_servers"], grant=[])
    assert wait_log(qtbot, manager, p.id, "DENIED")[0] == "DENIED The 'read_servers' permission was not granted."
    manager.set_permissions(p.id, {"read_servers": True})          # restarts the plugin with the new grant
    line = wait_log(qtbot, manager, p.id, "SERVERS")[0]
    assert "web1" in line and "db1" in line
    for secret in ("hunter2", "id_ed25519", "secret", "ProxyJump", "private_key"):
        assert secret not in line, secret
    import json
    first = json.loads(line[len("SERVERS "):])[0]
    assert set(first) == {"id", "name", "host", "port", "username", "group", "favorite", "description", "auth",
                          "last_connected"}


def test_permission_not_requested_cannot_be_granted(manager, tmp_path):
    from app.core.errors import ValidationError
    p = manager.install_bundled(make_plugin(tmp_path / "x", permissions=["show_notifications"]))
    with pytest.raises(ValidationError):
        manager.set_permissions(p.id, {"execute_command": True})
    assert manager.granted(p.id) == set()


def test_contributions_need_granted_permissions(qtbot, manager, tmp_path):
    contributes = {"commands": [{"id": "hello", "title": "Hello"}],
                   "menu_items": [{"id": "m1", "title": "Hello", "command": "hello"}],
                   "sidebar_panels": [{"id": "main", "title": "Panel", "icon": "grid"}]}
    code = """
import termora_plugin as tp
def activate(ctx):
    try:
        ctx.add_context_menu("c1", "Hi", "hello", "server")
        ctx.log.info("ADDED")
    except tp.PermissionDenied as e:
        ctx.log.info("NOADD " + str(e))
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["register_menu", "register_sidebar"], grant=[],
              contributes=contributes)
    assert manager.active_contributions("menu_items") == [] and manager.active_contributions("sidebar_panels") == []
    assert wait_log(qtbot, manager, p.id, "NOADD")
    manager.set_permissions(p.id, {"register_menu": True, "register_sidebar": True})
    wait_log(qtbot, manager, p.id, "ADDED")
    # activate() runs while the restarted plugin is still "starting"; only running plugins contribute,
    # so wait until the restart has finished. ("ADDED" can only come from the new process, so this
    # cannot match the old one that was running before set_permissions.)
    qtbot.waitUntil(lambda: manager.state(p.id)[0] == "running", timeout=30000)
    assert [i["id"] for _p, i in manager.active_contributions("menu_items")] == ["m1"]
    assert [i["id"] for _p, i in manager.active_contributions("context_menus")] == ["c1"]
    assert [i["id"] for _p, i in manager.active_contributions("sidebar_panels")] == ["main"]


# ------------------------------------------------------------------------------ SSH through Core APIs
def test_ssh_run_many_requires_approval_and_uses_ssh_service(qtbot, manager, tmp_path, servers, ctx, monkeypatch):
    calls = []

    def fake_run(server, command, timeout=None, cancel_event=None, input_text=None):
        calls.append((server.name, command))
        return SimpleNamespace(returncode=0, stdout=f"hello from {server.name}\n", stderr="")

    monkeypatch.setattr(ctx.ssh, "run", fake_run)
    asked = []
    manager.api.approver = lambda name, cmd, srvs, assessment: asked.append((name, cmd, [s.name for s in srvs],
                                                                              assessment.dangerous)) or True
    a, b = servers
    code = f"""
import json
import termora_plugin as tp
def activate(ctx):
    job = ctx.ssh.run_many([{a.id}, {b.id}], "uptime")
    @job.on_update
    def upd(u):
        if u["status"] in ("ok", "failed"):
            ctx.log.info("UPDATE " + json.dumps(u, sort_keys=True))
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["execute_command"], grant=["execute_command"])
    lines = wait_log(qtbot, manager, p.id, "UPDATE", n=2)
    assert asked == [("Sample", "uptime", ["web1", "db1"], False)]
    assert sorted(calls) == [("db1", "uptime"), ("web1", "uptime")]
    assert any('"output": "hello from web1\\n"' in ln and '"status": "ok"' in ln for ln in lines)


def test_denied_and_dangerous_commands(qtbot, manager, tmp_path, servers, ctx, monkeypatch):
    monkeypatch.setattr(ctx.ssh, "run", lambda *a, **k: pytest.fail("must not run without approval"))
    flagged = []
    manager.api.approver = lambda name, cmd, srvs, assessment: flagged.append(assessment.dangerous) or False
    a, _b = servers
    code = f"""
import termora_plugin as tp
def activate(ctx):
    for cmd in ("rm -rf / --no-preserve-root", "ls\\nreboot"):
        try:
            ctx.ssh.run_many([{a.id}], cmd)
        except tp.UserDenied:
            ctx.log.info("USERDENIED")
        except tp.PluginError as e:
            ctx.log.info("REJECTED " + str(e))
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["execute_command"], grant=["execute_command"])
    wait_log(qtbot, manager, p.id, "REJECTED")
    assert log_lines(manager, p.id, "USERDENIED") and flagged == [True]      # dangerous flagged, user said no
    assert "single line" in log_lines(manager, p.id, "REJECTED")[0]          # multi-line never reaches the user


def test_cancel_running_job(qtbot, manager, tmp_path, servers, ctx, monkeypatch):
    started = threading.Event()

    def slow_run(server, command, timeout=None, cancel_event=None, input_text=None):
        started.set()
        for _ in range(100):
            if cancel_event.is_set():
                from app.core.errors import SSHError
                raise SSHError("Operation cancelled.", SSHError.CANCELLED)
            time.sleep(0.05)
        return SimpleNamespace(returncode=0, stdout="done", stderr="")

    monkeypatch.setattr(ctx.ssh, "run", slow_run)
    manager.api.approver = lambda *a: True
    a, _b = servers
    code = f"""
import threading
def activate(ctx):
    job = ctx.ssh.run_many([{a.id}], "sleep 30")
    @job.on_update
    def upd(u):
        if u["status"] == "running":
            threading.Timer(0.3, job.cancel).start()
        if u["status"] in ("cancelled", "ok", "failed"):
            ctx.log.info("FINAL " + u["status"])
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["execute_command"], grant=["execute_command"])
    assert wait_log(qtbot, manager, p.id, "FINAL")[0] == "FINAL cancelled"


# ------------------------------------------------------------------------------ hooks
def test_hooks_need_declaration_and_permission(qtbot, manager, tmp_path, servers, ctx):
    code = """
import json
def activate(ctx):
    @ctx.on("on_server_select")
    def sel(p):
        ctx.log.info("SELECT " + p["server"]["name"])
    @ctx.on("on_command_run")
    def cmd(p):
        ctx.log.info("CMD " + p["command"])
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["read_servers"], grant=["read_servers"],
              hooks=["on_server_select"])
    a, _b = servers
    ctx.bus.server_selected.emit(a)
    ctx.bus.command_run.emit({"kind": "ssh", "title": "x", "server": a, "command": "mysql -p secret"})
    assert wait_log(qtbot, manager, p.id, "SELECT")[0] == "SELECT web1"
    time.sleep(0.5)
    assert log_lines(manager, p.id, "CMD") == []          # not declared + no read_terminal_output


def test_command_hook_is_redacted(qtbot, manager, tmp_path, servers, ctx):
    code = """
def activate(ctx):
    @ctx.on("on_command_run")
    def cmd(p):
        ctx.log.info("CMD " + p["command"])
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["read_terminal_output"], grant=["read_terminal_output"],
              hooks=["on_command_run"])
    a, _b = servers
    ctx.bus.command_run.emit({"kind": "ssh", "title": "x", "server": a,
                              "command": "export API_TOKEN=abc123secretvalue password=hunter2"})
    line = wait_log(qtbot, manager, p.id, "CMD")[0]
    assert "hunter2" not in line and "abc123secretvalue" not in line


# ------------------------------------------------------------------------------ declarative UI
def test_ui_render_is_validated(qtbot, manager, tmp_path):
    rendered = []
    manager.api.panel_render.connect(lambda pid, panel, spec: rendered.append(spec))
    code = """
import termora_plugin as tp
def activate(ctx):
    panel = ctx.panel("main")
    try:
        panel.render({"type": "script", "src": "evil"})
    except tp.PluginError as e:
        ctx.log.info("BAD " + str(e))
    panel.render(tp.ui.column(tp.ui.heading("Hi"), tp.ui.button("go", "Go")))
    ctx.log.info("GOOD")
"""
    p = start(qtbot, manager, tmp_path, code, permissions=["register_sidebar"], grant=["register_sidebar"],
              contributes={"sidebar_panels": [{"id": "main", "title": "Main"}]})
    wait_log(qtbot, manager, p.id, "GOOD")
    assert "Unknown UI element type 'script'" in log_lines(manager, p.id, "BAD")[0]
    qtbot.waitUntil(lambda: len(rendered) == 1, timeout=5000)
    assert rendered[0]["children"][1] == {"type": "button", "id": "go", "label": "Go", "enabled": True}


# ------------------------------------------------------------------------------ abuse limits
def test_message_flood_is_rate_limited(qtbot, manager, tmp_path):
    code = """
import time
def activate(ctx):
    for i in range(3000):
        ctx.log.debug("spam %d" % i)
    time.sleep(1.3)                     # next window: this message is accepted and reports the drops
    ctx.log.info("AFTER")
"""
    p = start(qtbot, manager, tmp_path, code)
    qtbot.waitUntil(lambda: any(e["message"] == "AFTER" for e in manager.logger.entries(p.id, 5000)), timeout=30000)
    entries = manager.logger.entries(p.id, 5000)
    spam = [e for e in entries if e["message"].startswith("spam")]
    assert len(spam) <= 300 + 5, len(spam)                  # the flood was cut off at the rate limit
    assert any("were dropped" in e["message"] for e in entries)
    assert manager.ping(p.id), "Termora still talks to the plugin"


def test_plugin_settings_are_capped(manager, tmp_path):
    from app.core.errors import ValidationError
    p = manager.install_bundled(make_plugin(tmp_path / "cap"))
    for i in range(200):
        manager.registry.set_setting(p.id, f"k{i}", i)
    manager.registry.set_setting(p.id, "k5", "update an existing key is fine")
    with pytest.raises(ValidationError, match="at most 200"):
        manager.registry.set_setting(p.id, "one_more", 1)
    with pytest.raises(ValidationError, match="too large"):
        manager.registry.set_setting(p.id, "k1", "x" * 70000)
