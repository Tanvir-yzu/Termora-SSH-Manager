"""Normalized AI errors. Adapters translate provider-specific failures into one of these kinds."""
from __future__ import annotations

from app.core.errors import AppError


class AIErrorKind:
    AUTH = "auth"
    PERMISSION = "permission"
    INVALID_MODEL = "invalid_model"
    INVALID_ENDPOINT = "invalid_endpoint"
    INVALID_REQUEST = "invalid_request"
    INVALID_CONFIG = "invalid_config"
    CREDENTIAL = "credential"
    TIMEOUT = "timeout"
    NETWORK = "network"
    RATE_LIMITED = "rate_limited"
    QUOTA = "quota"
    UNAVAILABLE = "unavailable"
    CANCELLED = "cancelled"
    NOT_SUPPORTED = "not_supported"
    UNKNOWN = "unknown"


# Status labels shown in the UI for connection tests.
STATUS_LABELS = {
    "connected": "Connected",
    AIErrorKind.AUTH: "Authentication Failed",
    AIErrorKind.PERMISSION: "Permission Denied",
    AIErrorKind.INVALID_MODEL: "Invalid Model",
    AIErrorKind.INVALID_ENDPOINT: "Invalid Endpoint",
    AIErrorKind.INVALID_REQUEST: "Invalid Request",
    AIErrorKind.INVALID_CONFIG: "Invalid Configuration",
    AIErrorKind.CREDENTIAL: "Credential Unavailable",
    AIErrorKind.TIMEOUT: "Timeout",
    AIErrorKind.NETWORK: "Network Error",
    AIErrorKind.RATE_LIMITED: "Rate Limited",
    AIErrorKind.QUOTA: "Quota Exceeded",
    AIErrorKind.UNAVAILABLE: "Provider Unavailable",
    AIErrorKind.CANCELLED: "Cancelled",
    AIErrorKind.NOT_SUPPORTED: "Not Supported",
    AIErrorKind.UNKNOWN: "Unknown Error",
}

# Temporary failures worth retrying. Authentication, permission, invalid model/request and quota
# errors are never retried: repeating them cannot succeed and may lock the account.
RETRYABLE = {AIErrorKind.TIMEOUT, AIErrorKind.NETWORK, AIErrorKind.RATE_LIMITED, AIErrorKind.UNAVAILABLE}

# Failures where switching to the configured fallback provider makes sense.
FALLBACK_ON = RETRYABLE | {AIErrorKind.QUOTA}


class AIError(AppError):
    """A failed AI operation. ``message`` must already be safe to show (no secrets)."""

    def __init__(self, message: str, kind: str = AIErrorKind.UNKNOWN, *, detail: str = "",
                 status: int | None = None, retry_after: float | None = None):
        from app.ai.redaction import redact_secrets
        super().__init__(redact_secrets(message), detail=redact_secrets(detail))
        self.kind = kind
        self.status = status
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.kind in RETRYABLE

    @property
    def label(self) -> str:
        return STATUS_LABELS.get(self.kind, STATUS_LABELS[AIErrorKind.UNKNOWN])
