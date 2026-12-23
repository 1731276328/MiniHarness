"""Sensitive credential and PII redaction for Trace records (Phase 2)."""

from __future__ import annotations

import re
from typing import Any

_SENSITIVE_KEY_MARKERS = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "token",
    "authorization",
    "cookie",
    "credential",
    "private_key",
    "access_key",
)

# Common credential / API key / PII patterns
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization Bearer headers
    (re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED:TOKEN]"),
    # OpenAI / Anthropic / DeepSeek / generic sk-* keys
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED:API_KEY]"),
    # GitHub personal access tokens
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED:GH_TOKEN]"),
    # AWS Access Key IDs
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:AWS_KEY]"),
    # Google API keys
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b"), "[REDACTED:GOOGLE_KEY]"),
    # PEM private keys
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        "[REDACTED:PRIVATE_KEY]",
    ),
]

_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Email addresses
    (
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED:EMAIL]",
    ),
    # Mainland China 11-digit mobile numbers
    (re.compile(r"(?<!\d)(?:\+?86[\-\s]?)?1[3-9]\d{9}(?!\d)"), "[REDACTED:PHONE]"),
    # US/international dashed phone numbers (e.g., 555-123-4567 or +1-555-123-4567)
    (
        re.compile(r"(?<!\d)(?:\+\d{1,3}[\-\s])?\(?\d{3}\)?[\-\s]\d{3}[\-\s]\d{4}(?!\d)"),
        "[REDACTED:PHONE]",
    ),
]


class TraceRedactor:
    """Redacts API keys, secret fields, and personal data before writing traces."""

    def __init__(
        self,
        *,
        redact_secrets: bool = True,
        redact_pii: bool = True,
        extra_secret_values: list[str] | None = None,
    ) -> None:
        self.redact_secrets = redact_secrets
        self.redact_pii = redact_pii
        self._literal_secrets = [s for s in (extra_secret_values or []) if s and len(s) >= 6]

    def redact_text(self, text: str) -> str:
        """Redact sensitive substrings from a plain text string."""
        if not text:
            return text
        result = text
        for literal in self._literal_secrets:
            if literal in result:
                result = result.replace(literal, "[REDACTED:SECRET]")
        if self.redact_secrets:
            for pattern, replacement in _SECRET_PATTERNS:
                result = pattern.sub(replacement, result)
        if self.redact_pii:
            for pattern, replacement in _PII_PATTERNS:
                result = pattern.sub(replacement, result)
        return result

    def redact_live_text(self, text: str) -> str:
        """Redact a cumulative draft, including a currently split known secret."""
        # A known API key might be split over several model chunks. Do not
        # publish its trailing partial prefix while waiting for the next chunk.
        text = self.redact_text(text)
        for literal in self._literal_secrets:
            for length in range(min(len(text), len(literal) - 1), 0, -1):
                if text.endswith(literal[:length]):
                    text = text[:-length] + "[REDACTED:PARTIAL]"
                    break
        return self.redact_text(text)

    def redact_value(self, value: Any, *, key_hint: str | None = None) -> Any:
        """Recursively redact nested dicts, lists, and strings."""
        if key_hint and self.redact_secrets and self._is_sensitive_key(key_hint):
            return "[REDACTED]"

        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {
                k: self.redact_value(v, key_hint=str(k))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return [self.redact_value(item) for item in value]
        return value

    @staticmethod
    def _is_sensitive_key(key: str) -> bool:
        lower = key.lower()
        # Avoid redacting benign metric/counter keys like "input_tokens" or "total_tokens".
        if lower.endswith("_tokens") or lower == "tokens":
            return False
        return any(marker in lower for marker in _SENSITIVE_KEY_MARKERS)
