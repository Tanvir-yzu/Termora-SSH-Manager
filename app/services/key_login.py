"""One-click SSH key login: create (or pick) a key, install it on a server, verify, switch the server to it.

Steps, each reported through ``progress(step, state, message)``:

1. ``key``     – generate a new Ed25519 key in ~/.ssh (owner-only permissions), or use a chosen key.
2. ``install`` – sign in once with the server's *current* login (saved password, agent or key) and append
   the public key to ``~/.ssh/authorized_keys`` if it is not already there. The remote script is a constant;
   the public key travels on stdin and is validated on both sides, so nothing is interpolated into a
   command line.
3. ``test``    – connect with that key only (``IdentitiesOnly``, ``PasswordAuthentication=no``).
4. ``switch``  – save the server as key login; optionally delete the saved password.

The server record is changed only after the key login has been proven to work. Private key contents are
never read or sent: only the ``.pub`` line is.
"""
from __future__ import annotations

import getpass
import logging
import re
import socket
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from app.core.errors import AppError, SSHError, ValidationError
from app.models.models import AuthMethod, Server, SSHKey

log = logging.getLogger(__name__)

STEPS = ("key", "install", "test", "switch")

# Reads one public-key line from stdin, re-validates it, and appends it once. POSIX sh only.
INSTALL_COMMAND = (
    "sh -c '"
    "umask 077; "
    "k=$(head -n 1 | tr -d \"\\r\"); "
    "case \"$k\" in ssh-*|ecdsa-*|sk-*) ;; *) echo TERMORA_BADKEY; exit 3;; esac; "
    "d=\"$HOME/.ssh\"; f=\"$d/authorized_keys\"; "
    "mkdir -p \"$d\" && chmod 700 \"$d\" && touch \"$f\" && chmod 600 \"$f\" || exit 4; "
    "if grep -qxF -- \"$k\" \"$f\"; then echo TERMORA_PRESENT; else "
    "if [ -s \"$f\" ] && [ -n \"$(tail -c 1 \"$f\")\" ]; then echo >> \"$f\"; fi; "
    "printf \"%s\\n\" \"$k\" >> \"$f\" && echo TERMORA_ADDED; fi; "
    "command -v restorecon >/dev/null 2>&1 && restorecon -R \"$d\" >/dev/null 2>&1; "
    "exit 0'"
)
TEST_MARKER = "TERMORA_KEY_LOGIN_OK"

_PUBLIC_KEY_RE = re.compile(r"^(ssh-[a-z0-9-]+|ecdsa-sha2-[a-z0-9-]+|sk-[a-z0-9@.-]+) [A-Za-z0-9+/=]{16,}( [^\r\n]*)?$")


def validate_public_key(text: str) -> str:
    line = text.strip()
    if "\n" in line or "\r" in line or "PRIVATE KEY" in line or not _PUBLIC_KEY_RE.match(line):
        raise ValidationError("The selected key's .pub file is not a valid OpenSSH public key.")
    return line


def key_file_name(server: Server, existing: Callable[[str], bool]) -> str:
    """``termora_<server>_ed25519`` (unique, safe characters only)."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", server.name or server.host).strip("_").lower()[:32] or "server"
    base = f"termora_{slug}_ed25519"
    name, n = base, 2
    while existing(name):
        name, n = f"{base}_{n}", n + 1
    return name


@dataclass
class KeyLoginResult:
    server: Server
    key: SSHKey
    created_key: bool
    already_installed: bool
    password_removed: bool


class KeyLoginService:
    def __init__(self, ssh, key_service, keys_repo, servers_repo, credentials):
        self.ssh = ssh
        self.key_service = key_service
        self.keys = keys_repo
        self.servers = servers_repo
        self.credentials = credentials

    def usable_keys(self) -> list[SSHKey]:
        """Registered keys that can sign in unattended (have a .pub file and no passphrase)."""
        out = []
        for k in self.keys.list():
            pub = Path(k.public_key_path or k.private_key_path + ".pub")
            if not k.has_passphrase and pub.is_file() and Path(k.private_key_path).is_file():
                out.append(k)
        return out

    def run(self, server: Server, key_id: int | None, remove_password: bool,
            progress: Callable[[str, str, str], None] = lambda *_: None) -> KeyLoginResult:
        step = "key"
        try:
            # 1. key
            progress(step, "running", "Creating a new Ed25519 key…" if key_id is None else "Checking the key…")
            created = key_id is None
            key = self._new_key(server) if created else self.keys.get(key_id)
            if key is None:
                raise ValidationError("The selected key no longer exists.")
            public = validate_public_key(self.key_service.read_public_key(key))
            progress(step, "done", f"{'Created' if created else 'Using'} {key.name} ({key.fingerprint})")

            # 2. install with the current login
            step = "install"
            progress(step, "running", f"Signing in to {server.target} and adding the public key…")
            r = self.ssh.run(server, INSTALL_COMMAND, timeout=server.connect_timeout + 30, input_text=public + "\n")
            if "TERMORA_BADKEY" in r.stdout:
                raise AppError("The server rejected the public key text.")
            present = "TERMORA_PRESENT" in r.stdout
            if not present and "TERMORA_ADDED" not in r.stdout:
                raise AppError("The server did not confirm that the key was added. It may not be a Linux/Unix "
                               "server with a POSIX shell.", detail=(r.stdout + r.stderr)[-800:])
            progress(step, "done", "The key was already on the server." if present
                     else "Added to ~/.ssh/authorized_keys.")

            # 3. prove that key login works before changing anything
            step = "test"
            progress(step, "running", "Signing in with the key only…")
            keyed = replace(server, auth_method=AuthMethod.KEY, key_id=key.id, private_key_path=key.private_key_path)
            try:
                t = self.ssh.run(keyed, f"echo {TEST_MARKER}", timeout=server.connect_timeout + 20)
            except SSHError as e:
                raise AppError("The key was added, but the server still refuses it. Public-key login may be "
                               "disabled in sshd_config, or the home folder permissions are too open. "
                               "Your server settings were not changed.", detail=e.user_message) from e
            if TEST_MARKER not in t.stdout:
                raise AppError("Key login connected but the remote shell did not answer as expected. "
                               "Your server settings were not changed.")
            progress(step, "done", "Key login works.")

            # 4. switch
            step = "switch"
            progress(step, "running", "Saving the server…")
            had_password = keyed.id is not None and self.credentials.has_password(keyed.id)
            saved = self.servers.update(keyed)
            removed = False
            if remove_password and had_password:
                self.credentials.delete_password(keyed.id)
                removed = True
            progress(step, "done", "Server now signs in with the key" + ("; saved password removed." if removed
                                                                          else "."))
            log.info("Key login set up for server %s with key %s", server.id, key.fingerprint)
            return KeyLoginResult(saved, key, created, present, removed)
        except Exception as e:
            progress(step, "failed", getattr(e, "user_message", None) or str(e))
            raise

    def _new_key(self, server: Server) -> SSHKey:
        d = self.key_service.keys_dir

        def taken(n: str) -> bool:
            return (d / n).exists() or (d / (n + ".pub")).exists()

        name = key_file_name(server, taken)
        comment = f"{_safe(getpass.getuser())}@{_safe(socket.gethostname())} termora {_safe(server.target)}"
        path = self.key_service.generate("ed25519", name, comment[:200])
        existing = self.keys.get_by_path(str(path))
        return existing or self.keys.create(self.key_service.build_model(path, name))


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9@._:-]", "_", text)
