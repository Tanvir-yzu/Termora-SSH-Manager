"""One-click key login: create a key, install the public key over the current login, verify, then switch."""
from __future__ import annotations

from pathlib import Path

import pytest

from app.core.context import AppContext
from app.core.errors import SSHError, ValidationError
from app.core.openssh import detect
from app.core.process import ProcessResult
from app.models.models import AuthMethod, Server
from app.security.credentials import CredentialStore
from app.services.key_login import (INSTALL_COMMAND, TEST_MARKER, KeyLoginService, key_file_name,
                                    validate_public_key)
from app.services.key_service import KeyService


class FakeSSH:
    """Records calls; the server accepts the key only once it has been 'installed'."""

    def __init__(self, refuse_key: bool = False):
        self.calls: list[tuple[Server, str, str | None]] = []
        self.installed: list[str] = []
        self.refuse_key = refuse_key

    def run(self, server, command, timeout=None, cancel_event=None, input_text=None):
        self.calls.append((server, command, input_text))
        if command == INSTALL_COMMAND:
            assert server.auth_method is AuthMethod.PASSWORD, "installs with the current login"
            key = input_text.strip()
            out = "TERMORA_PRESENT" if key in self.installed else "TERMORA_ADDED"
            self.installed.append(key)
            return ProcessResult([], 0, out + "\n", "", 0.1)
        assert server.auth_method is AuthMethod.KEY and Path(server.private_key_path).is_file()
        if self.refuse_key or not self.installed:
            raise SSHError("Permission denied (publickey).", SSHError.AUTH)
        return ProcessResult([], 0, TEST_MARKER + "\n", "", 0.1)


@pytest.fixture
def ctx(tmp_path, memory_keyring):
    c = AppContext(tmp_path / "k.db", credentials=CredentialStore("KeyLoginTest"), openssh=detect(probe_version=False))
    c.key_service = KeyService(c.openssh, tmp_path / "ssh")
    yield c
    c.close()


def _server(ctx, name: str = "Web 01 (prod)") -> Server:
    s = ctx.servers.create(Server(name=name, host="203.0.113.5", username="root",
                                  auth_method=AuthMethod.PASSWORD))
    ctx.credentials.set_password(s.id, "pw-not-real")
    return s


def test_public_key_validation_and_names():
    assert validate_public_key("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabcdefabcdefabcd me@pc\n")
    for bad in ("", "-----BEGIN OPENSSH PRIVATE KEY-----", "ssh-ed25519 AAAA\nrm -rf /", "echo hi; ssh-rsa AAAA"):
        with pytest.raises(ValidationError):
            validate_public_key(bad)
    s = Server(name="Web 01 (prod)", host="h", username="u")
    assert key_file_name(s, lambda n: False) == "termora_web_01_prod_ed25519"
    taken = {"termora_web_01_prod_ed25519"}
    assert key_file_name(s, taken.__contains__) == "termora_web_01_prod_ed25519_2"


def test_install_script_is_constant_and_key_goes_via_stdin():
    assert "$k" in INSTALL_COMMAND and "ssh-ed25519" not in INSTALL_COMMAND
    assert "grep -qxF" in INSTALL_COMMAND, "no duplicate lines in authorized_keys"
    assert "chmod 700" in INSTALL_COMMAND and "chmod 600" in INSTALL_COMMAND


def test_one_click_creates_installs_verifies_and_switches(ctx):
    s = _server(ctx)
    ssh = FakeSSH()
    svc = KeyLoginService(ssh, ctx.key_service, ctx.keys, ctx.servers, ctx.credentials)
    steps = []
    res = svc.run(s, None, remove_password=True, progress=lambda *a: steps.append(a[:2]))

    assert res.created_key and not res.already_installed and res.password_removed
    key_path = Path(res.key.private_key_path)
    assert key_path.name == "termora_web_01_prod_ed25519" and key_path.is_file()
    public = Path(str(key_path) + ".pub").read_text().strip()
    install = [c for c in ssh.calls if c[1] == INSTALL_COMMAND]
    assert len(install) == 1 and install[0][2] == public + "\n", "only the public key is sent"
    assert "PRIVATE KEY" not in "".join(c[2] or "" for c in ssh.calls)

    saved = ctx.servers.get(s.id)
    assert saved.auth_method is AuthMethod.KEY and saved.key_id == res.key.id
    assert saved.private_key_path == str(key_path)
    assert not ctx.credentials.has_password(s.id)
    assert ctx.keys.get(res.key.id).fingerprint.startswith("SHA256:")
    assert [st for st in steps if st[1] == "done"] == [("key", "done"), ("install", "done"), ("test", "done"),
                                                     ("switch", "done")]
    # an existing key is reusable for another server, and is recognised as already present
    other = _server(ctx, "db")
    ssh.installed.append(public)
    res2 = svc.run(other, res.key.id, remove_password=False)
    assert res2.already_installed and not res2.created_key and ctx.credentials.has_password(other.id)
    assert [k.id for k in svc.usable_keys()] == [res.key.id]


def test_server_unchanged_when_key_login_is_refused(ctx):
    s = _server(ctx)
    svc = KeyLoginService(FakeSSH(refuse_key=True), ctx.key_service, ctx.keys, ctx.servers, ctx.credentials)
    steps = []
    with pytest.raises(Exception) as exc:
        svc.run(s, None, remove_password=True, progress=lambda *a: steps.append(a[:2]))
    assert "settings were not changed" in getattr(exc.value, "user_message", str(exc.value))
    assert steps[-1] == ("test", "failed")
    saved = ctx.servers.get(s.id)
    assert saved.auth_method is AuthMethod.PASSWORD and ctx.credentials.has_password(s.id)


def test_dialog_uses_a_one_time_password_and_forgets_it(qtbot, ctx, monkeypatch):
    from app.ui.dialogs.key_login_dialog import KeyLoginDialog
    s = ctx.servers.create(Server(name="nopw", host="203.0.113.9", username="u", auth_method=AuthMethod.PASSWORD))
    ssh = FakeSSH()
    ctx.ssh = ssh
    dlg = KeyLoginDialog(ctx, s)
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg.password.isVisible() and not dlg.remove_pw.isVisible()
    dlg.start()
    assert dlg.error.isVisible() and not ssh.calls, "asks for the password first"

    seen = []
    real_run = ssh.run

    def run(server, command, **kw):
        if command == INSTALL_COMMAND:
            seen.append(ctx.credentials.has_password(server.id))
        return real_run(server, command, **kw)

    ssh.run = run
    dlg.password.setText("one-time")
    dlg.start()
    qtbot.waitUntil(lambda: dlg.result_info is not None, timeout=20000)
    assert seen == [True], "background SSH reads the password from Credential Manager during setup"
    assert not ctx.credentials.has_password(s.id), "…and it is deleted afterwards"
    assert ctx.servers.get(s.id).auth_method is AuthMethod.KEY
    assert dlg.btn_go.text() == "Done"
