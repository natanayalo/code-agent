"""Scoped client token lifecycle, validation, and audit logging."""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session, sessionmaker

from apps.api.config import SystemConfig
from db.base import utc_now
from db.client_token_models import ScopedClientToken
from repositories import (
    ScopedClientTokenAlreadyRevokedError,
    ScopedClientTokenRepository,
    session_scope,
)
from repositories.sqlalchemy_client_tokens import utc_aware

logger = logging.getLogger(__name__)

BRIDGE_ALLOWED_SCOPES: Final[frozenset[str]] = frozenset(
    {"tasks:read", "tasks:submit", "tasks:cancel"}
)
BRIDGE_FORBIDDEN_SCOPES: Final[frozenset[str]] = frozenset(
    {"approvals:decide", "schedules:write", "schedules:read"}
)
DEFAULT_TOKEN_TTL_DAYS: Final[int] = 30
MAX_TOKEN_TTL_DAYS: Final[int] = 3650
TOKEN_PREFIX: Final[str] = "catok_"
CLIENT_ID_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")


class ClientTokenValidationError(ValueError):
    """Raised when token parameters fail bridge policy validation."""


class ClientTokenNotFoundError(LookupError):
    """Raised when a requested client token ID does not exist."""


class ClientTokenStateError(ValueError):
    """Raised when a token lifecycle transition violates state rules."""


class ClientTokenView(BaseModel):
    """Non-secret inspection metadata for a persisted scoped client token."""

    model_config = ConfigDict(frozen=True)

    token_id: str
    client_id: str
    status: Literal["active", "revoked", "expired"]
    scopes: tuple[str, ...]
    repo_keys: tuple[str, ...]
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    revoked_reason: str | None = None
    rotated_from_token_id: str | None = None

    @classmethod
    def from_record(
        cls,
        record: ScopedClientToken,
        *,
        now: datetime | None = None,
    ) -> ClientTokenView:
        """Build a safe inspection view without revealing digests or raw tokens."""
        current_time = utc_aware(now or utc_now())
        expires_at = utc_aware(record.expires_at)
        revoked_at = utc_aware(record.revoked_at) if record.revoked_at is not None else None
        if revoked_at is not None:
            token_status: Literal["active", "revoked", "expired"] = "revoked"
        elif expires_at <= current_time:
            token_status = "expired"
        else:
            token_status = "active"
        return cls(
            token_id=record.id,
            client_id=record.client_id,
            status=token_status,
            scopes=tuple(record.scopes),
            repo_keys=tuple(record.repo_keys),
            created_at=utc_aware(record.created_at),
            expires_at=expires_at,
            revoked_at=revoked_at,
            revoked_reason=record.revoked_reason,
            rotated_from_token_id=record.rotated_from_token_id,
        )


class MintedClientToken(BaseModel):
    """One-time minting/rotation output revealing the opaque bearer secret once."""

    model_config = ConfigDict(frozen=True)

    token: str
    metadata: ClientTokenView
    rotated_from_token: ClientTokenView | None = None


class ClientPrincipal(BaseModel):
    """Authenticated scoped client identity attached to verified bridge requests."""

    model_config = ConfigDict(frozen=True)

    token_id: str
    client_id: str
    scopes: frozenset[str]
    repo_keys: frozenset[str]
    expires_at: datetime

    def has_scope(self, scope: str) -> bool:
        """Return whether the token grants the given bridge scope."""
        return scope in self.scopes

    def authorized_repo_keys(self, system_config: SystemConfig) -> frozenset[str]:
        """Return token repo keys that also exist in the live repository registry."""
        return frozenset(
            key for key in self.repo_keys if system_config.resolve_repo_key(key) is not None
        )

    def allows_repo(self, repo_key: str, *, system_config: SystemConfig | None = None) -> bool:
        """Return whether the token grants access to the given repository key."""
        if repo_key not in self.repo_keys:
            return False
        if system_config is not None and system_config.resolve_repo_key(repo_key) is None:
            return False
        return True


