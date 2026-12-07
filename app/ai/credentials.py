"""AI credential storage in Windows Credential Manager (via ``keyring``).

SQLite only stores a *reference* (``ai-provider:<uid>``); the secret lives in Credential Manager
under the service ``OpenSSHManager-AI``. Custom headers (which may carry tokens) are stored the same
way under ``ai-headers:<uid>``.

There is deliberately **no plaintext fallback**: if no secure keyring backend is available, saving
fails with a clear message.
"""
from __future__ import annotations

import json
import logging

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

from app.ai.errors import AIError, AIErrorKind
from app.ai.redaction import register_secret, unregister_secret

log = logging.getLogger(__name__)

AI_KEYRING_SERVICE = "OpenSSHManager-AI"
MAX_SECRET_LEN = 8192
_INSECURE_BACKENDS = ("keyring.backends.fail", "keyring.backends.null", "keyrings.alt", "keyring.backends.chainer")


class AICredentialManager:
    def __init__(self, service: str = AI_KEYRING_SERVICE):
        self.service = service

    # -- backend checks ---------------------------------------------------------------------------------
    @staticmethod
    def backend_name() -> str:
        kr = keyring.get_keyring()
        return f"{type(kr).__module__}.{type(kr).__name__}"

    def ensure_secure_backend(self) -> None:
        kr = keyring.get_keyring()
        module = type(kr).__module__
        if module.startswith(_INSECURE_BACKENDS) and not self._chainer_secure(kr):
            raise AIError("Windows Credential Manager is not available, so the API key cannot be stored "
                          "securely. It was not saved. (Keys are never written to a plain file.)",
                          AIErrorKind.CREDENTIAL)

    @staticmethod
    def _chainer_secure(kr) -> bool:
        backends = getattr(kr, "backends", None)
        return bool(backends) and all(not type(b).__module__.startswith(_INSECURE_BACKENDS) for b in backends)

    # -- API keys ----------------------------------------------------------------------------------------
    def save(self, ref: str, secret: str) -> None:
        """Save or replace (rotate) the secret for ``ref``."""
        if not secret:
            raise AIError("The API key is empty.", AIErrorKind.INVALID_CONFIG)
        if len(secret) > MAX_SECRET_LEN or any(c in secret for c in "\r\n\x00"):
            raise AIError("The API key contains invalid characters or is too long.", AIErrorKind.INVALID_CONFIG)
        self.ensure_secure_backend()
        try:
            old = keyring.get_password(self.service, ref)
            keyring.set_password(self.service, ref, secret)
        except KeyringError as e:
            raise AIError(f"Could not save the key to Windows Credential Manager: {type(e).__name__}",
                          AIErrorKind.CREDENTIAL) from None
        unregister_secret(old)
        register_secret(secret)
        log.info("Stored AI credential %s in the credential manager", ref)

    rotate = save
    update = save

    def get(self, ref: str) -> str | None:
        try:
            value = keyring.get_password(self.service, ref)
        except KeyringError as e:
            raise AIError(f"Could not read the key from Windows Credential Manager: {type(e).__name__}",
                          AIErrorKind.CREDENTIAL) from None
        register_secret(value)
        return value

    def exists(self, ref: str) -> bool:
        try:
            return bool(self.get(ref))
        except AIError:
            return False

    def delete(self, ref: str) -> None:
        try:
            old = keyring.get_password(self.service, ref)
            keyring.delete_password(self.service, ref)
            unregister_secret(old)
            log.info("Deleted AI credential %s", ref)
        except PasswordDeleteError:
            pass
        except KeyringError as e:
            log.warning("Could not delete AI credential %s: %s", ref, type(e).__name__)

    # -- custom headers (may contain tokens) ---------------------------------------------------------
    def save_headers(self, ref: str, headers: dict[str, str]) -> None:
        if not headers:
            self.delete(ref)
            return
        self.save(ref, json.dumps(headers, separators=(",", ":")))
        _register_sensitive(headers)

    def get_headers(self, ref: str) -> dict[str, str]:
        raw = self.get(ref)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError:
            return {}
        headers = {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        _register_sensitive(headers)
        return headers


_SENSITIVE_HEADER_WORDS = ("auth", "key", "token", "secret", "cookie", "signature", "session", "password")


def is_sensitive_header(name: str) -> bool:
    return any(w in name.lower() for w in _SENSITIVE_HEADER_WORDS)


def _register_sensitive(headers: dict[str, str]) -> None:
    for name, value in headers.items():
        if is_sensitive_header(name):
            register_secret(value.split(" ", 1)[-1] if value.lower().startswith(("bearer ", "basic ")) else value)
