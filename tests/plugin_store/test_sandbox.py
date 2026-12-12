"""Sandbox capability detection, launch plans, permission scopes and (on Linux with bubblewrap) real OS-level
enforcement. The enforcement test is skipped where bubblewrap cannot create a sandbox; Termora then reports
"no OS sandbox" and blocks community plugins by default (see test_install.py)."""
from __future__ import annotations

import sys
import textwrap

import pytest

from app.core.errors import ValidationError
from app.plugins import manifest as mf
from app.plugins import sandbox as sb
from tests.plugins.conftest import make_plugin, zip_plugin

ISOLATED = sb.SandboxCapability("linux", "bubblewrap", True, True, True, (), "/usr/bin/bwrap")
LIMITS = sb.SandboxCapability("windows", "job_object", False, False, True, ())


def test_detect_reports_honestly():
    cap = sb.detect(force=True)
    if sys.platform == "win32":
        assert cap.mechanism == "job_object" and not cap.isolated
        assert "NOT restricted" in " ".join(cap.details) and cap.summary.startswith("No OS sandbox")
    else:
        assert cap.isolated == (cap.mechanism == "bubblewrap")


@pytest.mark.skipif(sys.platform == "win32", reason="bubblewrap is Linux only")
def test_sandbox_can_be_disabled(monkeypatch):
    monkeypatch.setenv(sb.DISABLE_ENV, "off")
    cap = sb.detect(force=True)
    assert not cap.isolated and "disabled" in " ".join(cap.details)
    monkeypatch.delenv(sb.DISABLE_ENV)
    sb.detect(force=True)


def test_plan_is_inactive_without_isolation():
    plan = sb.make_plan(LIMITS, enabled=True, granted={"access_network"}, fs_requests=[])
    assert not plan.active and plan.wrap(["host"], sb.Path("/p"), sb.Path("/d")) == ["host"]
    assert not sb.make_plan(ISOLATED, enabled=False, granted=set(), fs_requests=[]).active


def test_wrap_command_restricts_files_and_network(tmp_path):
    reqs = [{"path": "$DOCUMENTS/Reports", "access": "read"}]
    plan = sb.make_plan(ISOLATED, enabled=True, granted=set(), fs_requests=reqs)
    plan.socket_dir = tmp_path / "sock"
    cmd = plan.wrap(["/usr/bin/python3", "-I", "host.py"], tmp_path / "plugin", tmp_path / "data")
    joined = " ".join(cmd)
    assert cmd[0] == "/usr/bin/bwrap" and "--unshare-all" in cmd and "--share-net" not in cmd
    assert "--die-with-parent" in cmd and "--cap-drop" in cmd
    assert f"--ro-bind {tmp_path / 'plugin'} {tmp_path / 'plugin'}" in joined
    assert f"--bind {tmp_path / 'data'} {tmp_path / 'data'}" in joined
    assert f"--bind {tmp_path / 'sock'} {sb.SANDBOX_SOCKET_DIR}" in joined
    assert "Reports" not in joined                       # access_filesystem not granted → folder not visible
    home = str(sb.Path.home())
    assert f"--bind {home} " not in joined and f"--ro-bind {home} " not in joined     # home is never mounted
    assert f"--setenv HOME {tmp_path / 'data'}" in joined
    assert cmd[-3:] == ["/usr/bin/python3", "-I", "host.py"]


def test_wrap_grants_network_and_folders_only_when_granted(tmp_path, monkeypatch):
    docs = tmp_path / "Documents" / "Reports"
    docs.mkdir(parents=True)
    monkeypatch.setattr(sb, "known_folder", lambda root: tmp_path / "Documents" if root == "$DOCUMENTS" else None)
    reqs = [{"path": "$DOCUMENTS/Reports", "access": "read_write"}]
    plan = sb.make_plan(ISOLATED, enabled=True, granted={"access_network", "access_filesystem"}, fs_requests=reqs)
    plan.socket_dir = tmp_path / "s"
    cmd = plan.wrap(["py"], tmp_path / "p", tmp_path / "d")
    assert "--share-net" in cmd
    assert f"--bind {docs} {docs}" in " ".join(cmd)



