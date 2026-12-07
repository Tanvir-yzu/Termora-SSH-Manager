"""Centralized secret redaction for AI credentials.

Every API key or secret header value loaded from the credential store is registered here, and the
application's log redaction (``app.core.logging_setup.redact``) consults this registry, so a key
can never appear in a log line, traceback, error message or UI notification — even if a provider
echoes it back. Well-known key formats are masked by pattern as a second line of defence.
"""
from __future__ import annotations

import re
import threading

_lock = threading.Lock()
_secrets: set[str] = set()

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)\b(authorization|proxy-authorization)(\s*[:=]\s*)(bearer|basic)?\s*[^\s,;\"']+"),
     r"\1\2[REDACTED]"),
    (re.compile(r"(?i)\b(x-api-key|x-goog-api-key|api[-_]?key|apikey|access[-_]?token)(\"?\s*[:=]\s*\"?)[^\s,;\"'&]+"),
     r"\1\2[REDACTED]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-(?:ant-|proj-|or-v1-)?[A-Za-z0-9_-]{16,}"), "sk-[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "AIza[REDACTED]"),
    (re.compile(r"([?&](?:key|api_key|token)=)[^&\s]+"), r"\1[REDACTED]"),
]

MIN_SECRET_LEN = 6   # shorter values would mask ordinary words


def register_secret(value: str | None) -> None:
    if value and len(value) >= MIN_SECRET_LEN:
        with _lock:
            _secrets.add(value)


def unregister_secret(value: str | None) -> None:
    if value:
        with _lock:
            _secrets.discard(value)


def redact_secrets(text: str) -> str:
    if not text:
        return text
    with _lock:
        known = sorted(_secrets, key=len, reverse=True)
    for s in known:
        if s in text:
            text = text.replace(s, "[REDACTED]")
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


def mask_key(value: str | None) -> str:
    """Display form of a saved key: never the whole value (e.g. ``••••••••3f9a``)."""
    if not value:
        return ""
    tail = value[-4:] if len(value) >= 12 else ""
    return "••••••••" + tail
