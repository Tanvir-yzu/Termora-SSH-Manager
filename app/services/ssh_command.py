"""Builds OpenSSH command lines. This is the single place where security-relevant
ssh options are decided, so it is heavily unit-tested.

Ordering note: ssh uses the *first* value it sees for an option, so the
application's security options are emitted before any user-supplied custom
options, which therefore cannot override them.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from app.core.errors import CredentialError, ValidationError
from app.core.openssh import OpenSSHInstallation, option_path
from app.models.models import AuthMethod, Server
from app.repositories.repositories import SettingsRepository
from app.security import askpass
from app.security.credentials import CredentialStore, server_key
from app.security.validation import (
    drop_legacy_send_env,
    parse_extra_options,
    validate_host,
    validate_port,
    validate_username,
)

log = logging.getLogger(__name__)
ALLOWED_STRICT_MODES = ("yes", "accept-new")
_warned_send_env: set = set()     # servers already warned about (once per server per run)


@dataclass
class SSHInvocation:
    args: list[str]
    env: dict[str, str] = field(default_factory=dict)
    uses_askpass: bool = False

    def display(self) -> str:
        """Human-readable command line (contains no secrets by construction)."""
        import subprocess
        return subprocess.list2cmdline(self.args)


class SSHCommandBuilder:
    def __init__(self, openssh: OpenSSHInstallation, settings: SettingsRepository,
                 credentials: CredentialStore):
        self.openssh = openssh
        self.settings = settings
        self.credentials = credentials

    # -- settings helpers ------------------------------------------------------
    def strict_mode(self) -> str:
        mode = str(self.settings.get("strict_host_key_checking") or "yes")
        return mode if mode in ALLOWED_STRICT_MODES else "yes"

    def known_hosts_file(self) -> str | None:
        custom = (self.settings.get("known_hosts_file") or "").strip()
        return custom or None

    # -- core option assembly ---------------------------------------------------
    def _options(self, server: Server, *, interactive: bool) -> tuple[list[str], dict[str, str], bool]:
        validate_host(server.host)
        validate_username(server.username)
        validate_port(server.port)
        opts: list[str] = []
        env: dict[str, str] = {}
        use_askpass = False

        def o(name: str, value: object) -> None:
            opts.extend(["-o", f"{name}={value}"])

        o("ConnectTimeout", max(1, int(server.connect_timeout or self.settings.get("default_connect_timeout"))))
        alive = int(server.keepalive_interval or self.settings.get("server_alive_interval") or 0)
        if alive > 0:
            o("ServerAliveInterval", alive)
            o("ServerAliveCountMax", 3)
        o("StrictHostKeyChecking", self.strict_mode())
        kh = self.known_hosts_file()
        if kh:
            try:
                o("UserKnownHostsFile", option_path(kh))
            except ValueError as e:
                raise ValidationError(f"Invalid known_hosts file setting: {e}") from None
        o("UpdateHostKeys", "no")

        method = AuthMethod(server.auth_method)
        if method is AuthMethod.KEY:
            key = (server.private_key_path or "").strip()
            if not key:
                raise ValidationError(f"Server '{server.name}' uses key authentication but no key is selected.")
            if not Path(key).is_file():
                raise ValidationError(f"Private key file not found: {key}")
            opts.extend(["-i", key])
            o("IdentitiesOnly", "yes")
            o("PreferredAuthentications", "publickey")
            o("PasswordAuthentication", "no")
        elif method is AuthMethod.AGENT:
            o("PreferredAuthentications", "publickey")
            o("PasswordAuthentication", "no")
        else:  # password
            has_saved = server.id is not None and self.credentials.has_password(server.id)
            o("PubkeyAuthentication", "no")
            if has_saved:
                # Only the client-generated "user@host's password:" prompt may reach the helper.
                o("PreferredAuthentications", "password")
                o("NumberOfPasswordPrompts", 1)
                env.update({
                    "SSH_ASKPASS": str(askpass.helper_command()),
                    "SSH_ASKPASS_REQUIRE": "force",
                    askpass.ENV_KEY: server_key(server.id),  # type: ignore[arg-type]
                    askpass.ENV_SERVICE: self.credentials.service,
                    askpass.ENV_EXPECT: f"{server.username}@{server.host}",
                })
                use_askpass = True
            elif interactive:
                o("PreferredAuthentications", "password,keyboard-interactive")
            else:
                raise CredentialError(
                    f"No password is saved for '{server.name}'. Edit the server and save its password "
                    "to use background operations (SFTP, monitoring, connection test).")

        if not interactive:
            o("BatchMode", "no" if use_askpass else "yes")

        extra, dropped = drop_legacy_send_env(server.extra_options)
        if dropped and (server.id or server.name) not in _warned_send_env:
            _warned_send_env.add(server.id or server.name)
            log.warning("Server '%s': ignoring its saved SendEnv option (it could leak Termora's environment). "
                        "Edit the server and use SetEnv with a fixed value instead.", server.name)
        for key, value in parse_extra_options(extra):
            o(key, value)
        return opts, env, use_askpass

    # -- public builders -------------------------------------------------------------
    def ssh_exec(self, server: Server, remote_command: str) -> SSHInvocation:
        opts, env, ap = self._options(server, interactive=False)
        args = [self.openssh.path("ssh"), *opts, "-T", "-p", str(server.port), "-l", server.username,
                server.host, remote_command]
        return SSHInvocation(args, env, ap)

    def ssh_tunnel(self, server: Server, spec: str, gateway: bool = False) -> SSHInvocation:
        """``ssh -N -L spec``: forwarding only, no remote command, fails fast if the port is taken."""
        opts, env, ap = self._options(server, interactive=False)
        extra = ["-o", "GatewayPorts=yes"] if gateway else []
        args = [self.openssh.path("ssh"), *opts, "-o", "ExitOnForwardFailure=yes", *extra, "-N", "-T",
                "-L", spec, "-p", str(server.port), "-l", server.username, server.host]
        return SSHInvocation(args, env, ap)

    def ssh_interactive(self, server: Server) -> SSHInvocation:
        opts, env, ap = self._options(server, interactive=True)
        args = [self.openssh.path("ssh"), *opts, "-tt", "-p", str(server.port), "-l", server.username,
                server.host]
        return SSHInvocation(args, env, ap)

    def sftp_batch(self, server: Server, batch_file: str) -> SSHInvocation:
        opts, env, ap = self._options(server, interactive=False)
        # sftp -b adds "-oBatchMode yes" itself; our BatchMode option comes first and wins.
        host = f"[{server.host}]" if ":" in server.host else server.host
        args = [self.openssh.path("sftp"), *opts, "-P", str(server.port), "-o", f"User={server.username}",
                "-b", batch_file, host]
        return SSHInvocation(args, env, ap)