def test_tunnel_permission_alone_gives_no_network(tmp_path):
    """M3 follow-up: open_public_tunnel without access_network serves on a Unix socket, no --share-net."""
    plan = sb.make_plan(ISOLATED, enabled=True, granted={"open_public_tunnel"}, fs_requests=[])
    assert not plan.network and plan.tunnel_socket
    plan.socket_dir = tmp_path / "s"
    plan.tunnel_dir = tmp_path / "t"
    cmd = plan.wrap(["py"], tmp_path / "p", tmp_path / "d")
    joined = " ".join(cmd)
    assert "--share-net" not in cmd and "/etc/resolv.conf" not in joined
    assert f"--bind {tmp_path / 't'} {sb.SANDBOX_TUNNEL_DIR}" in joined
    assert plan.tunnel_socket_child == f"{sb.SANDBOX_TUNNEL_DIR}/{sb.TUNNEL_SOCKET_NAME}"


def test_tunnel_with_network_keeps_the_port_owner_flow(tmp_path):
    plan = sb.make_plan(ISOLATED, enabled=True, granted={"open_public_tunnel", "access_network"}, fs_requests=[])
    assert plan.network and not plan.tunnel_socket
    plan.socket_dir = tmp_path / "s"
    cmd = plan.wrap(["py"], tmp_path / "p", tmp_path / "d")
    assert "--share-net" in cmd and sb.SANDBOX_TUNNEL_DIR not in " ".join(cmd)
    # no OS sandbox (Windows, Linux without bubblewrap): no socket mode either
    assert not sb.make_plan(LIMITS, enabled=True, granted={"open_public_tunnel"}, fs_requests=[]).tunnel_socket
    assert not sb.make_plan(ISOLATED, enabled=False, granted={"open_public_tunnel"}, fs_requests=[]).tunnel_socket


