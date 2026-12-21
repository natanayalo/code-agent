"""Secret redaction for sandbox outputs."""

from __future__ import annotations

import re
from typing import Final

from privacy.redaction import mask_url_credentials

REDACTED_OUTPUT_LIMIT: Final[int] = 32768


class SecretRedactor:
    """Mask sensitive strings in text."""

    def __init__(self, secrets: list[str] | None = None) -> None:
        """Initialize the redactor with a list of secrets to mask."""
        # Filter out empty or whitespace-only secrets
        clean_secrets = {s for s in (secrets or []) if s and s.strip()}
        # Sort secrets by length descending to avoid partial masking of longer secrets
        self._secrets = sorted(clean_secrets, key=len, reverse=True)
        self._rebuild_pattern()

    def register(self, secret: str) -> None:
        """Dynamically register a new secret for redaction."""
        if secret and secret.strip() and secret not in self._secrets:
            self._secrets.append(secret)
            self._secrets.sort(key=len, reverse=True)
            self._rebuild_pattern()

    def _rebuild_pattern(self) -> None:
        self._pattern = (
            re.compile("|".join(re.escape(s) for s in self._secrets)) if self._secrets else None
        )

    def redact(self, text: str) -> str:
        """Replace all known secrets in text with [REDACTED]."""
        if not self._pattern or not text:
            return text
        return self._pattern.sub("[REDACTED]", text)


class StreamingRedactor:
    """Stateful redactor for streaming output, avoiding partial secret leaks."""

    def __init__(self, redactor: SecretRedactor | None) -> None:
        self._redactor = redactor
        self._buffer = ""

    def _hold_back_len(self) -> int:
        # Hold back the longest active secret (queried dynamically so register()
        # takes effect immediately) plus 128 chars for credentialed URL matching.
        max_secret = (
            max((len(s) for s in self._redactor._secrets), default=0) if self._redactor else 0
        )
        return max_secret + 128

    def _sanitize(self, text: str) -> str:
        sanitized = mask_url_credentials(text)
        return self._redactor.redact(sanitized) if self._redactor else sanitized

    def push(self, chunk: str) -> str:
        """Process a chunk of text, returning safe redacted output and buffering the rest."""
        self._buffer += chunk
        if not self._buffer:
            return ""
        # Redact the full buffer before slicing so secrets or credentialed URLs
        # spanning the cut boundary are masked intact before emission.
        sanitized = self._sanitize(self._buffer)
        safe_len = len(sanitized) - self._hold_back_len()
        if safe_len <= 0:
            self._buffer = sanitized
            return ""
        emit = sanitized[:safe_len]
        self._buffer = sanitized[safe_len:]
        return emit

    def flush(self) -> str:
        """Process remaining buffered text."""
        if not self._buffer:
            return ""
        result = self._sanitize(self._buffer)
        self._buffer = ""
        return result


def sanitize_command(command: str, redactor: SecretRedactor | None) -> str:
    """Redact secrets from a command string for safe logging and tracing."""
    sanitized = mask_url_credentials(command)
    if not redactor:
        return sanitized
    return redactor.redact(sanitized)


def redact_and_truncate_output(
    text: str,
    redactor: SecretRedactor | None = None,
    limit_chars: int = REDACTED_OUTPUT_LIMIT,
) -> str:
    """Redact secrets and truncate text for safe logging and tracing."""
    if not text:
        return ""
    sanitized = mask_url_credentials(text)
    if redactor:
        sanitized = redactor.redact(sanitized)

    if len(sanitized) > limit_chars:
        return (
            sanitized[:limit_chars] + f"\n\n[TRUNCATED: Output exceeded {limit_chars} characters]"
        )
    return sanitized


def construct_sandbox_output(
    stdout: str,
    stderr: str,
    redactor: SecretRedactor | None = None,
    limit_chars: int = REDACTED_OUTPUT_LIMIT,
) -> str:
    """Construct a redacted summary of sandbox command output."""
    out = stdout or ""
    err = stderr or ""

    if not out and not err:
        return ""

    if not err:
        result = out
    elif not out:
        result = f"--- stderr ---\n{err}"
    else:
        result = f"{out}\n--- stderr ---\n{err}"

    return redact_and_truncate_output(result, redactor=redactor, limit_chars=limit_chars)
