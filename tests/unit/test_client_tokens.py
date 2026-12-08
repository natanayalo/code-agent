"""Unit tests for scoped client token validation, lifecycle, and bearer auth boundary."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from starlette.datastructures import Headers

from apps.api.client_token_auth import (
    authenticate_and_authorize_request,
    authorize_principal_repo,
    extract_bearer_token,
    has_bearer_authorization,
)
from apps.api.client_tokens import (
    DEFAULT_TOKEN_TTL_DAYS,
    MAX_TOKEN_TTL_DAYS,
    ClientTokenNotFoundError,
    ClientTokenStateError,
    ClientTokenValidationError,
    generate_opaque_token,
    hash_client_token,
    inspect_client_token,
    list_client_tokens,
    mint_client_token,
    resolve_expiry,
    revoke_client_token,
    rotate_client_token,
    validate_client_id,
    validate_repo_keys,
    validate_scopes,
)
from apps.api.config import SystemConfig
from db.base import Base
from repositories import (
    ScopedClientTokenAlreadyRevokedError,
    ScopedClientTokenRepository,
    create_engine_from_url,
    create_session_factory,
    session_scope,
)


def _sqlite_session_factory():
    engine = create_engine_from_url(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


def _system_config(*keys: str) -> SystemConfig:
    return SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={key: f"https://example.com/{key}.git" for key in keys},
    )


def _fake_request(headers: dict[str, str] | Headers) -> SimpleNamespace:
    return SimpleNamespace(headers=headers)


def test_opaque_token_and_digest_generation() -> None:
    """Generated tokens are high-entropy opaque strings distinct from their SHA-256 digests."""
    token = generate_opaque_token()
    digest = hash_client_token(token)
    assert token.startswith("catok_")
    assert len(token) >= 40
    assert len(digest) == 64
    assert digest != token
    assert token not in digest


def test_validate_client_id() -> None:
    """Client IDs must be bounded ASCII identifiers without whitespace or control chars."""
    assert validate_client_id(" hermes-assistant ") == "hermes-assistant"
    assert validate_client_id("client.v1:ops_01") == "client.v1:ops_01"
    for invalid in ("", "   ", "-leading-dash", "has space", "bad/slash", "x" * 129):
        with pytest.raises(ClientTokenValidationError):
            validate_client_id(invalid)


def test_validate_scopes_enforces_exact_allowlist_and_forbidden_scopes() -> None:
    """Only tasks:read, tasks:submit, and tasks:cancel are accepted."""
    assert validate_scopes(["tasks:cancel", "tasks:read", "tasks:read"]) == [
        "tasks:cancel",
        "tasks:read",
    ]
    for bad_scopes in (
        [],
        [""],
        ["approvals:decide"],
        ["schedules:write"],
        ["schedules:read"],
        ["tasks:read", "tasks:admin"],
        ["unknown:scope"],
    ):
        with pytest.raises(ClientTokenValidationError):
            validate_scopes(bad_scopes)


def test_validate_repo_keys_requires_explicit_configured_keys() -> None:
    """Empty, wildcard, and unconfigured repo keys fail closed."""
    registry = {"dummy": "https://example.com/dummy.git", "other": "https://example.com/other.git"}
    assert validate_repo_keys(["other", "dummy", "dummy"], allowed_repos=registry) == [
        "dummy",
        "other",
    ]
    for bad_repos in ([], [" "], ["*"], ["missing"], ["dummy", "missing"]):
        with pytest.raises(ClientTokenValidationError):
            validate_repo_keys(bad_repos, allowed_repos=registry)
    with pytest.raises(ClientTokenValidationError, match="CODE_AGENT_ALLOWED_REPOS"):
        validate_repo_keys(["dummy"], allowed_repos={})


def test_resolve_expiry_defaults_to_30_days_and_rejects_invalid_ttls() -> None:
    """Default TTL is 30 days; non-positive, boolean, and excessive TTLs fail closed."""
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    assert resolve_expiry(now=now) == now + timedelta(days=DEFAULT_TOKEN_TTL_DAYS)
    assert resolve_expiry(now=now, ttl=timedelta(minutes=5)) == now + timedelta(minutes=5)

    for invalid_days in (0, -1, MAX_TOKEN_TTL_DAYS + 1, True):
        with pytest.raises(ClientTokenValidationError):
            resolve_expiry(now=now, ttl_days=invalid_days)  # type: ignore[arg-type]
    for invalid_ttl in (timedelta(seconds=0), timedelta(seconds=-10), timedelta(days=4000)):
        with pytest.raises(ClientTokenValidationError):
            resolve_expiry(now=now, ttl=invalid_ttl)


def test_mint_inspect_and_list_store_digest_only_and_reveal_once() -> None:
    """Persisted DB rows hold only SHA-256 digests and inspect never leaks token or digest."""
    factory = _sqlite_session_factory()
    cfg = _system_config("dummy", "main")
    fixed_now = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)

    minted = mint_client_token(
        factory,
        client_id="hermes-assistant",
        scopes=["tasks:read", "tasks:submit"],
        repo_keys=["dummy"],
        system_config=cfg,
        now_fn=lambda: fixed_now,
    )
    assert minted.token.startswith("catok_")
    assert minted.metadata.client_id == "hermes-assistant"
    assert minted.metadata.status == "active"
    assert minted.metadata.scopes == ("tasks:read", "tasks:submit")
    assert minted.metadata.repo_keys == ("dummy",)
    assert minted.metadata.expires_at == fixed_now + timedelta(days=30)

    with session_scope(factory) as session:
        row = ScopedClientTokenRepository(session).get(minted.metadata.token_id)
        assert row is not None
        assert row.token_digest == hash_client_token(minted.token)
        assert row.token_digest != minted.token

    viewed = inspect_client_token(
        factory, token_id=minted.metadata.token_id, now_fn=lambda: fixed_now
    )
    dumped = viewed.model_dump(mode="json")
    assert minted.token not in str(dumped)
    assert hash_client_token(minted.token) not in str(dumped)
    assert "token_digest" not in dumped

    expired_view = inspect_client_token(
        factory,
        token_id=minted.metadata.token_id,
        now_fn=lambda: fixed_now + timedelta(days=30),
    )
    assert expired_view.status == "expired"
    assert len(list_client_tokens(factory, client_id="hermes-assistant")) == 1
    assert list_client_tokens(factory, client_id="other") == []

    with pytest.raises(ClientTokenNotFoundError):
        inspect_client_token(factory, token_id="missing-id")


def test_revoke_and_rotate_preserve_audit_history_and_client_identity() -> None:
    """Revocation is idempotent; rotation revokes old token, links lineage, and keeps client_id."""
    factory = _sqlite_session_factory()
    cfg = _system_config("dummy", "second")
    t0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    t2 = t0 + timedelta(hours=2)

    minted = mint_client_token(
        factory,
        client_id="hermes-assistant",
        scopes=["tasks:read"],
        repo_keys=["dummy"],
        system_config=cfg,
        now_fn=lambda: t0,
    )
    rotated = rotate_client_token(
        factory,
        token_id=minted.metadata.token_id,
        system_config=cfg,
        scopes=["tasks:read", "tasks:cancel"],
        repo_keys=["dummy", "second"],
        now_fn=lambda: t1,
    )
    assert rotated.token != minted.token
    assert rotated.metadata.client_id == "hermes-assistant"
    assert rotated.metadata.rotated_from_token_id == minted.metadata.token_id
    assert rotated.rotated_from_token is not None
    assert rotated.rotated_from_token.status == "revoked"
    assert rotated.rotated_from_token.revoked_reason == "rotated"

    # Rotating an already-revoked token is rejected.
    with pytest.raises(ClientTokenStateError):
        rotate_client_token(
            factory,
            token_id=minted.metadata.token_id,
            system_config=cfg,
            now_fn=lambda: t2,
        )

    # Idempotent revoke preserves original timestamp and reason and retains history.
    revoked_view, changed = revoke_client_token(
        factory,
        token_id=minted.metadata.token_id,
        reason="second_attempt",
        now_fn=lambda: t2,
    )
    assert not changed
    assert revoked_view.revoked_at == t1
    assert revoked_view.revoked_reason == "rotated"

    # Active or unrevoked-expired replacement can be rotated; unknown token raises not-found.
    rotated_expired = rotate_client_token(
        factory,
        token_id=rotated.metadata.token_id,
        system_config=cfg,
        now_fn=lambda: t1 + timedelta(days=31),
    )
    assert rotated_expired.metadata.client_id == "hermes-assistant"
    assert rotated_expired.metadata.scopes == ("tasks:cancel", "tasks:read")
    assert len(list_client_tokens(factory, client_id="hermes-assistant", include_revoked=True)) == 3
    assert (
        len(list_client_tokens(factory, client_id="hermes-assistant", include_revoked=False)) == 1
    )

    with pytest.raises(ClientTokenNotFoundError):
        revoke_client_token(factory, token_id="missing")
    with pytest.raises(ClientTokenNotFoundError):
        rotate_client_token(factory, token_id="missing", system_config=cfg)
    with pytest.raises(ClientTokenValidationError):
        revoke_client_token(factory, token_id=rotated_expired.metadata.token_id, reason="x" * 256)
    with pytest.raises(ClientTokenValidationError):
        rotate_client_token(
            factory,
            token_id=rotated_expired.metadata.token_id,
            system_config=cfg,
            reason="x" * 256,
        )


def test_extract_bearer_token_and_scheme_detection() -> None:
    """Header parser handles missing, multiple, malformed, and valid Bearer headers."""
    assert extract_bearer_token({}) == (None, "denied_missing_header")
    assert extract_bearer_token({"authorization": "Basic abc"}) == (None, "denied_malformed_header")
    assert extract_bearer_token({"Authorization": "Bearer"}) == (None, "denied_malformed_header")
    assert extract_bearer_token({"Authorization": "Bearer short"}) == (
        None,
        "denied_malformed_token",
    )
    multi = Headers(
        raw=[
            (b"authorization", b"Bearer aaaaaaaaaaaaaaaa"),
            (b"authorization", b"Bearer bbbbbbbbbbbbbbbb"),
        ]
    )
    assert extract_bearer_token(multi) == (None, "denied_multiple_auth_headers")
    assert extract_bearer_token({"authorization": "Bearer " + "x" * 24}) == (
        "x" * 24,
        "ok",
    )
    assert has_bearer_authorization(_fake_request(multi)) is True
    assert has_bearer_authorization(_fake_request({"Authorization": "Basic abc"})) is False
    assert has_bearer_authorization(_fake_request({})) is False


def test_authenticate_and_authorize_scope_checks() -> None:
    """Bearer auth enforces scope grants and fails closed on missing scopes."""
    factory = _sqlite_session_factory()
    cfg = _system_config("dummy", "other")
    t0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)

    minted = mint_client_token(
        factory,
        client_id="hermes-assistant",
        scopes=["tasks:read"],
        repo_keys=["dummy"],
        system_config=cfg,
        ttl=timedelta(hours=2),
        now_fn=lambda: t0,
    )
    req = _fake_request({"Authorization": f"Bearer {minted.token}"})

    principal = authenticate_and_authorize_request(
        request=req,  # type: ignore[arg-type]
        session_factory=factory,
        system_config=cfg,
        required_scope="tasks:read",
        operation="get_task",
        repo_key="dummy",
        task_id="task-123",
        now_fn=lambda: t0 + timedelta(minutes=10),
    )
    assert principal.client_id == "hermes-assistant"
    assert principal.authorized_repo_keys(cfg) == frozenset({"dummy"})
    assert principal.allows_repo("dummy", system_config=cfg)
    assert not principal.allows_repo("other", system_config=cfg)

    with pytest.raises(HTTPException) as scope_exc:
        authenticate_and_authorize_request(
            request=req,  # type: ignore[arg-type]
            session_factory=factory,
            system_config=cfg,
            required_scope="tasks:submit",
            operation="submit_task",
            now_fn=lambda: t0 + timedelta(minutes=10),
        )
    assert scope_exc.value.status_code == 403
    assert scope_exc.value.detail == {
        "code": "insufficient_scope",
        "message": "Client token lacks required scope 'tasks:submit'.",
    }


def test_authorize_repo_and_audit_logging(caplog: pytest.LogCaptureFixture) -> None:
    """Repo enforcement tracks live config changes and audit logs omit secret material."""
    caplog.set_level(logging.INFO, logger="apps.api.client_tokens")
    factory = _sqlite_session_factory()
    cfg = _system_config("dummy", "other")
    t0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)

    minted = mint_client_token(
        factory,
        client_id="hermes-assistant",
        scopes=["tasks:read"],
        repo_keys=["dummy"],
        system_config=cfg,
        ttl=timedelta(hours=2),
        now_fn=lambda: t0,
    )
    req = _fake_request({"Authorization": f"Bearer {minted.token}"})
    principal = authenticate_and_authorize_request(
        request=req,  # type: ignore[arg-type]
        session_factory=factory,
        system_config=cfg,
        required_scope="tasks:read",
        operation="get_task",
        repo_key="dummy",
        task_id="task-123",
        now_fn=lambda: t0 + timedelta(minutes=10),
    )

    authorize_principal_repo(
        principal=principal,
        system_config=cfg,
        repo_key="dummy",
        operation="get_task",
        task_id="task-123",
    )
    with pytest.raises(HTTPException) as repo_exc:
        authorize_principal_repo(
            principal=principal,
            system_config=cfg,
            repo_key="other",
            operation="get_task",
            task_id="task-123",
        )
    assert repo_exc.value.status_code == 403

    with pytest.raises(HTTPException) as removed_repo_exc:
        authenticate_and_authorize_request(
            request=req,  # type: ignore[arg-type]
            session_factory=factory,
            system_config=_system_config("other"),
            required_scope="tasks:read",
            repo_key="dummy",
            now_fn=lambda: t0 + timedelta(minutes=10),
        )
    assert removed_repo_exc.value.status_code == 403

    log_text = caplog.text
    assert "client_id=hermes-assistant" in log_text
    assert "operation=get_task" in log_text
    assert "outcome=allowed" in log_text
    assert "task_id=task-123" in log_text
    assert "duration_ms=" in log_text
    assert minted.token not in log_text
    assert hash_client_token(minted.token) not in log_text


def test_repository_rotate_missing_and_revoked_guards() -> None:
    """Repository rotate returns None for missing IDs and rejects already-revoked tokens."""
    factory = _sqlite_session_factory()
    now = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
    with session_scope(factory) as session:
        repo = ScopedClientTokenRepository(session)
        assert (
            repo.rotate(
                "missing",
                new_token_digest="b" * 64,
                expires_at=now + timedelta(days=30),
                rotated_at=now,
            )
            is None
        )
        created = repo.create(
            client_id="hermes-assistant",
            token_digest="a" * 64,
            scopes=["tasks:read"],
            repo_keys=["dummy"],
            expires_at=now + timedelta(days=30),
        )
        repo.revoke(created.id, revoked_at=now, reason="test")
        with pytest.raises(ScopedClientTokenAlreadyRevokedError):
            repo.rotate(
                created.id,
                new_token_digest="c" * 64,
                expires_at=now + timedelta(days=30),
                rotated_at=now,
            )


def test_authenticate_rejects_expired_revoked_missing_and_unknown_tokens(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing, unknown, expired, and immediately revoked tokens fail with 401 invalid_token."""
    caplog.set_level(logging.INFO, logger="apps.api.client_tokens")
    factory = _sqlite_session_factory()
    cfg = _system_config("dummy")
    t0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)

    minted = mint_client_token(
        factory,
        client_id="hermes-assistant",
        scopes=["tasks:read"],
        repo_keys=["dummy"],
        system_config=cfg,
        ttl=timedelta(hours=2),
        now_fn=lambda: t0,
    )
    req = _fake_request({"Authorization": f"Bearer {minted.token}"})

    with pytest.raises(HTTPException) as expired_exc:
        authenticate_and_authorize_request(
            request=req,  # type: ignore[arg-type]
            session_factory=factory,
            system_config=cfg,
            required_scope="tasks:read",
            now_fn=lambda: t0 + timedelta(hours=2),
        )
    assert expired_exc.value.status_code == 401
    assert expired_exc.value.detail["code"] == "invalid_token"

    for bad_headers in ({}, {"Authorization": f"Bearer catok_{'z' * 40}"}):
        with pytest.raises(HTTPException) as exc_info:
            authenticate_and_authorize_request(
                request=_fake_request(bad_headers),  # type: ignore[arg-type]
                session_factory=factory,
                system_config=cfg,
                required_scope="tasks:read",
                now_fn=lambda: t0,
            )
        assert exc_info.value.status_code == 401

    revoke_client_token(factory, token_id=minted.metadata.token_id, now_fn=lambda: t0)
    with pytest.raises(HTTPException) as revoked_exc:
        authenticate_and_authorize_request(
            request=req,  # type: ignore[arg-type]
            session_factory=factory,
            system_config=cfg,
            required_scope="tasks:read",
            now_fn=lambda: t0 + timedelta(minutes=10),
        )
    assert revoked_exc.value.status_code == 401
    assert "outcome=denied_revoked" in caplog.text
    assert minted.token not in caplog.text
