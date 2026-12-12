from __future__ import annotations

import logging

import pytest

from app.core.errors import ValidationError
from app.core.logging_setup import RedactingFilter, redact
from app.security import askpass
from app.security.credentials import CredentialStore
from app.security.validation import (
    parse_extra_options,
    validate_host,
    validate_permissions,
    validate_port,
    validate_remote_path,
    validate_username,
)


@pytest.mark.parametrize("host", ["example.com", "10.0.0.1", "::1", "[fe80::1]", "my-host_01", "web.prod.local"])
def test_valid_hosts(host):
    assert validate_host(host)


@pytest.mark.parametrize("host", ["", "-oProxyCommand=calc", "a b", "host;rm", "x\"y", "a..b", "host&calc"])
def test_invalid_hosts(host):
    with pytest.raises(ValidationError):
        validate_host(host)


@pytest.mark.parametrize("user", ["root", "deploy.user", "DOMAIN\\admin", "a@b.com", "_svc"])
def test_valid_users(user):
    assert validate_username(user)


@pytest.mark.parametrize("user", ["", "-l", "a b", "a\"b", "a%PATH%", "x&y"])
def test_invalid_users(user):
    with pytest.raises(ValidationError):
        validate_username(user)


def test_ports():
    assert validate_port("2222") == 2222
    for bad in (0, 70000, "x"):
        with pytest.raises(ValidationError):
            validate_port(bad)


def test_extra_options_parsing():
    opts = parse_extra_options("# comment\nCompression=yes\nProxyJump bastion\n\n")
    assert opts == [("Compression", "yes"), ("ProxyJump", "bastion")]


@pytest.mark.parametrize("text", ["ProxyCommand=nc %h %p", "LocalCommand=calc", "StrictHostKeyChecking=no",
                                  "UserKnownHostsFile=/dev/null", "BatchMode=no", "bad key=1", "Compression="])
def test_extra_options_blocked(text):
    with pytest.raises(ValidationError):
        parse_extra_options(text)


def test_remote_path_and_permissions():
    assert validate_remote_path("/home/a b/c")
    with pytest.raises(ValidationError):
        validate_remote_path("/x\ny")
    assert validate_permissions("0755") == "0755"
    with pytest.raises(ValidationError):
        validate_permissions("999")


def test_redaction():
    assert "hunter2" not in redact("password=hunter2 user=bob")
    assert "s3cr3t" not in redact("ssh-keygen -t ed25519 -N s3cr3t -f k")
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----"
    assert "AAAA" not in redact(f"oops {key}")


def test_redacting_filter_on_records():
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "passphrase: %s", ("topsecret",), None)
    RedactingFilter().filter(rec)
    assert "topsecret" not in rec.getMessage()


def test_credential_store(memory_keyring):
    cs = CredentialStore("TestService")
    assert cs.get_password(1) is None
    cs.set_password(1, "pw")
    assert cs.has_password(1) and cs.get_password(1) == "pw"
    assert memory_keyring.store[("TestService", "server:1")] == "pw"
    cs.delete_password(1)
    cs.delete_password(1)  # idempotent
    assert not cs.has_password(1)


def test_askpass_answers_only_password_prompts(memory_keyring):
    memory_keyring.set_password("Svc", "server:7", "pw7")
    # M2: the target "user@host" must now be named; without it nothing is answered (see the test below).
    env = {askpass.ENV_KEY: "server:7", askpass.ENV_SERVICE: "Svc", askpass.ENV_EXPECT: "bob@host"}
    assert askpass.answer("bob@host's password: ", env) == "pw7"
    assert askpass.answer("Are you sure you want to continue connecting (yes/no/[fingerprint])?", env) is None
    assert askpass.answer("Enter passphrase for key 'C:/k':", env) is None
    assert askpass.answer("Verification code:", env) is None
    assert askpass.answer("password:", {askpass.ENV_KEY: "../../evil"}) is None


def test_askpass_helper_wrapper_created():
    p = askpass.helper_command()
    assert p.exists()
    assert "askpass.py" in p.read_text()


