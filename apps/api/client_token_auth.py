"""Bearer token extraction, persisted validation, authorization, and audit logging."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Final

from fastapi import HTTPException, Request, status
from sqlalchemy.orm import Session, sessionmaker

from apps.api.client_tokens import (
    BRIDGE_ALLOWED_SCOPES,
    ClientPrincipal,
    hash_client_token,
    log_bridge_auth_event,
)
from apps.api.config import SystemConfig
from db.base import utc_now
from repositories import ScopedClientTokenRepository, session_scope
from repositories.sqlalchemy_client_tokens import utc_aware

logger = logging.getLogger(__name__)

_TOKEN_VALUE_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[\x21-\x7e]{16,512}\Z")


def _authorization_header_values(headers: Any) -> list[str]:
    getlist = getattr(headers, "getlist", None)
    if callable(getlist):
        return [str(value) for value in getlist("Authorization")]
    return [str(value) for key, value in headers.items() if str(key).lower() == "authorization"]


def extract_bearer_token(headers: Mapping[str, str]) -> tuple[str | None, str]:
    """Extract a single well-formed Bearer token from request headers."""
    values = _authorization_header_values(headers)
    if not values:
        return None, "denied_missing_header"
    if len(values) != 1:
        return None, "denied_multiple_auth_headers"

    parts = values[0].strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None, "denied_malformed_header"

    candidate = parts[1]
    if not _TOKEN_VALUE_PATTERN.fullmatch(candidate):
        return None, "denied_malformed_token"
    return candidate, "ok"


def has_bearer_authorization(request: Request) -> bool:
    """Return True when any Authorization header carries the Bearer scheme."""
    for value in _authorization_header_values(request.headers):
        stripped = value.strip()
        if stripped and stripped.split(None, 1)[0].lower() == "bearer":
            return True
    return False


def _invalid_token_exception(message: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "invalid_token", "message": message},
        headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
    )


def _insufficient_scope_exception(
    message: str, *, required_scope: str | None = None
) -> HTTPException:
    challenge = (
        f'Bearer error="insufficient_scope", scope="{required_scope}"'
        if required_scope
        else 'Bearer error="insufficient_scope"'
    )
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={"code": "insufficient_scope", "message": message},
        headers={"WWW-Authenticate": challenge},
    )


def _lookup_active_principal(
    *,
    raw_token: str,
    session_factory: sessionmaker[Session],
    now: datetime,
) -> tuple[ClientPrincipal | None, str, str, str, str]:
    """Load persisted token state and return (principal, client_id, token_id, outcome, detail)."""
    digest = hash_client_token(raw_token)
    with session_scope(session_factory) as session:
        record = ScopedClientTokenRepository(session).get_by_digest(digest)
        if record is None:
            return None, "unknown", "none", "denied_unknown_token", "Invalid bearer token."
        token_id = record.id
        client_id = record.client_id
        revoked_at = record.revoked_at
        expires_at = utc_aware(record.expires_at)
        scopes = frozenset(record.scopes)
        repo_keys = frozenset(record.repo_keys)

    if revoked_at is not None:
        return None, client_id, token_id, "denied_revoked", "Bearer token has been revoked."
    if expires_at <= now:
        return None, client_id, token_id, "denied_expired", "Bearer token has expired."

    principal = ClientPrincipal(
        token_id=token_id,
        client_id=client_id,
        scopes=scopes,
        repo_keys=repo_keys,
        expires_at=expires_at,
    )
    return principal, client_id, token_id, "ok", ""


def _deny_bridge_auth(
    *,
    client_id: str,
    token_id: str,
    operation: str,
    outcome: str,
    task_id: str | None,
    started: float,
    exc: HTTPException,
) -> HTTPException:
    log_bridge_auth_event(
        client_id=client_id,
        token_id=token_id,
        operation=operation,
        outcome=outcome,
        task_id=task_id,
        duration_ms=(time.perf_counter() - started) * 1000.0,
    )
    return exc


def authenticate_bridge_client_request(
    *,
    request: Request,
    session_factory: sessionmaker[Session],
    operation: str = "bridge.auth",
    task_id: str | None = None,
    now_fn: Callable[[], datetime] = utc_now,
    log_allowed: bool = True,
) -> ClientPrincipal:
    """Validate persisted bearer token state and require at least one valid bridge scope."""
    started = time.perf_counter()
    raw_token, parse_status = extract_bearer_token(request.headers)
    if raw_token is None:
        raise _deny_bridge_auth(
            client_id="unknown",
            token_id="none",
            operation=operation,
            outcome=parse_status,
            task_id=task_id,
            started=started,
            exc=_invalid_token_exception("Missing or malformed bearer token."),
        )

    principal, client_id, token_id, lookup_status, detail = _lookup_active_principal(
        raw_token=raw_token,
        session_factory=session_factory,
        now=utc_aware(now_fn()),
    )
    if principal is None:
        raise _deny_bridge_auth(
            client_id=client_id,
            token_id=token_id,
            operation=operation,
            outcome=lookup_status,
            task_id=task_id,
            started=started,
            exc=_invalid_token_exception(detail),
        )

    if not (principal.scopes & BRIDGE_ALLOWED_SCOPES):
        raise _deny_bridge_auth(
            client_id=client_id,
            token_id=token_id,
            operation=operation,
            outcome="denied_insufficient_scope",
            task_id=task_id,
            started=started,
            exc=_insufficient_scope_exception("Client token has no permitted bridge scopes."),
        )

    if log_allowed:
        log_bridge_auth_event(
            client_id=client_id,
            token_id=token_id,
            operation=operation,
            outcome="allowed",
            task_id=task_id,
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
    return principal


def authenticate_and_authorize_request(
    *,
    request: Request,
    session_factory: sessionmaker[Session],
    system_config: SystemConfig,
    required_scope: str,
    operation: str | None = None,
    repo_key: str | None = None,
    task_id: str | None = None,
    now_fn: Callable[[], datetime] = utc_now,
) -> ClientPrincipal:
    """Validate persisted bearer token state and enforce scope/repo permissions."""
    started = time.perf_counter()
    resolved_operation = operation or required_scope

    principal = authenticate_bridge_client_request(
        request=request,
        session_factory=session_factory,
        operation=resolved_operation,
        task_id=task_id,
        now_fn=now_fn,
        log_allowed=False,
    )

    if required_scope not in BRIDGE_ALLOWED_SCOPES or not principal.has_scope(required_scope):
        raise _deny_bridge_auth(
            client_id=principal.client_id,
            token_id=principal.token_id,
            operation=resolved_operation,
            outcome="denied_insufficient_scope",
            task_id=task_id,
            started=started,
            exc=_insufficient_scope_exception(
                f"Client token lacks required scope '{required_scope}'.",
                required_scope=required_scope,
            ),
        )

    if repo_key is not None and not principal.allows_repo(repo_key, system_config=system_config):
        raise _deny_bridge_auth(
            client_id=principal.client_id,
            token_id=principal.token_id,
            operation=resolved_operation,
            outcome="denied_forbidden_repository",
            task_id=task_id,
            started=started,
            exc=_insufficient_scope_exception(
                f"Repository '{repo_key}' is not authorized for this client token."
            ),
        )

    log_bridge_auth_event(
        client_id=principal.client_id,
        token_id=principal.token_id,
        operation=resolved_operation,
        outcome="allowed",
        task_id=task_id,
        duration_ms=(time.perf_counter() - started) * 1000.0,
    )
    return principal


def authorize_principal_repo(
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    repo_key: str,
    operation: str,
    task_id: str | None = None,
) -> None:
    """Enforce repository grant checks after parsing request arguments or persisted task state."""
    started = time.perf_counter()
    allowed = principal.allows_repo(repo_key, system_config=system_config)
    duration_ms = (time.perf_counter() - started) * 1000.0
    if not allowed:
        log_bridge_auth_event(
            client_id=principal.client_id,
            token_id=principal.token_id,
            operation=operation,
            outcome="denied_forbidden_repository",
            task_id=task_id,
            duration_ms=duration_ms,
        )
        raise _insufficient_scope_exception(
            f"Repository '{repo_key}' is not authorized for this client token."
        )
    log_bridge_auth_event(
        client_id=principal.client_id,
        token_id=principal.token_id,
        operation=operation,
        outcome="allowed",
        task_id=task_id,
        duration_ms=duration_ms,
    )
