"""Native Rust SSH backend (termora_engine.SshSession) against the paramiko fake server."""
from __future__ import annotations

import socket
import time

import paramiko
import pytest

from app.terminal.engine.rust_backend import RustBackend
from tests.integration.fake_sshd import FakeSSHServer

_RB = RustBackend()
te = _RB._load()
pytestmark = pytest.mark.skipif(te is None or not hasattr(te, "SshSession"),
                                reason="native engine with the ssh feature is not installed")
PASSWORD = "s3cret-Pa55"


@pytest.fixture
def key(tmp_path):
    """An ed25519 key in OpenSSH format (what Termora's key generator produces) and an encrypted one."""
    import shutil
    import subprocess

    exe = shutil.which("ssh-keygen")
    if not exe:
        pytest.skip("ssh-keygen not found")
    path, enc = tmp_path / "id_ed25519", tmp_path / "id_ed25519_enc"
    subprocess.run([exe, "-q", "-t", "ed25519", "-N", "", "-f", str(path)], check=True)
    subprocess.run([exe, "-q", "-t", "ed25519", "-N", "phrase", "-f", str(enc)], check=True)
    pubs = [(p.parent / (p.name + ".pub")).read_text().strip() for p in (path, enc)]
    return pubs, str(path), str(enc)


@pytest.fixture
def server(tmp_path, key):
    pubs, _, _ = key
    srv = FakeSSHServer(tmp_path / "root", password=PASSWORD, authorized_pubkeys=pubs).start()
    yield srv
    srv.stop()


def connect(server, known_hosts, **kw):
    kw.setdefault("password", PASSWORD)
    return te.SshSession("127.0.0.1", server.port, server.username, known_hosts=str(known_hosts),
                         timeout_ms=5000, **kw)


def read_until(s, want: str, timeout: float = 10.0) -> str:
    end, out = time.monotonic() + timeout, ""
    while time.monotonic() < end:
        chunk = s.read(100)
        if chunk is None:
            break
        out += chunk
        if want in out:
            break
    return out


def test_unknown_host_is_never_trusted_automatically(server, tmp_path):
    kh = tmp_path / "known_hosts"
    with pytest.raises(te.UnknownHostError) as exc:
        connect(server, kh)
    _msg, host, fingerprint, line = exc.value.args
    assert host == f"[127.0.0.1]:{server.port}" and fingerprint.startswith("SHA256:")
    assert server.host_key.get_base64() in line
    assert not kh.exists()                          # nothing was written
    with pytest.raises(te.UnknownHostError):        # a different fingerprint is not accepted either
        connect(server, kh, trusted_fingerprint="SHA256:not-the-right-one")
    # The user confirmed the fingerprint: connect and remember it.
    s = connect(server, kh, trusted_fingerprint=fingerprint, save_trusted=True)
    assert s.fingerprint == fingerprint
    s.close()
    assert server.host_key.get_base64() in kh.read_text()
    connect(server, kh).close()                     # now known: no confirmation needed


def test_changed_host_key_is_refused(server, tmp_path):
    other = paramiko.ECDSAKey.generate()
    kh = tmp_path / "known_hosts"
    kh.write_text(f"[127.0.0.1]:{server.port} {other.get_name()} {other.get_base64()}\n")
    with pytest.raises(te.HostKeyChangedError) as exc:
        connect(server, kh)
    assert "CHANGED" in str(exc.value)
    with pytest.raises(te.HostKeyChangedError):     # even a "trusted" fingerprint cannot override it
        connect(server, kh, trusted_fingerprint=exc.value.args[3])


@pytest.fixture
def known(server, tmp_path):
    kh = tmp_path / "kh"
    kh.write_text(server.host_key_line + "\n")
    return kh


def test_shell_io_resize_and_exit(server, known):
    s = connect(server, known, cols=100, rows=30)
    assert s.is_alive()
    assert "Welcome to fake-sshd" in read_until(s, "$ ")
    s.write("hello ünïcode\r")
    assert "you typed: hello ünïcode" in read_until(s, "you typed: hello ünïcode")
    s.resize(120, 40)
    s.write("exit\r")
    assert s.wait(10000)
    assert s.exit_code == 0 and not s.is_alive()
    while s.read(100) is not None:
        pass
    with pytest.raises(te.SessionClosed):
        s.write("x")
    assert s.close()


def test_wrong_password_and_no_secret_in_error(server, known):
    with pytest.raises(te.SshAuthError) as exc:
        connect(server, known, password="wrong-Secret-123")
    assert "wrong-Secret-123" not in str(exc.value) and "password" in str(exc.value)


def test_private_key_and_passphrase(server, known, key):
    _, plain, enc = key
    connect(server, known, password=None, key_path=plain).close()
    with pytest.raises(te.SshAuthError) as exc:
        connect(server, known, password=None, key_path=enc)
    assert "phrase" in str(exc.value).lower()
    s = connect(server, known, password=None, key_path=enc, passphrase="phrase")
    s.close()
    with pytest.raises(te.SshAuthError) as exc:
        connect(server, known, password=None, key_path=enc, passphrase="bad-pass-xyz")
    assert "bad-pass-xyz" not in str(exc.value)


def test_legacy_encrypted_pem_key_gets_a_clear_message(server, known, tmp_path):
    p = tmp_path / "legacy"
    paramiko.RSAKey.generate(2048).write_private_key_file(str(p), password="pw")
    with pytest.raises(te.SshAuthError) as exc:
        connect(server, known, password=None, key_path=str(p), passphrase="pw")
    assert "legacy encrypted PEM" in str(exc.value) and "ssh-keygen -p" in str(exc.value)


def test_key_falls_back_to_password(server, known, tmp_path):
    stranger = paramiko.RSAKey.generate(2048)
    p = tmp_path / "other"
    stranger.write_private_key_file(str(p))
    connect(server, known, key_path=str(p)).close()      # key rejected, password accepted


def test_connection_refused_and_timeout(tmp_path):
    kh = tmp_path / "kh"
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()                                        # nothing listens there now
    with pytest.raises(te.SshConnectError):
        te.SshSession("127.0.0.1", port, "u", known_hosts=str(kh), password="x", timeout_ms=3000)
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen(1)                                     # accepts TCP but never speaks SSH
    t = time.monotonic()
    with pytest.raises(te.SshConnectError) as exc:
        te.SshSession("127.0.0.1", silent.getsockname()[1], "u", known_hosts=str(kh), password="x",
                      timeout_ms=1500)
    assert "timed out" in str(exc.value) and time.monotonic() - t < 6
    silent.close()


def test_health_reports_ssh():
    assert te.health_check()["ssh"] is True