def test_askpass_answers_only_the_target_servers_prompt(memory_keyring):
    """M2: a ProxyJump host's (or any other) password prompt never receives the target's password."""
    memory_keyring.set_password("Svc", "server:7", "pw7")
    env = {askpass.ENV_KEY: "server:7", askpass.ENV_SERVICE: "Svc", askpass.ENV_EXPECT: "root@web.example.com"}
    assert askpass.answer("root@web.example.com's password: ", env) == "pw7"
    assert askpass.answer("ROOT@Web.Example.com's password:", env) == "pw7"
    for prompt in ("user@bastion's password:", "(user@bastion) Password:", "Enter your password",
                   "(root@web.example.com) Password:", "root@web.example.com's password: again",
                   "x root@web.example.com's password:"):
        assert askpass.answer(prompt, env) is None, prompt
    missing = {askpass.ENV_KEY: "server:7", askpass.ENV_SERVICE: "Svc"}
    assert askpass.answer("root@web.example.com's password: ", missing) is None
    assert askpass.answer("root@web.example.com's password: ", {**missing, askpass.ENV_EXPECT: ""}) is None



# ------------------------------------------------------------------------------- L1: option allowlist
@pytest.mark.parametrize("text", [
    "ForwardAgent=yes", "RemoteCommand=id", "PKCS11Provider=/tmp/x.so", "SecurityKeyProvider=x.dll",
    "ControlPath=/tmp/c", "ControlMaster=auto", "LocalForward=1:a:2", "DynamicForward=1080", "Tunnel=yes",
    "CertificateFile=/tmp/c", "RevokedHostKeys=/tmp/r", "VerifyHostKeyDNS=yes", "AddKeysToAgent=yes",
    "IdentityAgent=/tmp/a", "StrictHostKeyChecking=accept-new", "CanonicalizeHostname=always",
])
def test_options_outside_the_allowlist_are_refused(text):
    with pytest.raises(ValidationError, match="not supported|not allowed|managed|Use the|Configure"):
        parse_extra_options(text)


def test_allowlisted_options_are_accepted_with_canonical_names():
    text = "\n".join(["compression yes", "Ciphers=aes256-gcm@openssh.com", "MACs=hmac-sha2-256",
                      "KexAlgorithms=curve25519-sha256", "HostKeyAlgorithms=ssh-ed25519",
                      "PubkeyAcceptedAlgorithms=ssh-ed25519", "ServerAliveInterval=30", "ServerAliveCountMax=3",
                      "ConnectTimeout=5", "TCPKeepAlive=yes", "ProxyJump=bastion", "SetEnv=LANG=C",
                      "LogLevel=ERROR", "AddressFamily=inet", "IPQoS=lowdelay"])
    # SendEnv was removed from the allowlist on purpose (it can leak Termora's environment), so 15, not 16.
    keys = [k for k, _v in parse_extra_options(text)]
    assert keys[0] == "Compression" and "IPQoS" in keys and len(keys) == 15


@pytest.mark.parametrize("value", ["bastion", "admin@bastion", "admin@bastion:2222", "a@j1,b@j2:22",
                                   "[2001:db8::1]:2200", "user@[::1]", "10.0.0.5", "none"])
def test_proxy_jump_accepts_user_host_port_lists(value):
    assert parse_extra_options(f"ProxyJump={value}") == [("ProxyJump", value)]


@pytest.mark.parametrize("value", ["-oProxyCommand=calc", "bastion,-x", "-user@host", "user@-host",
                                   "ssh://user@host", "host:99999", "host:abc", "bad host", "a@,b",
                                   "[::1", "[::1]x"])
def test_proxy_jump_rejects_bad_values(value):
    with pytest.raises(ValidationError):
        parse_extra_options(f"ProxyJump={value}")


