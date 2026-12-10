"""Port forwarding: storage, the ssh -L command, and the tunnel manager lifecycle."""
from __future__ import annotations

import socket
import sys
import textwrap

import pytest

from app.core.context import AppContext
from app.core.errors import ValidationError
from app.core.openssh import detect
from app.models.models import AuthMethod, Server, Tunnel
from app.security.credentials import CredentialStore
from app.services.ssh_command import SSHInvocation
from app.services.tunnel_service import (FAILED, RUNNING, STOPPED, TunnelManager, port_is_free,
                                         validate_tunnel)


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    c = AppContext(tmp_path / "t.db", credentials=CredentialStore("TunnelTest"), openssh=detect(probe_version=False))
    yield c
    c.close()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_repository_and_cascade(ctx):
    s = ctx.servers.create(Server(name="db", host="203.0.113.7", username="u", auth_method=AuthMethod.AGENT))
    t = ctx.tunnels.create(Tunnel(name="Postgres", server_id=s.id, local_port=15432, remote_port=5432))
    assert t.id and t.remote_host == "localhost" and not t.share_on_lan and t.spec == "127.0.0.1:15432:localhost:5432"
    t.share_on_lan, t.auto_start, t.remote_host = True, True, "10.0.0.9"
    t = ctx.tunnels.update(t)
    assert t.spec == "0.0.0.0:15432:10.0.0.9:5432" and t.auto_start
    assert [x.name for x in ctx.tunnels.list()] == ["Postgres"]
    ctx.servers.delete(s.id)
    assert ctx.tunnels.list() == [], "tunnels go with their server"


def test_downgrade_removes_table(ctx):
    from app.database.db import SCHEMA_VERSION
    assert SCHEMA_VERSION >= 6
    ctx.db.downgrade(5)
    assert not ctx.db.query("SELECT name FROM sqlite_master WHERE name = 'tunnels'")


def test_ssh_command_is_forward_only(ctx):
    s = Server(name="db", host="203.0.113.7", username="deploy", port=2222, auth_method=AuthMethod.AGENT)
    t = Tunnel(name="pg", server_id=1, local_port=5432, remote_port=5432)
    args = ctx.builder.ssh_tunnel(s, t.spec).args
    assert args[args.index("-L") + 1] == "127.0.0.1:5432:localhost:5432"
    assert "-N" in args and "ExitOnForwardFailure=yes" in args and "StrictHostKeyChecking=ask" not in args
    assert args[-1] == "203.0.113.7" and "GatewayPorts=yes" not in args
    assert "GatewayPorts=yes" in ctx.builder.ssh_tunnel(s, t.spec, gateway=True).args


@pytest.mark.parametrize("bad", [
    Tunnel(name="", server_id=1, local_port=1, remote_port=1),
    Tunnel(name="x", server_id=1, local_port=0, remote_port=1),
    Tunnel(name="x", server_id=1, local_port=1, remote_port=70000),
    Tunnel(name="x", server_id=1, local_port=1, remote_port=1, remote_host="-oProxyCommand=calc"),
    Tunnel(name="x", server_id=1, local_port=1, remote_port=1, remote_host="a b"),
])
def test_validation(bad):
    with pytest.raises(ValidationError):
        validate_tunnel(bad)


FAKE_SSH = textwrap.dedent('''
    import socket, sys, time
    mode, port = sys.argv[1], int(sys.argv[2])
    if mode == "deny":
        sys.stderr.write("root@203.0.113.7: Permission denied (publickey,password).\\n")
        sys.exit(255)
    s = socket.socket(); s.bind(("127.0.0.1", port)); s.listen()
    time.sleep(0.5)
    sys.stderr.write("channel 2: open failed: connect failed: Connection refused\\n"); sys.stderr.flush()
    time.sleep(60)
''')


def _manager(ctx, tmp_path, mode):
    script = tmp_path / "fake_ssh.py"
    script.write_text(FAKE_SSH, encoding="utf-8")
    mgr = TunnelManager(ctx.builder)
    mgr.builder = type("B", (), {"ssh_tunnel": staticmethod(
        lambda server, spec, gateway=False: SSHInvocation([sys.executable, str(script), mode,
                                                           spec.split(":")[1]], {}, False))})()
    return mgr


def test_manager_runs_reports_and_stops(qtbot, ctx, tmp_path):
    port = free_port()
    server = Server(name="db", host="203.0.113.7", username="u", connect_timeout=5)
    t = Tunnel(name="pg", server_id=1, local_port=port, remote_port=5432, id=1)
    mgr = _manager(ctx, tmp_path, "ok")
    states = []
    mgr.state_changed.connect(lambda i, s, m: states.append((s, m)))
    mgr.start(t, server)
    qtbot.waitUntil(lambda: mgr.state(1)[0] == RUNNING, timeout=15000)
    assert not port_is_free("127.0.0.1", port) and mgr.active_count() == 1
    qtbot.waitUntil(lambda: "could not reach localhost:5432" in mgr.state(1)[1], timeout=10000)
    mgr.stop(1)
    qtbot.waitUntil(lambda: mgr.state(1)[0] == STOPPED, timeout=10000)
    qtbot.waitUntil(lambda: port_is_free("127.0.0.1", port), timeout=5000)
    assert states[0][0] == "starting"


def test_manager_reports_login_failure_and_busy_port(qtbot, ctx, tmp_path):
    server = Server(name="db", host="203.0.113.7", username="u", connect_timeout=5)
    mgr = _manager(ctx, tmp_path, "deny")
    t = Tunnel(name="pg", server_id=1, local_port=free_port(), remote_port=5432, id=2)
    mgr.start(t, server)
    qtbot.waitUntil(lambda: mgr.state(2)[0] == FAILED, timeout=15000)
    assert "denied" in mgr.state(2)[1].lower() or "authentication" in mgr.state(2)[1].lower()

    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    try:
        t2 = Tunnel(name="x", server_id=1, local_port=busy.getsockname()[1], remote_port=1, id=3)
        mgr.start(t2, server)
        assert mgr.state(3)[0] == FAILED and "already used" in mgr.state(3)[1]
    finally:
        busy.close()
