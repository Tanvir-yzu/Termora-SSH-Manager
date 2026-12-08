"""End-to-end tests driving the real Windows OpenSSH binaries against the local
fake SSH server (tests/integration/fake_sshd.py). No external VPS is needed."""
from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

from app.core.errors import SSHError
from app.models.models import AuthMethod, RemoteEntry
from app.security.credentials import CredentialStore
from app.services.host_keys import HostKeyService
from app.services.key_service import KeyService
from app.services.monitoring_service import MonitoringService, tcp_probe
from app.services.sftp_service import SFTPService, TransferJob
from app.services.ssh_command import SSHCommandBuilder
from app.services.ssh_service import SSHService
from tests.integration.fake_sshd import FakeSSHServer

pytestmark = pytest.mark.integration
TEST_SERVICE = "OpenSSHManager-IntegrationTest"


@pytest.fixture(scope="module")
def client_key(tmp_path_factory, openssh):
    d = tmp_path_factory.mktemp("keys")
    ks = KeyService(openssh, d)
    path = ks.generate("ed25519", "id_it", comment="integration")
    return path


@pytest.fixture(scope="module")
def server(tmp_path_factory, client_key):
    root = tmp_path_factory.mktemp("remote")
    pub = Path(str(client_key) + ".pub").read_text()
    srv = FakeSSHServer(root, authorized_pubkeys=[pub]).start()
    yield srv
    srv.stop()


@pytest.fixture(scope="module")
def creds():
    cs = CredentialStore(TEST_SERVICE)
    yield cs
    for sid in (9001, 9002):
        cs.delete_password(sid)


@pytest.fixture
def env(openssh, settings, creds, tmp_path, server):
    kh = tmp_path / "known_hosts"
    settings.set("known_hosts_file", str(kh))
    builder = SSHCommandBuilder(openssh, settings, creds)
    return {
        "builder": builder, "known_hosts": kh,
        "hostkeys": HostKeyService(openssh, settings),
        "ssh": SSHService(builder), "sftp": SFTPService(builder),
    }


def _server(make_server, srv, **kw):
    base = dict(host="127.0.0.1", port=srv.port, username="tester", connect_timeout=5)
    base.update(kw)
    return make_server(**base)


def _trust(env, srv):
    keys = env["hostkeys"].scan("127.0.0.1", srv.port)
    env["hostkeys"].trust(keys)


def test_unknown_host_key_is_rejected(env, server, make_server, creds):
    creds.set_password(9001, "s3cret")
    s = _server(make_server, server, id=9001, auth_method=AuthMethod.PASSWORD)
    res = env["ssh"].test_connection(s)
    assert not res.ok and res.kind == SSHError.HOST_KEY_UNKNOWN
    assert not env["hostkeys"].is_known("127.0.0.1", server.port)


def test_scan_fingerprint_and_trust(env, server):
    keys = env["hostkeys"].scan("127.0.0.1", server.port)
    assert keys and keys[0].fingerprint.startswith("SHA256:")
    assert keys[0].line.startswith(f"[127.0.0.1]:{server.port} ")
    env["hostkeys"].trust(keys)
    assert env["hostkeys"].is_known("127.0.0.1", server.port)
    assert env["hostkeys"].remove("127.0.0.1", server.port)
    assert not env["hostkeys"].is_known("127.0.0.1", server.port)


def test_changed_host_key_is_rejected(env, server, make_server, creds):
    # Write a *different* key for this host -> must be refused as changed.
    import paramiko
    other = paramiko.ECDSAKey.generate()
    env["known_hosts"].write_text(f"[127.0.0.1]:{server.port} {other.get_name()} {other.get_base64()}\n")
    creds.set_password(9001, "s3cret")
    res = env["ssh"].test_connection(_server(make_server, server, id=9001, auth_method=AuthMethod.PASSWORD))
    assert not res.ok and res.kind == SSHError.HOST_KEY_CHANGED


def test_password_auth_via_askpass(env, server, make_server, creds):
    _trust(env, server)
    creds.set_password(9001, "s3cret")
    res = env["ssh"].test_connection(_server(make_server, server, id=9001, auth_method=AuthMethod.PASSWORD))
    assert res.ok, res.message


