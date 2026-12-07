"""Domain exception hierarchy. UI code catches ``AppError`` and shows ``user_message``."""
from __future__ import annotations


class AppError(Exception):
    """Base class for expected, user-presentable errors."""

    def __init__(self, message: str, *, detail: str = ""):
        super().__init__(message)
        self.user_message = message
        self.detail = detail


class ValidationError(AppError):
    pass


class DatabaseError(AppError):
    pass


class OpenSSHNotFoundError(AppError):
    pass


class CredentialError(AppError):
    pass


class SSHError(AppError):
    """An SSH operation failed. ``kind`` classifies the failure."""

    UNKNOWN = "unknown"
    HOST_KEY_UNKNOWN = "host_key_unknown"
    HOST_KEY_CHANGED = "host_key_changed"
    AUTH = "auth"
    TIMEOUT = "timeout"
    REFUSED = "refused"
    DNS = "dns"
    UNREACHABLE = "unreachable"
    CANCELLED = "cancelled"
    REMOTE = "remote"

    def __init__(self, message: str, kind: str = UNKNOWN, *, detail: str = ""):
        super().__init__(message, detail=detail)
        self.kind = kind


class OperationCancelled(AppError):
    def __init__(self, message: str = "Operation cancelled"):
        super().__init__(message)
