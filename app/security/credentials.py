"""Password storage in Windows Credential Manager via ``keyring``.

Passwords never touch SQLite, config files or logs. The OpenSSH askpass helper
retrieves the password directly from the credential store at the moment ssh
asks for it, so the secret is never placed in a command line or environment.
"""
from __future__ import annotations

import logging

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from app.core.errors import CredentialError
from config import KEYRING_SERVICE

log = logging.getLogger(__name__)


def server_key(server_id: int) -> str:
    return f"server:{int(server_id)}"


# keyring backends that store secrets in plain files, in memory only, or nowhere at all.
INSECURE_BACKENDS = ("keyring.backends.fail", "keyring.backends.null", "keyrings.alt", "keyring.backends.chainer")


def keyring_is_secure(kr=None) -> bool:
    """False for plaintext / null / failing keyring backends (a chainer counts only if every backend is secure)."""
    kr = kr or keyring.get_keyring()
    if not type(kr).__module__.startswith(INSECURE_BACKENDS):
        return True
    backends = getattr(kr, "backends", None)
    return bool(backends) and all(not type(b).__module__.startswith(INSECURE_BACKENDS) for b in backends)


class CredentialStore:
    def __init__(self, service: str = KEYRING_SERVICE):
        self.service = service

    def set_password(self, server_id: int, password: str) -> None:
        if not password:
            raise CredentialError("Password is empty.")
        if not keyring_is_secure():
            raise CredentialError("No secure credential store is available (for example Windows Credential "
                                  "Manager or the Secret Service on Linux), so the password was not saved. "
                                  "Passwords are never written to a plain file. Use an SSH key instead.")
        try:
            keyring.set_password(self.service, server_key(server_id), password)
        except KeyringError as e:
            raise CredentialError(f"Could not save password to Windows Credential Manager: {e}") from e
        log.info("Stored password for server %s in credential manager", server_id)

    def get_password(self, server_id: int) -> str | None:
        try:
            return keyring.get_password(self.service, server_key(server_id))
        except KeyringError as e:
            log.warning("Credential manager read failed: %s", e)
            return None

    def has_password(self, server_id: int) -> bool:
        return bool(self.get_password(server_id))

    def delete_password(self, server_id: int) -> None:
        try:
            keyring.delete_password(self.service, server_key(server_id))
        except PasswordDeleteError:
            pass
        except KeyringError as e:
            log.warning("Credential manager delete failed: %s", e)
