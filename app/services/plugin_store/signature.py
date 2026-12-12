"""ed25519 signature of the registry catalog (``index.json.sig`` next to ``index.json``).

The signature file holds the base64 ed25519 signature of the exact ``index.json`` bytes. It is checked
against ``registry_config.CATALOG_SIGNING_PUBLIC_KEY`` (base64, 32 bytes).

Status of this feature
----------------------
* No public key is configured yet, so every catalog is reported as ``UNCHECKED`` (the same trust as
  before: HTTPS from the allow-listed GitHub hosts, plus the per-package SHA-256 pins).
* Python's standard library has no ed25519. The actual check is stubbed in :func:`ed25519_verify`
  (``TODO(L9-ED25519-VERIFIER)``) until a vetted dependency is approved. The stub never reports a valid
  signature: once a public key is configured, a catalog whose signature cannot be verified is REFUSED
  (``UNAVAILABLE``), as is one with a missing or invalid signature.
"""
from __future__ import annotations

import base64
import binascii
from enum import Enum

SIGNATURE_SUFFIX = ".sig"
MAX_SIGNATURE_BYTES = 4096


class SignatureStatus(str, Enum):
    VALID = "valid"              # verified with the configured public key
    UNCHECKED = "unchecked"      # no public key configured: signatures are not checked yet
    MISSING = "missing"          # a key is configured but the registry has no signature file
    INVALID = "invalid"          # malformed or wrong signature
    UNAVAILABLE = "unavailable"  # a key is configured but this build cannot verify ed25519

    @property
    def accepted(self) -> bool:
        return self in (SignatureStatus.VALID, SignatureStatus.UNCHECKED)

    @property
    def message(self) -> str:
        return {
            SignatureStatus.VALID: "The catalog signature is valid.",
            SignatureStatus.UNCHECKED: "Catalog signatures are not checked yet (no signing key configured).",
            SignatureStatus.MISSING: "The registry catalog is not signed, but a signature is required.",
            SignatureStatus.INVALID: "The registry catalog signature is invalid; the catalog was not used.",
            SignatureStatus.UNAVAILABLE: "This version of Termora cannot verify catalog signatures; the catalog "
                                         "was not used.",
        }[self]


class SignatureUnavailable(Exception):
    """ed25519 verification is not available in this build."""


def ed25519_verify(public_key: bytes, signature: bytes, data: bytes) -> bool:
    """True if ``signature`` is a valid ed25519 signature of ``data`` by ``public_key``.

    TODO(L9-ED25519-VERIFIER): implement with a vetted library once its dependency is approved, e.g.
    ``cryptography.hazmat.primitives.asymmetric.ed25519.Ed25519PublicKey.from_public_bytes(public_key)
    .verify(signature, data)`` (raises InvalidSignature). Until then this refuses to answer instead of
    pretending the signature is valid.
    """
    raise SignatureUnavailable("ed25519 verification is not implemented (TODO(L9-ED25519-VERIFIER)).")


def _b64(text: str | bytes, size: int) -> bytes | None:
    try:
        raw = base64.b64decode(text.strip() if isinstance(text, (str, bytes)) else b"", validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == size else None


def check_catalog_signature(data: bytes, signature: bytes | None, public_key_b64: str) -> SignatureStatus:
    """Status of ``signature`` (the raw ``.sig`` file, or None if it could not be fetched) for ``data``."""
    if not public_key_b64:
        return SignatureStatus.UNCHECKED
    key = _b64(public_key_b64, 32)
    if key is None:
        return SignatureStatus.INVALID               # misconfigured key: never accept
    if signature is None:
        return SignatureStatus.MISSING
    if len(signature) > MAX_SIGNATURE_BYTES:
        return SignatureStatus.INVALID
    sig = _b64(signature, 64)
    if sig is None:
        return SignatureStatus.INVALID
    try:
        return SignatureStatus.VALID if ed25519_verify(key, sig, data) else SignatureStatus.INVALID
    except SignatureUnavailable:
        return SignatureStatus.UNAVAILABLE
