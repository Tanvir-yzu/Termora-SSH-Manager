from __future__ import annotations

from pathlib import Path

import pytest

from app.core.errors import CredentialError, SSHError, ValidationError
from app.core.openssh import EXE_SUFFIX, OpenSSHInstallation, candidate_dirs, detect
from app.models.models import AuthMethod
from app.security.credentials import CredentialStore
from app.services.ssh_command import SSHCommandBuilder
from app.services.ssh_service import classify_error


@pytest.fixture
def fake_openssh(tmp_path):
    tools = {t: tmp_path / f"{t}{EXE_SUFFIX}" for t in ("ssh", "sftp", "ssh-keygen", "ssh-add", "ssh-keyscan", "scp")}
    for p in tools.values():
        p.write_text("")
        p.chmod(0o755)
    return OpenSSHInstallation(directory=tmp_path, tools=tools, version="OpenSSH_test")


@pytest.fixture
def builder(fake_openssh, settings, memory_keyring):
    return SSHCommandBuilder(fake_openssh, settings, CredentialStore("BuilderTest"))


def _opt(args, name):
    return [a.split("=", 1)[1] for a in args if a.startswith(name + "=")]


def test_agent_exec_command(builder, make_server):
    s = make_server(host="10.1.1.1", port=2200, username="ops", auth_method=AuthMethod.AGENT)
    inv = builder.ssh_exec(s, "uptime")
    a = inv.args
    assert a[0].endswith(f"ssh{EXE_SUFFIX}")
    assert a[-2:] == ["10.1.1.1", "uptime"]
    assert a[a.index("-p") + 1] == "2200" and a[a.index("-l") + 1] == "ops"
    assert _opt(a, "StrictHostKeyChecking") == ["yes"]
    assert _opt(a, "BatchMode") == ["yes"]
    assert _opt(a, "PasswordAuthentication") == ["no"]
    assert "-T" in a and not inv.uses_askpass
    assert "SSH_ASKPASS" not in inv.env


def test_key_auth_requires_existing_key(builder, make_server, tmp_path):
    with pytest.raises(ValidationError):
        builder.ssh_exec(make_server(auth_method=AuthMethod.KEY, private_key_path=""), "x")
    with pytest.raises(ValidationError):
        builder.ssh_exec(make_server(auth_method=AuthMethod.KEY, private_key_path=str(tmp_path / "nope")), "x")
    key = tmp_path / "id_test"
    key.write_text("k")
    a = builder.ssh_exec(make_server(auth_method=AuthMethod.KEY, private_key_path=str(key)), "x").args
    assert a[a.index("-i") + 1] == str(key)
    assert _opt(a, "IdentitiesOnly") == ["yes"]


def test_password_auth_uses_askpass_only_with_saved_password(builder, make_server):
    s = make_server(auth_method=AuthMethod.PASSWORD, id=42)
    with pytest.raises(CredentialError):
        builder.ssh_exec(s, "x")
    inter = builder.ssh_interactive(s)
    assert not inter.uses_askpass and _opt(inter.args, "PreferredAuthentications") == ["password,keyboard-interactive"]
    builder.credentials.set_password(42, "pw")
    inv = builder.ssh_exec(s, "x")
    assert inv.uses_askpass
    assert inv.env["SSH_ASKPASS_REQUIRE"] == "force" and inv.env["OSM_ASKPASS_KEY"] == "server:42"
    assert inv.env["OSM_ASKPASS_SERVICE"] == "BuilderTest"
    assert inv.env["OSM_ASKPASS_EXPECT"] == f"{s.username}@{s.host}"
    assert _opt(inv.args, "PreferredAuthentications") == ["password"]
    assert _opt(inv.args, "BatchMode") == ["no"]
    assert "pw" not in " ".join(inv.args) and "pw" not in inv.env.values()


def test_security_options_precede_custom_options(builder, make_server):
    # L1: StrictHostKeyChecking is no longer an allowed custom option at all (see test below); the ordering
    # guarantee is still checked with an allowed option that Termora also sets itself.
    s = make_server(extra_options="ConnectTimeout=99\nCompression=yes")
    a = builder.ssh_exec(s, "x").args
    ct = [i for i, v in enumerate(a) if v.startswith("ConnectTimeout=")]
    assert a[ct[0]] == "ConnectTimeout=10"  # first one wins in OpenSSH
    shk = [v for v in a if v.startswith("StrictHostKeyChecking=")]
    assert shk[0] == "StrictHostKeyChecking=yes"
    assert "Compression=yes" in a


