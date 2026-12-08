"""Mask emails and secrets before tool results reach an LLM (or the audit log).

Deliberately simple regexes: they catch the common cases in our demo data.
A production system would use a dedicated PII/secret scanner.
"""

import re
from typing import Any

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# key=value or key: value where the key looks like a credential name,
# e.g. "password: x", "smtp_password=x", "api_key=x", "token: x".
KEY_VALUE_SECRET = re.compile(
    r"(?i)\b([\w-]*(?:password|passwd|secret|token|api[_-]?key))(\s*[:=]\s*)([^\s,;]+)"
)
# Well-known token formats (Anthropic/OpenAI-style keys, AWS access key ids).
TOKEN_FORMATS = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16})\b")

EMAIL_MASK = "[REDACTED_EMAIL]"
SECRET_MASK = "[REDACTED_SECRET]"  # noqa: S105  # a mask, not a password


def redact_text(text: str) -> str:
    text = KEY_VALUE_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}{SECRET_MASK}", text)
    text = TOKEN_FORMATS.sub(SECRET_MASK, text)
    return EMAIL.sub(EMAIL_MASK, text)


def redact(value: Any) -> Any:
    """Recursively redact every string inside dicts/lists (JSON-like data)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value