def test_tunnel_dir_is_private_and_removed(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    plan = sb.make_plan(ISOLATED, enabled=True, granted={"open_public_tunnel"}, fs_requests=[])
    plan.prepare()
    try:
        assert plan.tunnel_dir is not None and plan.tunnel_dir.is_dir() and plan.tunnel_dir.parent == tmp_path
        if sys.platform != "win32":
            assert (plan.tunnel_dir.stat().st_mode & 0o777) == 0o700
        tunnel_dir = plan.tunnel_dir
        plan.cleanup()                                  # the IPC folder goes after connecting ...
        assert tunnel_dir.is_dir(), "... but the tunnel folder stays while the plugin runs"
    finally:
        plan.cleanup_tunnel()
    assert not tunnel_dir.exists() and plan.tunnel_dir is None


def test_process_exit_removes_the_tunnel_dir(tmp_path, monkeypatch):
    from app.plugins.process_host import PluginProcess
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    plan = sb.make_plan(ISOLATED, enabled=True, granted={"open_public_tunnel"}, fs_requests=[])
    plan.prepare()
    tunnel_dir = plan.tunnel_dir
    proc = PluginProcess("com.x", tmp_path, "p.py", tmp_path / "d", 0, "t", False, lambda *a: None, sandbox=plan)
    proc.kill()                                         # never started: kill is still the single exit path
    plan.cleanup()
    assert not tunnel_dir.exists()


@pytest.mark.parametrize("paths", [
    [{"path": "/etc", "access": "read"}],
    [{"path": "$HOME/../x", "access": "read"}],
    [{"path": "$HOME", "access": "read"}],
    [{"path": "$DOCUMENTS/a", "access": "admin"}],
    [{"path": "C:/Windows", "access": "read"}],
    [],
])
def test_filesystem_scopes_validated(paths):
    data = {"id": "com.a.b", "name": "x", "version": "1.0.0", "api_version": 1, "entry": "p.py",
            "permissions": ["access_filesystem"],
            "permission_details": {"access_filesystem": {"reason": "r", "paths": paths}}}
    with pytest.raises(ValidationError):
        mf.validate(data)


def test_permission_details_only_for_requested_permissions():
    data = {"id": "com.a.b", "name": "x", "version": "1.0.0", "api_version": 1, "entry": "p.py",
            "permissions": [], "permission_details": {"execute_command": {"reason": "r"}}}
    with pytest.raises(ValidationError, match="not a requested permission"):
        mf.validate(data)
    ok = mf.validate({**data, "permissions": ["access_filesystem"], "permission_details": {
        "access_filesystem": {"reason": "Reports", "paths": [{"path": "$DOCUMENTS\\Reports/", "access": "read"}]}}})
    assert ok.filesystem_paths == [{"path": "$DOCUMENTS/Reports", "access": "read"}]
    assert ok.reason("access_filesystem") == "Reports"


def test_register_settings_gates_settings_page(manager, tmp_path):
    page = {"settings_page": {"title": "S", "fields": [{"key": "a", "type": "text", "label": "A"}]}}
    legacy = manager.install_zip(zip_plugin(make_plugin(tmp_path / "l", "com.test.legacy", contributes=page),
                                            tmp_path / "l.zip"))
    assert manager.settings_page_allowed(legacy.id)          # API 1 plugins keep their page
    new = manager.install_zip(zip_plugin(make_plugin(tmp_path / "n", "com.test.newer", contributes=page,
                                                     permissions=["register_settings"]), tmp_path / "n.zip"))
    assert not manager.settings_page_allowed(new.id)
    manager.set_permissions(new.id, {"register_settings": True})
    assert manager.settings_page_allowed(new.id)


def test_crash_monitor_records_events(qtbot, manager, tmp_path):
    p = manager.install_zip(zip_plugin(make_plugin(tmp_path / "c", "com.test.mon"), tmp_path / "c.zip"))
    done = []
    manager.set_enabled(p.id, True, on_done=done.append)
    qtbot.waitUntil(lambda: bool(done), timeout=30000)
    manager.stop_sync(p.id)
    events = [e["event"] for e in manager.logs.runtime_events(p.id)]
    assert "started" in events and "stopped" in events
    assert "Runtime events" in manager.logs.export_text(p.id)


# --------------------------------------------------------------------------------- real OS enforcement (Linux)
PROBE = '''
import os, _socket
def activate(ctx):
    out = []
    try:
        open({secret!r}).read()
        out.append("file:readable")
    except Exception as e:
        out.append("file:denied:" + type(e).__name__)
    try:
        s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect(("1.1.1.1", 53))
        out.append("net:connected")
    except Exception as e:
        out.append("net:denied:" + type(e).__name__)
    out.append("home:" + os.environ.get("HOME", ""))
    ctx.log.info("PROBE " + " ".join(out))
'''


@pytest.mark.skipif(not sb.detect().isolated, reason="bubblewrap sandbox not available on this machine")
def test_bubblewrap_blocks_files_and_network(qtbot, manager, ctx, tmp_path):
    ctx.settings.set("plugin_sandbox_enabled", True)
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret", "utf-8")
    p = manager.install_zip(zip_plugin(make_plugin(tmp_path / "probe", "com.test.probe",
                                                   code=textwrap.dedent(PROBE.format(secret=str(secret)))),
                                       tmp_path / "probe.zip"))
    done = []
    manager.set_enabled(p.id, True, on_done=done.append)
    qtbot.waitUntil(lambda: bool(done), timeout=30000)
    assert done == [True], manager.registry.get(p.id).last_error
    assert manager.runtimes.get(p.id).process.sandboxed
    qtbot.waitUntil(lambda: any("PROBE" in e["message"] for e in manager.logger.entries(p.id)), timeout=10000)
    line = next(e["message"] for e in manager.logger.entries(p.id) if "PROBE" in e["message"])
    assert "file:denied" in line and "net:denied" in line, line
    assert str(manager.lifecycle.data_dir(p.id)) in line
