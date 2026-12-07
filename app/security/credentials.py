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


class CredentialStore:
    def __init__(self, service: str = KEYRING_SERVICE):
        self.service = service

    def set_password(self, server_id: int, password: str) -> None:
        if not password:
            raise CredentialError("Password is empty.")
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