def test_custom_strict_host_key_checking_is_refused(builder, make_server):
    with pytest.raises(ValidationError):
        builder.ssh_exec(make_server(extra_options="StrictHostKeyChecking=accept-new"), "x")


def test_strict_mode_setting_and_known_hosts(builder, settings, make_server):
    settings.set("strict_host_key_checking", "no")  # invalid -> falls back to yes
    assert builder.strict_mode() == "yes"
    settings.set("strict_host_key_checking", "accept-new")
    settings.set("known_hosts_file", "C:/kh/known_hosts")
    a = builder.ssh_exec(make_server(), "x").args
    assert _opt(a, "StrictHostKeyChecking") == ["accept-new"]
    assert _opt(a, "UserKnownHostsFile") == ['"C:/kh/known_hosts"']
    # quoted, so a path with spaces stays one file instead of ssh's space-separated list
    settings.set("known_hosts_file", "C:/Users/John Smith/.ssh/known_hosts")
    a = builder.ssh_exec(make_server(), "x").args
    assert _opt(a, "UserKnownHostsFile") == ['"C:/Users/John Smith/.ssh/known_hosts"']
    settings.set("known_hosts_file", 'C:/bad"name/known_hosts')
    with pytest.raises(ValidationError):
        builder.ssh_exec(make_server(), "x")


def test_interactive_and_sftp(builder, make_server):
    s = make_server(host="::1", port=2022)
    i = builder.ssh_interactive(s).args
    assert "-tt" in i and _opt(i, "BatchMode") == []
    sf = builder.sftp_batch(s, "C:/tmp/b.batch").args
    assert sf[0].endswith(f"sftp{EXE_SUFFIX}") and sf[-1] == "[::1]"
    assert sf[sf.index("-P") + 1] == "2022" and sf[sf.index("-b") + 1] == "C:/tmp/b.batch"
    assert sf.index("BatchMode=yes") < sf.index("-b")


def test_rejects_injection(builder, make_server):
    with pytest.raises(ValidationError):
        builder.ssh_exec(make_server(host="-oProxyCommand=calc"), "x")
    with pytest.raises(ValidationError):
        builder.ssh_exec(make_server(extra_options="ProxyCommand calc.exe"), "x")


@pytest.mark.parametrize("stderr,kind", [
    ("@@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@@\nHost key verification failed.", SSHError.HOST_KEY_CHANGED),
    ("No ED25519 host key is known for [x]:22 and you have requested strict checking.\nHost key verification failed.", SSHError.HOST_KEY_UNKNOWN),
    ("bob@h: Permission denied (publickey).", SSHError.AUTH),
    ("ssh: connect to host 1.2.3.4 port 22: Connection timed out", SSHError.TIMEOUT),
    ("ssh: connect to host x port 22: Connection refused", SSHError.REFUSED),
    ("ssh: Could not resolve hostname nope: No such host is known.", SSHError.DNS),
    ("bash: foo: command not found", SSHError.REMOTE),
])
def test_classify_error(stderr, kind):
    rc = 1 if kind == SSHError.REMOTE else 255
    assert classify_error(stderr, rc).kind == kind


def test_classify_timeout_flag():
    assert classify_error("", -1, timed_out=True).kind == SSHError.TIMEOUT


def test_openssh_detection_custom_dir(fake_openssh):
    inst = detect(str(fake_openssh.directory), probe_version=False)
    assert inst.directory == fake_openssh.directory
    assert inst.available
    assert candidate_dirs("D:/x")[0] == Path("D:/x")


def test_openssh_missing_tool_message():
    inst = OpenSSHInstallation()
    assert not inst.available
    with pytest.raises(Exception, match=f"'ssh{EXE_SUFFIX}'"):
        inst.path("ssh")


def test_real_openssh_detected(openssh):
    assert openssh.version.startswith("OpenSSH")
    assert Path(openssh.path("ssh")).is_file()


def test_saved_send_env_is_dropped_with_one_warning(builder, make_server, caplog):
    """L1 follow-up: a row saved before SendEnv was refused keeps working, but SendEnv is never passed."""
    import logging
    s = make_server(extra_options="SendEnv *\nCompression=yes\nsendenv=*TOKEN*")
    with caplog.at_level(logging.WARNING, logger="app.services.ssh_command"):
        a1 = builder.ssh_exec(s, "x").args
        a2 = builder.ssh_exec(s, "x").args
    for a in (a1, a2):
        assert not any(v.lower().startswith("sendenv") for v in a)
        assert "Compression=yes" in a
    warnings = [r for r in caplog.records if "SendEnv" in r.getMessage()]
    assert len(warnings) == 1 and s.name in warnings[0].getMessage()