def test_restore_refuses_a_backup_with_unsafe_server_rows(tmp_path):
    import sqlite3

    from app.core.errors import DatabaseError
    from app.database.db import Database
    good = Database(tmp_path / "good.db")
    good.execute("INSERT INTO servers (name, host, port, username, auth_method, extra_options, created_at, updated_at)"
                 " VALUES ('web', 'web.example.com', 22, 'root', 'agent', 'Compression=yes', '', '')")
    good.close()
    bad_path = tmp_path / "bad.db"
    import shutil
    shutil.copy(tmp_path / "good.db", bad_path)
    conn = sqlite3.connect(bad_path)
    conn.execute("INSERT INTO servers (name, host, port, username, auth_method, extra_options, created_at, updated_at)"
                 " VALUES ('evil', 'x.example.com', 22, 'root', 'agent', 'ProxyCommand=calc.exe', '', '')")
    conn.execute("INSERT INTO servers (name, host, port, username, auth_method, extra_options, created_at, updated_at)"
                 " VALUES ('evil2', '-oProxyCommand=calc', 22, 'root', 'agent', '', '', '')")
    conn.commit()
    conn.close()
    live = Database(tmp_path / "live.db")
    try:
        with pytest.raises(DatabaseError, match="evil.*evil2"):
            live.restore(bad_path)
        assert live.query("SELECT COUNT(*) AS n FROM servers")[0]["n"] == 0, "nothing was restored"
        live.restore(tmp_path / "good.db")
        assert [r["name"] for r in live.query("SELECT name FROM servers")] == ["web"]
    finally:
        live.close()


# ------------------------------------------------------------------------ L8: no plaintext password storage
def test_server_password_refused_on_an_insecure_keyring():
    import keyring
    from keyring.backends.null import Keyring as NullKeyring

    from app.core.errors import CredentialError
    previous = keyring.get_keyring()
    keyring.set_keyring(NullKeyring())
    try:
        with pytest.raises(CredentialError, match="not saved"):
            CredentialStore("L8Test").set_password(1, "pw")
    finally:
        keyring.set_keyring(previous)


def test_keyring_is_secure_matches_the_ai_rule(memory_keyring):
    from keyring.backends.chainer import ChainerBackend
    from keyring.backends.null import Keyring as NullKeyring

    from app.security.credentials import keyring_is_secure
    assert keyring_is_secure(memory_keyring)
    assert not keyring_is_secure(NullKeyring())

    class Chain(ChainerBackend):
        def __init__(self, backends):
            self._b = backends

        @property
        def backends(self):
            return self._b
    Chain.__module__ = "keyring.backends.chainer"          # behave like the real chainer for the check
    assert keyring_is_secure(Chain([memory_keyring]))
    assert not keyring_is_secure(Chain([memory_keyring, NullKeyring()]))
    assert not keyring_is_secure(Chain([]))
    CredentialStore("L8Ok").set_password(2, "pw")          # the test keyring counts as secure
    assert CredentialStore("L8Ok").get_password(2) == "pw"


# ------------------------------------------------------------------------ L1 follow-up: SendEnv / SetEnv
@pytest.mark.parametrize("text", ["SendEnv *", "SendEnv=*TOKEN*", "sendenv LC_*", "SENDENV=OSM_ASKPASS_*"])
def test_send_env_is_refused_with_a_clear_message(text):
    with pytest.raises(ValidationError, match="SendEnv can leak Termora's environment; use SetEnv"):
        parse_extra_options(text)


@pytest.mark.parametrize("value", ["TOKEN=$OPENAI_API_KEY", "X=${HOME}", "X=`id`", "X=$(id)"])
def test_set_env_refuses_references(value):
    with pytest.raises(ValidationError, match="SetEnv needs a fixed value"):
        parse_extra_options(f"SetEnv={value}")


def test_set_env_fixed_value_is_kept():
    assert parse_extra_options("SetEnv=LANG=C.UTF-8") == [("SetEnv", "LANG=C.UTF-8")]


def test_restore_refuses_a_backup_with_send_env(tmp_path):
    import shutil
    import sqlite3

    from app.core.errors import DatabaseError
    from app.database.db import Database
    Database(tmp_path / "base.db").close()
    bad_path = tmp_path / "bad.db"
    shutil.copy(tmp_path / "base.db", bad_path)
    conn = sqlite3.connect(bad_path)
    conn.execute("INSERT INTO servers (name, host, port, username, auth_method, extra_options, created_at, updated_at)"
                 " VALUES ('leaky', 'x.example.com', 22, 'root', 'agent', 'SendEnv *', '', '')")
    conn.commit()
    conn.close()
    live = Database(tmp_path / "live.db")
    try:
        with pytest.raises(DatabaseError, match="leaky"):
            live.restore(bad_path)
        assert live.query("SELECT COUNT(*) AS n FROM servers")[0]["n"] == 0
    finally:
        live.close()
