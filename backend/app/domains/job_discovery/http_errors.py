"""Redaction helpers for provider errors and scan diagnostics."""

from __future__ import annotations

import re

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)
_BEARER_RE = re.compile(
    r"(?i)\b(bearer|token|api[_-]?key)\s*[:=]?\s*[A-Za-z0-9._~+/=-]{8,}"
)
_IPV4_RE = re.compile(
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b"
)
_IPV6_RE = re.compile(
    r"\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b"
)
_LONG_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9])"
)


def redact_error_message(value: str | None, max_chars: int = 500) -> str | None:
    """Return a bounded, redacted message suitable for persistence/logging."""
    if not value:
        return None
    text = _CONTROL_RE.sub("", str(value))
    text = _URL_RE.sub("[url]", text)
    text = _EMAIL_RE.sub("[email]", text)
    text = _BEARER_RE.sub("[redacted]", text)
    text = _IPV4_RE.sub("[ip]", text)
    text = _IPV6_RE.sub("[ip]", text)
    text = _LONG_TOKEN_RE.sub("[redacted]", text)
    text = " ".join(text.split())
    return text[:max_chars] or None
