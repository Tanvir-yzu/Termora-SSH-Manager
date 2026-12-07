"""Logging configuration with sensitive-data redaction.

Every record that passes through the root logger handlers is run through
``RedactingFilter`` so that passwords, passphrases and private key material
never reach log files even if a developer accidentally logs them.
"""
from __future__ import annotations

import logging
import logging.handlers
import re
from pathlib import Path

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)", re.S),
     "[REDACTED PRIVATE KEY]"),
    (re.compile(r"(?i)\b(password|passwd|passphrase|secret|token)(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)"),
     r"\1\2[REDACTED]"),
    # ssh-keygen -N <passphrase> / -P <old passphrase>
    (re.compile(r"(\s-[NP]\s+)(\"[^\"]*\"|'[^']*'|\S+)"), r"\1[REDACTED]"),
]


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    from app.ai.redaction import redact_secrets   # registered API keys + known key formats
    return redact_secrets(text)


class RedactingFormatter(logging.Formatter):
    """Redacts the *formatted* record, so tracebacks (exc_text) are covered too."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            return True
        red = redact(msg)
        if red != msg:
            record.msg = red
            record.args = None
        return True


_configured = False


def setup_logging(log_directory: Path, level: int = logging.INFO) -> None:
    global _configured
    if _configured:
        return
    _configured = True
    root = logging.getLogger()
    root.setLevel(level)
    fmt = RedactingFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    filt = RedactingFilter()

    fh = logging.handlers.RotatingFileHandler(
        log_directory / "termora.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(filt)
    root.addHandler(fh)

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.addFilter(filt)
    sh.setLevel(logging.WARNING)
    root.addHandler(sh)
