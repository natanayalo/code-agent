"""Shared redaction helpers for user-marked private text."""

from __future__ import annotations

import re
from typing import Any

PRIVATE_TAG_REPLACEMENT = "[redacted-private]"
CREDENTIAL_REPLACEMENT = "[REDACTED]"
_OPEN_TAG = "<private>"
_CLOSE_TAG = "</private>"
_CONTAINER_TYPES = (dict, list, tuple, set, frozenset)
_REDACTABLE_TYPES = (*_CONTAINER_TYPES, str)
_EMBEDDED_CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)(?P<label>(?P<key_quote>['\"]?)\b(?:password|passwd|pwd|api\s*[_-]?\s*key|"
    r"client\s*[_-]?\s*secret|access\s*[_-]?\s*token|auth\s*[_-]?\s*token|"
    r"bearer\s*[_-]?\s*token|token|secret|credential)\b(?P=key_quote)\s*[:=]\s*)"
    r"(?P<quote>['\"]?)(?P<value>[^\s,;'\"]{4,})(?P=quote)"
)
_EMBEDDED_AUTH_HEADER_TOKEN = re.compile(r"(?i)(\bauthorization\s*:\s*bearer\s+)[^\s,;]{4,}")
_EMBEDDED_STANDALONE_BEARER = re.compile(
    r"(?i)\bbearer\s+(?=[A-Za-z0-9._~+/-]*[0-9._+/=-])[A-Za-z0-9._~+/-]{12,}"
)
_EMBEDDED_PEM_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"
)
_EMBEDDED_PROVIDER_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:catok_[A-Za-z0-9_.-]{8,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{20,}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})(?![A-Za-z0-9])"
)
_UNSAFE_PROSE_CONTROLS = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]"
)
_TRUNCATION_SUFFIX = " [truncated]"


def redact_private_tags(text: str) -> tuple[str, bool]:
    """Replace case-insensitive <private>...</private> blocks in text."""
    if not text:
        return text, False

    lower = text.lower()
    open_len = len(_OPEN_TAG)
    close_len = len(_CLOSE_TAG)

    idx = lower.find(_OPEN_TAG)
    if idx == -1:
        return text, False

    result: list[str] = []
    last_idx = 0
    any_redacted = False

    while idx != -1:
        result.append(text[last_idx:idx])
        close_idx = lower.find(_CLOSE_TAG, idx + open_len)
        if close_idx == -1:
            result.append(text[idx:])
            last_idx = len(text)
            break
        result.append(PRIVATE_TAG_REPLACEMENT)
        any_redacted = True
        last_idx = close_idx + close_len
        idx = lower.find(_OPEN_TAG, last_idx)

    if last_idx < len(text):
        result.append(text[last_idx:])

    return "".join(result), any_redacted


def redact_private_tags_recursive(data: Any) -> tuple[Any, bool]:
    """Recursively redact private-tagged strings in container values."""
    if isinstance(data, str):
        return redact_private_tags(data)
    if isinstance(data, dict):
        redacted_dict = {}
        any_redacted = False
        for key, value in data.items():
            redacted_key, key_redacted = (
                redact_private_tags(key) if isinstance(key, str) else (key, False)
            )
            redacted_value, value_redacted = (
                redact_private_tags_recursive(value)
                if isinstance(value, _REDACTABLE_TYPES)
                else (value, False)
            )
            redacted_dict[redacted_key] = redacted_value
            any_redacted = any_redacted or key_redacted or value_redacted
        return redacted_dict, any_redacted
    if isinstance(data, list | tuple | set | frozenset):
        redacted_items = []
        any_redacted = False
        for item in data:
            redacted_item, redacted = (
                redact_private_tags_recursive(item)
                if isinstance(item, _REDACTABLE_TYPES)
                else (item, False)
            )
            redacted_items.append(redacted_item)
            any_redacted = any_redacted or redacted
        if isinstance(data, tuple):
            return tuple(redacted_items), any_redacted
        if isinstance(data, set):
            return set(redacted_items), any_redacted
        if isinstance(data, frozenset):
            return frozenset(redacted_items), any_redacted
        return redacted_items, any_redacted
    return data, False


def mask_url_credentials(text: str) -> str:
    """Mask credentials in repository URLs to prevent leaking secrets."""
    return re.sub(r"://[^/ ]+@", "://****@", text)


def mask_embedded_credentials(value: str) -> str:
    """Redact high-confidence credential literals embedded in free-form text."""

    def _replace_assignment(match: re.Match[str]) -> str:
        quote = match.group("quote")
        return f"{match.group('label')}{quote}{CREDENTIAL_REPLACEMENT}{quote}"

    masked = _EMBEDDED_PEM_KEY.sub(CREDENTIAL_REPLACEMENT, value)
    masked = _EMBEDDED_CREDENTIAL_ASSIGNMENT.sub(_replace_assignment, masked)
    masked = _EMBEDDED_AUTH_HEADER_TOKEN.sub(rf"\1{CREDENTIAL_REPLACEMENT}", masked)
    masked = _EMBEDDED_STANDALONE_BEARER.sub(f"Bearer {CREDENTIAL_REPLACEMENT}", masked)
    return _EMBEDDED_PROVIDER_TOKEN.sub(CREDENTIAL_REPLACEMENT, masked)


def sanitize_untrusted_prose(text: str | None, *, max_chars: int = 500) -> str | None:
    """Redact private tags and credentials, strip control characters, and bound prose."""
    if text is None:
        return None
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")

    redacted, _ = redact_private_tags(text)
    unclosed_idx = redacted.lower().find(_OPEN_TAG)
    if unclosed_idx != -1:
        redacted = f"{redacted[:unclosed_idx]}{PRIVATE_TAG_REPLACEMENT}"

    masked = mask_embedded_credentials(mask_url_credentials(redacted))
    cleaned = _UNSAFE_PROSE_CONTROLS.sub("", masked)
    normalized = " ".join(cleaned.split())
    if not normalized:
        return None
    if len(normalized) <= max_chars:
        return normalized
    if max_chars <= len(_TRUNCATION_SUFFIX):
        return normalized[:max_chars]
    return normalized[: max_chars - len(_TRUNCATION_SUFFIX)].rstrip() + _TRUNCATION_SUFFIX
