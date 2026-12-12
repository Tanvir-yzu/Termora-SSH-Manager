"""Plugin Store errors. All derive from AppError so the UI shows ``user_message``."""
from __future__ import annotations

from app.core.errors import AppError


class StoreError(AppError):
    """Base class. ``kind`` lets the UI choose an icon / wording."""
    kind = "error"


class NetworkError(StoreError):
    kind = "offline"


class RateLimitedError(StoreError):
    kind = "rate_limited"

    def __init__(self, message: str, reset_at: float | None = None):
        super().__init__(message)
        self.reset_at = reset_at


class NotFoundError(StoreError):
    kind = "not_found"


class InvalidDataError(StoreError):
    kind = "invalid"


class IntegrityError(StoreError):
    """The download does not match what the registry promised (digest, name, size, manifest)."""
    kind = "integrity"


class UnsafeUrlError(StoreError):
    kind = "unsafe_url"


class TooLargeError(StoreError):
    kind = "too_large"


class CancelledError(StoreError):
    kind = "cancelled"


class IncompatibleError(StoreError):
    kind = "incompatible"


class BlockedError(StoreError):
    kind = "blocked"