def test_wrong_password_is_auth_failure(env, server, make_server, creds):
    _trust(env, server)
    creds.set_password(9002, "wrong")
    res = env["ssh"].test_connection(_server(make_server, server, id=9002, auth_method=AuthMethod.PASSWORD))
    assert not res.ok and res.kind == SSHError.AUTH


def test_key_auth(env, server, make_server, client_key):
    _trust(env, server)
    s = _server(make_server, server, auth_method=AuthMethod.KEY, private_key_path=str(client_key))
    res = env["ssh"].test_connection(s)
    assert res.ok, res.message


def test_known_hosts_path_with_spaces(openssh, settings, creds, tmp_path, server, make_server, client_key):
    """Regression: an unquoted path was split by ssh into two files, so every host-key check failed."""
    kh = tmp_path / "John Smith" / ".ssh" / "known_hosts"
    kh.parent.mkdir(parents=True)
    settings.set("known_hosts_file", str(kh))
    hostkeys = HostKeyService(openssh, settings)
    hostkeys.trust(hostkeys.scan("127.0.0.1", server.port))
    assert hostkeys.is_known("127.0.0.1", server.port)
    s = _server(make_server, server, auth_method=AuthMethod.KEY, private_key_path=str(client_key))
    res = SSHService(SSHCommandBuilder(openssh, settings, creds)).test_connection(s)
    assert res.ok, res.message


def test_connection_timeout(env, make_server):
    # A TCP listener that never speaks SSH -> handshake must time out.
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(5)
    conns = []
    stop = threading.Event()

    def accept():
        lsock.settimeout(0.5)
        while not stop.is_set():
            try:
                conns.append(lsock.accept()[0])
            except OSError:
                pass
    threading.Thread(target=accept, daemon=True).start()
    try:
        s = make_server(host="127.0.0.1", port=lsock.getsockname()[1], connect_timeout=2)
        t = time.monotonic()
        res = env["ssh"].test_connection(s)
        assert not res.ok and res.kind == SSHError.TIMEOUT
        assert time.monotonic() - t < 20
    finally:
        stop.set()
        lsock.close()


def test_connection_refused(env, make_server):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    res = env["ssh"].test_connection(make_server(host="127.0.0.1", port=port, connect_timeout=3))
    assert not res.ok and res.kind in (SSHError.REFUSED, SSHError.TIMEOUT)


def test_cancel_running_operation(env, make_server):
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(5)
    ev = threading.Event()
    threading.Timer(1.0, ev.set).start()
    try:
        s = make_server(host="127.0.0.1", port=lsock.getsockname()[1], connect_timeout=30)
        t = time.monotonic()
        with pytest.raises(SSHError) as ei:
            env["ssh"].run(s, "true", cancel_event=ev)
        assert ei.value.kind == SSHError.CANCELLED and time.monotonic() - t < 10
    finally:
        lsock.close()