def generate_opaque_token() -> str:
    """Generate a high-entropy opaque bearer token."""
    return f"{TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def hash_client_token(raw_token: str) -> str:
    """Return the deterministic SHA-256 hex digest stored for an opaque token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def validate_client_id(client_id: str) -> str:
    """Validate and normalize a stable client identifier."""
    normalized = client_id.strip()
    if not normalized or not CLIENT_ID_PATTERN.fullmatch(normalized):
        raise ClientTokenValidationError(
            "client_id must be 1-128 ASCII characters starting with alphanumeric "
            "and containing only letters, digits, '.', '_', ':', or '-'."
        )
    return normalized


def validate_scopes(scopes: Sequence[str]) -> list[str]:
    """Validate requested scopes against the strict bridge scope allowlist."""
    normalized: list[str] = []
    for raw_scope in scopes:
        cleaned = raw_scope.strip()
        if not cleaned:
            raise ClientTokenValidationError("Scopes must not contain empty values.")
        normalized.append(cleaned)

    unique_scopes = sorted(set(normalized))
    if not unique_scopes:
        raise ClientTokenValidationError("At least one valid scope is required.")

    forbidden = [scope for scope in unique_scopes if scope in BRIDGE_FORBIDDEN_SCOPES]
    if forbidden:
        raise ClientTokenValidationError(f"Forbidden bridge scope(s): {', '.join(forbidden)}.")

    unknown = [scope for scope in unique_scopes if scope not in BRIDGE_ALLOWED_SCOPES]
    if unknown:
        allowed = ", ".join(sorted(BRIDGE_ALLOWED_SCOPES))
        raise ClientTokenValidationError(
            f"Unknown bridge scope(s): {', '.join(unknown)}. Allowed scopes: {allowed}."
        )
    return unique_scopes


def validate_repo_keys(
    repo_keys: Sequence[str],
    *,
    allowed_repos: Mapping[str, str],
) -> list[str]:
    """Validate explicit repository grants against the configured repository registry."""
    normalized: list[str] = []
    for raw_key in repo_keys:
        cleaned = raw_key.strip()
        if not cleaned:
            raise ClientTokenValidationError("Repository keys must not contain empty values.")
        if cleaned == "*":
            raise ClientTokenValidationError("Wildcard repository grants are not permitted.")
        normalized.append(cleaned)

    unique_keys = sorted(set(normalized))
    if not unique_keys:
        raise ClientTokenValidationError(
            "At least one explicit repository key is required; "
            "empty repository grants are rejected."
        )
    if not allowed_repos:
        raise ClientTokenValidationError(
            "No repositories are configured in CODE_AGENT_ALLOWED_REPOS; "
            "cannot grant repository access."
        )

    missing = [key for key in unique_keys if key not in allowed_repos]
    if missing:
        raise ClientTokenValidationError(
            f"Repository key(s) absent from configured registry: {', '.join(missing)}."
        )
    return unique_keys


def resolve_expiry(
    *,
    now: datetime,
    ttl: timedelta | None = None,
    ttl_days: int = DEFAULT_TOKEN_TTL_DAYS,
) -> datetime:
    """Compute a bounded UTC expiry timestamp from a positive finite TTL."""
    if ttl is not None:
        total_seconds = ttl.total_seconds()
        if total_seconds <= 0:
            raise ClientTokenValidationError("Token TTL must be positive.")
        if ttl > timedelta(days=MAX_TOKEN_TTL_DAYS):
            raise ClientTokenValidationError(
                f"Token TTL must not exceed {MAX_TOKEN_TTL_DAYS} days."
            )
        return utc_aware(now) + ttl

    if isinstance(ttl_days, bool) or not isinstance(ttl_days, int) or ttl_days < 1:
        raise ClientTokenValidationError("ttl_days must be a positive integer.")
    if ttl_days > MAX_TOKEN_TTL_DAYS:
        raise ClientTokenValidationError(f"ttl_days must not exceed {MAX_TOKEN_TTL_DAYS} days.")
    return utc_aware(now) + timedelta(days=ttl_days)


def log_bridge_auth_event(
    *,
    client_id: str,
    token_id: str,
    operation: str,
    outcome: str,
    task_id: str | None,
    duration_ms: float,
) -> None:
    """Log structured bridge authorization telemetry without secrets or task bodies."""
    level = logging.INFO if outcome == "allowed" else logging.WARNING
    logger.log(
        level,
        "bridge_auth client_id=%s token_id=%s operation=%s outcome=%s task_id=%s duration_ms=%.3f",
        client_id,
        token_id,
        operation,
        outcome,
        task_id or "none",
        duration_ms,
    )


def mint_client_token(
    session_factory: sessionmaker[Session],
    *,
    client_id: str,
    scopes: Sequence[str],
    repo_keys: Sequence[str],
    system_config: SystemConfig,
    ttl_days: int = DEFAULT_TOKEN_TTL_DAYS,
    ttl: timedelta | None = None,
    now_fn: Callable[[], datetime] = utc_now,
) -> MintedClientToken:
    """Validate grants, persist only the digest, and reveal the new token once."""
    started = time.perf_counter()
    normalized_client_id = validate_client_id(client_id)
    normalized_scopes = validate_scopes(scopes)
    normalized_repos = validate_repo_keys(repo_keys, allowed_repos=system_config.allowed_repos)
    now = utc_aware(now_fn())
    expires_at = resolve_expiry(now=now, ttl=ttl, ttl_days=ttl_days)

    raw_token = generate_opaque_token()
    token_digest = hash_client_token(raw_token)
    with session_scope(session_factory) as session:
        record = ScopedClientTokenRepository(session).create(
            client_id=normalized_client_id,
            token_digest=token_digest,
            scopes=normalized_scopes,
            repo_keys=normalized_repos,
            expires_at=expires_at,
        )
        view = ClientTokenView.from_record(record, now=now)

    duration_ms = (time.perf_counter() - started) * 1000.0
    log_bridge_auth_event(
        client_id=view.client_id,
        token_id=view.token_id,
        operation="token:mint",
        outcome="allowed",
        task_id=None,
        duration_ms=duration_ms,
    )
    return MintedClientToken(token=raw_token, metadata=view)


def inspect_client_token(
    session_factory: sessionmaker[Session],
    *,
    token_id: str,
    now_fn: Callable[[], datetime] = utc_now,
) -> ClientTokenView:
    """Return non-secret metadata and current status for one token ID."""
    now = utc_aware(now_fn())
    with session_scope(session_factory) as session:
        record = ScopedClientTokenRepository(session).get(token_id)
        if record is None:
            raise ClientTokenNotFoundError(f"Client token '{token_id}' was not found.")
        return ClientTokenView.from_record(record, now=now)


def list_client_tokens(
    session_factory: sessionmaker[Session],
    *,
    client_id: str | None = None,
    include_revoked: bool = True,
    now_fn: Callable[[], datetime] = utc_now,
) -> list[ClientTokenView]:
    """List non-secret token metadata records with computed active/revoked/expired status."""
    normalized_client_id = validate_client_id(client_id) if client_id is not None else None
    now = utc_aware(now_fn())
    with session_scope(session_factory) as session:
        records = ScopedClientTokenRepository(session).list_tokens(
            client_id=normalized_client_id,
            include_revoked=include_revoked,
        )
        return [ClientTokenView.from_record(record, now=now) for record in records]


def revoke_client_token(
    session_factory: sessionmaker[Session],
    *,
    token_id: str,
    reason: str | None = "operator_revoked",
    now_fn: Callable[[], datetime] = utc_now,
) -> tuple[ClientTokenView, bool]:
    """Immediately revoke a client token while keeping its persisted audit history."""
    started = time.perf_counter()
    now = utc_aware(now_fn())
    cleaned_reason = (reason or "").strip() or None
    if cleaned_reason is not None and len(cleaned_reason) > 255:
        raise ClientTokenValidationError("Revocation reason must be at most 255 characters.")
    with session_scope(session_factory) as session:
        result = ScopedClientTokenRepository(session).revoke(
            token_id,
            revoked_at=now,
            reason=cleaned_reason,
        )
        if result is None:
            raise ClientTokenNotFoundError(f"Client token '{token_id}' was not found.")
        record, changed = result
        view = ClientTokenView.from_record(record, now=now)

    duration_ms = (time.perf_counter() - started) * 1000.0
    log_bridge_auth_event(
        client_id=view.client_id,
        token_id=view.token_id,
        operation="token:revoke",
        outcome="revoked" if changed else "already_revoked",
        task_id=None,
        duration_ms=duration_ms,
    )
    return view, changed


def rotate_client_token(
    session_factory: sessionmaker[Session],
    *,
    token_id: str,
    system_config: SystemConfig,
    scopes: Sequence[str] | None = None,
    repo_keys: Sequence[str] | None = None,
    ttl_days: int = DEFAULT_TOKEN_TTL_DAYS,
    ttl: timedelta | None = None,
    reason: str = "rotated",
    now_fn: Callable[[], datetime] = utc_now,
) -> MintedClientToken:
    """Revoke an unrevoked token and mint a replacement keeping its stable client_id."""
    started = time.perf_counter()
    now = utc_aware(now_fn())
    expires_at = resolve_expiry(now=now, ttl=ttl, ttl_days=ttl_days)
    cleaned_reason = reason.strip() or "rotated"
    if len(cleaned_reason) > 255:
        raise ClientTokenValidationError("Rotation reason must be at most 255 characters.")

    override_scopes = validate_scopes(scopes) if scopes is not None else None
    override_repos = (
        validate_repo_keys(repo_keys, allowed_repos=system_config.allowed_repos)
        if repo_keys is not None
        else None
    )

    raw_token = generate_opaque_token()
    new_digest = hash_client_token(raw_token)
    with session_scope(session_factory) as session:
        repo = ScopedClientTokenRepository(session)
        existing = repo.get(token_id)
        if existing is None:
            raise ClientTokenNotFoundError(f"Client token '{token_id}' was not found.")
        if existing.revoked_at is not None:
            raise ClientTokenStateError(
                f"Client token '{token_id}' is already revoked and cannot be rotated."
            )

        effective_scopes = (
            override_scopes if override_scopes is not None else validate_scopes(existing.scopes)
        )
        effective_repos = (
            override_repos
            if override_repos is not None
            else validate_repo_keys(existing.repo_keys, allowed_repos=system_config.allowed_repos)
        )
        try:
            rotated = repo.rotate(
                token_id,
                new_token_digest=new_digest,
                expires_at=expires_at,
                rotated_at=now,
                scopes=effective_scopes,
                repo_keys=effective_repos,
                reason=cleaned_reason,
            )
        except ScopedClientTokenAlreadyRevokedError as exc:
            raise ClientTokenStateError(str(exc)) from exc
        if rotated is None:
            raise ClientTokenNotFoundError(f"Client token '{token_id}' was not found.")
        old_record, new_record = rotated
        old_view = ClientTokenView.from_record(old_record, now=now)
        new_view = ClientTokenView.from_record(new_record, now=now)

    duration_ms = (time.perf_counter() - started) * 1000.0
    log_bridge_auth_event(
        client_id=new_view.client_id,
        token_id=new_view.token_id,
        operation="token:rotate",
        outcome="allowed",
        task_id=None,
        duration_ms=duration_ms,
    )
    return MintedClientToken(token=raw_token, metadata=new_view, rotated_from_token=old_view)
