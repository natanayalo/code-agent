"""Transport Host and Origin security validation for the /mcp bridge endpoint."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlparse

from mcp.server.transport_security import TransportSecuritySettings

MCP_ALLOWED_HOSTS_ENV_VAR: Final[str] = "CODE_AGENT_MCP_ALLOWED_HOSTS"
MCP_ALLOWED_ORIGINS_ENV_VAR: Final[str] = "CODE_AGENT_MCP_ALLOWED_ORIGINS"

DEFAULT_MCP_ALLOWED_HOSTS: Final[tuple[str, ...]] = (
    "127.0.0.1",
    "127.0.0.1:*",
    "localhost",
    "localhost:*",
    "[::1]",
    "[::1]:*",
    "api",
    "api:*",
    "code-agent-api",
    "code-agent-api:*",
)

DEFAULT_MCP_ALLOWED_ORIGINS: Final[tuple[str, ...]] = (
    "http://127.0.0.1",
    "http://127.0.0.1:*",
    "http://localhost",
    "http://localhost:*",
    "http://[::1]",
    "http://[::1]:*",
    "http://api",
    "http://api:*",
    "http://code-agent-api",
    "http://code-agent-api:*",
)

_HOST_LABEL_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\Z")
_IPV6_HOST_RE: Final[re.Pattern[str]] = re.compile(r"^\[[0-9a-f:]+\]\Z")


def _header_values(headers: Any, target_name: str) -> list[str]:
    target_lower = target_name.lower()
    getlist = getattr(headers, "getlist", None)
    if callable(getlist):
        return [str(value) for value in getlist(target_name)]
    return [str(value) for key, value in headers.items() if str(key).lower() == target_lower]


def _parse_port(raw_port: str) -> int | None:
    if not raw_port.isdigit():
        return None
    port = int(raw_port)
    if 1 <= port <= 65535:
        return port
    return None


def _parse_host_value(raw_host: str) -> tuple[str, int | None] | None:
    """Parse a Host header into (normalized_host_or_bracketed_ipv6, port) or None."""
    candidate = raw_host.strip().lower()
    if not candidate or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return None
    if any(ch in candidate for ch in ("/", "\\", "@", "?", "#")):
        return None

    if candidate.startswith("["):
        closing = candidate.find("]")
        if closing == -1:
            return None
        host_part = candidate[: closing + 1]
        if not _IPV6_HOST_RE.fullmatch(host_part):
            return None
        remainder = candidate[closing + 1 :]
        if not remainder:
            return host_part, None
        if not remainder.startswith(":"):
            return None
        port = _parse_port(remainder[1:])
        return (host_part, port) if port is not None else None

    if ":" in candidate:
        host_part, raw_port = candidate.split(":", 1)
        if ":" in raw_port:
            return None
        port = _parse_port(raw_port)
        if port is None:
            return None
    else:
        host_part, port = candidate, None

    if not _HOST_LABEL_RE.fullmatch(host_part):
        return None
    return host_part, port


def _parse_origin_value(raw_origin: str) -> tuple[str, str, int | None] | None:
    """Parse an Origin header into (scheme, host_part, port) or None."""
    candidate = raw_origin.strip()
    if not candidate or candidate.lower() == "null":
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in candidate):
        return None
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if not parsed.netloc or parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
        return None
    parsed_host = _parse_host_value(parsed.netloc)
    if parsed_host is None:
        return None
    host_part, port = parsed_host
    return parsed.scheme.lower(), host_part, port


def _normalize_allowed_host_pattern(raw_pattern: str) -> str:
    cleaned = raw_pattern.strip().lower()
    if not cleaned or cleaned in {"*", "*:*"}:
        raise ValueError("Wildcard MCP host entries are not allowed.")
    if cleaned.endswith(":*"):
        base = cleaned[:-2]
        if (not base.startswith("[") and ":" in base) or _parse_host_value(base) is None:
            raise ValueError(f"Invalid MCP allowed host pattern: {raw_pattern!r}")
        return f"{base}:*"
    if _parse_host_value(cleaned) is None:
        raise ValueError(f"Invalid MCP allowed host entry: {raw_pattern!r}")
    return cleaned


def _normalize_allowed_origin_pattern(raw_pattern: str) -> str:
    cleaned = raw_pattern.strip().rstrip("/").lower()
    if not cleaned or "*" in cleaned.removesuffix(":*"):
        raise ValueError(f"Invalid MCP allowed origin pattern: {raw_pattern!r}")
    if cleaned.endswith(":*"):
        base = cleaned[:-2]
        parsed_base = _parse_origin_value(base)
        if parsed_base is None or parsed_base[2] is not None:
            raise ValueError(f"Invalid MCP allowed origin pattern: {raw_pattern!r}")
        return f"{base}:*"
    if _parse_origin_value(cleaned) is None:
        raise ValueError(f"Invalid MCP allowed origin entry: {raw_pattern!r}")
    return cleaned


@dataclass(frozen=True, slots=True)
class McpTransportSecurityConfig:
    """Approved private/local Host and Origin allowlists for /mcp."""

    allowed_hosts: tuple[str, ...] = DEFAULT_MCP_ALLOWED_HOSTS
    allowed_origins: tuple[str, ...] = DEFAULT_MCP_ALLOWED_ORIGINS

    @classmethod
    def load_from_env(cls, environ: Mapping[str, str] | None = None) -> McpTransportSecurityConfig:
        """Load approved Host/Origin patterns from environment or safe private/local defaults."""
        env = os.environ if environ is None else environ
        raw_hosts = env.get(MCP_ALLOWED_HOSTS_ENV_VAR, "").strip()
        raw_origins = env.get(MCP_ALLOWED_ORIGINS_ENV_VAR, "").strip()

        allowed_hosts = (
            tuple(_normalize_allowed_host_pattern(item) for item in raw_hosts.split(",") if item)
            if raw_hosts
            else DEFAULT_MCP_ALLOWED_HOSTS
        )
        allowed_origins = (
            tuple(
                _normalize_allowed_origin_pattern(item) for item in raw_origins.split(",") if item
            )
            if raw_origins
            else DEFAULT_MCP_ALLOWED_ORIGINS
        )
        if not allowed_hosts:
            raise ValueError("MCP allowed_hosts must not be empty.")
        return cls(allowed_hosts=allowed_hosts, allowed_origins=allowed_origins)

    def to_sdk_settings(self) -> TransportSecuritySettings:
        """Build MCP SDK TransportSecuritySettings aligned with this configuration."""
        return TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=list(self.allowed_hosts),
            allowed_origins=list(self.allowed_origins),
        )


def _matches_host(parsed_host: tuple[str, int | None], allowed_hosts: tuple[str, ...]) -> bool:
    host_part, port = parsed_host
    exact = f"{host_part}:{port}" if port is not None else host_part
    if exact in allowed_hosts:
        return True
    if port is not None and f"{host_part}:*" in allowed_hosts:
        return True
    return False


def _matches_origin(
    parsed_origin: tuple[str, str, int | None], allowed_origins: tuple[str, ...]
) -> bool:
    scheme, host_part, port = parsed_origin
    base = f"{scheme}://{host_part}"
    exact = f"{base}:{port}" if port is not None else base
    if exact in allowed_origins:
        return True
    if port is not None and f"{base}:*" in allowed_origins:
        return True
    return False


def validate_mcp_host_and_origin(
    headers: Mapping[str, str],
    config: McpTransportSecurityConfig,
) -> tuple[int, str, str] | None:
    """Validate Host and optional Origin headers against approved private/local endpoints."""
    host_values = _header_values(headers, "host")
    if len(host_values) != 1:
        return 421, "invalid_host", "Missing or duplicate Host header."
    parsed_host = _parse_host_value(host_values[0])
    if parsed_host is None or not _matches_host(parsed_host, config.allowed_hosts):
        return 421, "invalid_host", "Invalid Host header."

    origin_values = _header_values(headers, "origin")
    if not origin_values:
        return None
    if len(origin_values) != 1:
        return 403, "invalid_origin", "Duplicate Origin header."
    parsed_origin = _parse_origin_value(origin_values[0])
    if parsed_origin is None or not _matches_origin(parsed_origin, config.allowed_origins):
        return 403, "invalid_origin", "Invalid Origin header."
    return None