def test_sftp_operations(env, server, make_server, client_key, tmp_path):
    _trust(env, server)
    s = _server(make_server, server, auth_method=AuthMethod.KEY, private_key_path=str(client_key))
    sftp: SFTPService = env["sftp"]
    root = server.root
    weird = "a[1] it's.txt"  # NTFS forbids '"' and '*'; brackets still exercise glob escaping
    (root / weird).write_text("weird")
    (root / "plain.txt").write_text("plain")
    assert sftp.home(s) == "/"
    names = {e.name for e in sftp.list_dir(s, "/")}
    assert {weird, "plain.txt"} <= names

    sftp.mkdir(s, "/new dir")
    assert (root / "new dir").is_dir()
    sftp.rename(s, "/plain.txt", "/new dir/renamed.txt")
    assert (root / "new dir" / "renamed.txt").read_text() == "plain"
    sub = sftp.list_dir(s, "/new dir")
    assert [e.name for e in sub] == ["renamed.txt"] and sub[0].path == "/new dir/renamed.txt"

    # Glob characters must not expand: deleting the weird file must leave others intact.
    (root / "a1 it's.txt").write_text("keep")  # would match the unescaped glob a[1]...
    sftp.remove(s, RemoteEntry(weird, "/" + weird, False, 0, "-rw-r--r--", ""))
    assert not (root / weird).exists() and (root / "a1 it's.txt").exists()

    # Upload & download with progress, including a directory tree
    local = tmp_path / "up"
    (local / "nested").mkdir(parents=True)
    (local / "a.bin").write_bytes(b"A" * 300_000)
    (local / "nested" / "b.txt").write_text("bee")
    events = []
    job = TransferJob("upload", str(local / "a.bin"), "/a.bin")
    sftp.run_transfer(s, job, events.append)
    assert job.status == "done", job.message
    assert (root / "a.bin").stat().st_size == 300_000 and events

    job = TransferJob("upload", str(local), "/up", is_dir=True)
    sftp.run_transfer(s, job)
    assert job.status == "done", job.message
    assert (root / "up" / "nested" / "b.txt").read_text() == "bee"

    dl = tmp_path / "dl"
    dl.mkdir()
    job = TransferJob("download", str(dl / "a.bin"), "/a.bin")
    sftp.run_transfer(s, job)
    assert job.status == "done" and (dl / "a.bin").stat().st_size == 300_000

    job = TransferJob("download", str(dl / "up"), "/up", is_dir=True)
    sftp.run_transfer(s, job)
    assert job.status == "done", job.message
    assert (dl / "up" / "nested" / "b.txt").read_text() == "bee"

    # Recursive delete
    sftp.remove(s, RemoteEntry("up", "/up", True, 0, "drwxr-xr-x", ""))
    assert not (root / "up").exists()

    # Errors are reported, not swallowed
    with pytest.raises(SSHError):
        sftp.list_dir(s, "/does/not/exist")
    job = TransferJob("download", str(dl / "missing"), "/missing.bin")
    sftp.run_transfer(s, job)
    assert job.status == "failed"


def test_sftp_transfer_cancel(env, server, make_server, client_key, tmp_path):
    _trust(env, server)
    s = _server(make_server, server, auth_method=AuthMethod.KEY, private_key_path=str(client_key))
    big = tmp_path / "big.bin"
    big.write_bytes(b"\0" * (150 * 1024 * 1024))
    job = TransferJob("upload", str(big), "/big.bin")
    job.cancel_event.set()
    env["sftp"].run_transfer(s, job)
    assert job.status == "cancelled"


def test_monitoring_collect(env, server, make_server, client_key):
    _trust(env, server)
    s = _server(make_server, server, id=1, auth_method=AuthMethod.KEY, private_key_path=str(client_key))
    snap = MonitoringService(env["ssh"]).collect(s)
    assert snap.ssh_ok, snap.error
    assert snap.cpu_percent is not None and snap.mem_percent == 50.0 and snap.latency_ms is not None


def test_monitoring_unreachable(env, make_server):
    s = make_server(id=1, host="127.0.0.1", port=1, connect_timeout=2)
    snap = MonitoringService(env["ssh"]).collect(s)
    assert not snap.ssh_ok and snap.error


def test_tcp_probe(server):
    r = tcp_probe("127.0.0.1", server.port)
    assert r.online and r.banner.startswith("SSH-2.0")


def test_tcp_probe_requires_ssh_banner():
    # A listener that accepts but never speaks SSH (like a proxy/TUN adapter) is NOT online.
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen(5)
    try:
        r = tcp_probe("127.0.0.1", lsock.getsockname()[1], timeout=1.0)
        assert not r.online and "banner" in r.error
    finally:
        lsock.close()


def test_host_key_fetch_via_ssh_fallback(env, server):
    lines, _err = env["hostkeys"].fetch_via_ssh("127.0.0.1", server.port, 10)
    assert lines and lines[0].startswith(f"[127.0.0.1]:{server.port} ")
    via_scan = {k.fingerprint for k in env["hostkeys"].scan("127.0.0.1", server.port)}
    assert {k.fingerprint for k in env["hostkeys"].fingerprints(lines)} <= via_scan
