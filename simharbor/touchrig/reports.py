"""Sanitized reporting, recursive redaction, JUnit XML, and event logging."""

from __future__ import annotations

import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Mapping, Sequence

EXIT_CODE_TYPES: dict[int, str] = {
    0: "passed",
    1: "assertion",
    2: "config",
    3: "capability",
    4: "execution",
    5: "cancelled",
}

_SENSITIVE_KEY_RE = re.compile(
    r"(?i)^(?:.*[_-])?(?:password|passwd|pwd|secret|token|api[_-]?key|"
    r"authorization|auth[_-]?header|credential|private[_-]?key|cookie|"
    r"(?:login|auth|verification|scan|one[_-]?time)[_-]?code|otp|"
    r"session[_-]?key|access[_-]?key)(?:[_-].*)?$"
)

_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # PEM private keys
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?"
            r"-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED_KEY]",
    ),
    # Authorization headers (Bearer/Basic/Token/Digest or raw value)
    (
        re.compile(
            r"(?i)(\bauthorization\s*[:=]\s*(?:(?:bearer|basic|token|digest)\s+)?)"
            r"([^\s\"',;\r\n]+)"
        ),
        r"\1[REDACTED]",
    ),
    # Standalone Bearer / Basic credentials
    (
        re.compile(r"(?i)\b(bearer|basic)\s+([A-Za-z0-9._~+/=-]{8,})"),
        r"\1 [REDACTED]",
    ),
    # URL userinfo credentials: scheme://user:pass@host
    (
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+:[^/\s@]+)@"),
        r"\1[REDACTED]@",
    ),
    # JWTs
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
        ),
        "[REDACTED_JWT]",
    ),
    # Common provider secret prefixes
    (
        re.compile(
            r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat|xox[baprs]|AIza|AKIA|ASIA)"
            r"[A-Za-z0-9_-]{12,}\b"
        ),
        "[REDACTED_SECRET]",
    ),
    (
        re.compile(r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{12,}\b"),
        "[REDACTED_SECRET]",
    ),
    # Inline key=value / key: value secrets
    (
        re.compile(
            r"(?i)(\b(?:password|passwd|pwd|secret|client[_-]?secret|api[_-]?key|"
            r"access[_-]?token|refresh[_-]?token|auth[_-]?token|private[_-]?key|"
            r"session[_-]?token|credential|token)\b\s*[:=]\s*[\"']?)"
            r"([^\s\"',;}\]\r\n]+)([\"']?)"
        ),
        r"\1[REDACTED]\3",
    ),
    # Account emails
    (
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    # Private home / temp paths (preserve trailing project-relative paths & line info)
    (
        re.compile(r"/Users/[^/\s:\"'<>|,)\]]+"),
        "/Users/[REDACTED]",
    ),
    (
        re.compile(r"/home/[^/\s:\"'<>|,)\]]+"),
        "/home/[REDACTED]",
    ),
    (
        re.compile(r"[A-Za-z]:\\Users\\[^\\\s:\"'<>|,)\]]+"),
        r"C:\\Users\\[REDACTED]",
    ),
    (
        re.compile(r"(?:/private)?/var/folders/[^/\s:\"'<>|,)\]]+/[^/\s:\"'<>|,)\]]+"),
        "[REDACTED_TMP]",
    ),
)

# XML 1.0 illegal characters (control chars except \t \n \r, surrogates, FFFE/FFFF)
_XML_ILLEGAL_RE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x84\x86-\x9f\ud800-\udfff\ufffe\uffff]"
)


def _redact_str(text: str) -> str:
    result = text
    for pattern, replacement in _REDACTION_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact(value: Any) -> Any:
    """Recursively redact sensitive data while preserving container and scalar types."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _redact_str(value)
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    if isinstance(value, set):
        return {redact(item) for item in value}
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            rk = _redact_str(k) if isinstance(k, str) else k
            # A login/verification code is private. Retain symbolic failure
            # codes in the diagnostic envelope and integer HTTP status codes.
            private_code = (isinstance(k, str) and k.lower() == "code" and isinstance(v, str)
                            and not ("message" in value and re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}", v)))
            if private_code or (isinstance(k, str) and _SENSITIVE_KEY_RE.match(k)):
                if isinstance(v, str):
                    out[rk] = "[REDACTED]" if v else ""
                elif isinstance(v, (Mapping, list, tuple, set)):
                    out[rk] = redact(v)
                else:
                    out[rk] = v
            else:
                out[rk] = redact(v)
        return out
    return value
