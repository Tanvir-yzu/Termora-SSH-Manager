from __future__ import annotations

import logging

import pytest

from app.core.errors import ValidationError
from app.core.logging_setup import RedactingFilter, redact
from app.security import askpass
from app.security.credentials import CredentialStore
from app.security.validation import (parse_extra_options, validate_host, validate_permissions,
                                     validate_port, validate_remote_path, validate_username)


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
