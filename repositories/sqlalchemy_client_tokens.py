"""SQLAlchemy repository for scoped bridge client tokens."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.base import generate_uuid
from db.client_token_models import ScopedClientToken


class ScopedClientTokenAlreadyRevokedError(ValueError):
    """Raised when rotating a token that has already been revoked."""


def utc_aware(value: datetime) -> datetime:
    """Normalize SQLite naive timestamps to UTC-aware datetimes."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class ScopedClientTokenRepository:
    """Persist, query, revoke, and rotate scoped client tokens."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def create(
        self,
        *,
        client_id: str,
        token_digest: str,
        scopes: list[str],
        repo_keys: list[str],
        expires_at: datetime,
        rotated_from_token_id: str | None = None,
        token_id: str | None = None,
    ) -> ScopedClientToken:
        """Persist a new scoped client token record containing only its digest."""
        record = ScopedClientToken(
            id=token_id or generate_uuid(),
            client_id=client_id,
            token_digest=token_digest,
            scopes=list(scopes),
            repo_keys=list(repo_keys),
            expires_at=utc_aware(expires_at),
            rotated_from_token_id=rotated_from_token_id,
        )
        self.session.add(record)
        self.session.flush()
        return record

    def get(self, token_id: str) -> ScopedClientToken | None:
        """Fetch a token record by primary key."""
        return self.session.get(ScopedClientToken, token_id)

    def get_by_digest(self, token_digest: str) -> ScopedClientToken | None:
        """Fetch a token record by its SHA-256 token digest."""
        statement = select(ScopedClientToken).where(ScopedClientToken.token_digest == token_digest)
        return self.session.scalar(statement)

    def list_tokens(
        self,
        *,
        client_id: str | None = None,
        include_revoked: bool = True,
    ) -> list[ScopedClientToken]:
        """List persisted client token metadata ordered newest-first."""
        statement = select(ScopedClientToken).order_by(
            ScopedClientToken.created_at.desc(),
            ScopedClientToken.id.desc(),
        )
        if client_id is not None:
            statement = statement.where(ScopedClientToken.client_id == client_id)
        if not include_revoked:
            statement = statement.where(ScopedClientToken.revoked_at.is_(None))
        return list(self.session.scalars(statement))

    def revoke(
        self,
        token_id: str,
        *,
        revoked_at: datetime,
        reason: str | None = None,
    ) -> tuple[ScopedClientToken, bool] | None:
        """Revoke a token idempotently while retaining its persisted audit row."""
        record = self.session.scalar(
            select(ScopedClientToken).where(ScopedClientToken.id == token_id).with_for_update()
        )
        if record is None:
            return None
        if record.revoked_at is not None:
            return record, False
        record.revoked_at = utc_aware(revoked_at)
        record.revoked_reason = reason
        self.session.flush()
        return record, True

    def rotate(
        self,
        token_id: str,
        *,
        new_token_digest: str,
        expires_at: datetime,
        rotated_at: datetime,
        scopes: list[str] | None = None,
        repo_keys: list[str] | None = None,
        reason: str = "rotated",
        new_token_id: str | None = None,
    ) -> tuple[ScopedClientToken, ScopedClientToken] | None:
        """Atomically revoke an unrevoked token and mint its replacement for the same client."""
        old_record = self.session.scalar(
            select(ScopedClientToken).where(ScopedClientToken.id == token_id).with_for_update()
        )
        if old_record is None:
            return None
        if old_record.revoked_at is not None:
            raise ScopedClientTokenAlreadyRevokedError(
                f"Token '{token_id}' is already revoked and cannot be rotated."
            )

        effective_rotated_at = utc_aware(rotated_at)
        old_record.revoked_at = effective_rotated_at
        old_record.revoked_reason = reason

        new_record = ScopedClientToken(
            id=new_token_id or generate_uuid(),
            client_id=old_record.client_id,
            token_digest=new_token_digest,
            scopes=list(scopes) if scopes is not None else list(old_record.scopes),
            repo_keys=list(repo_keys) if repo_keys is not None else list(old_record.repo_keys),
            expires_at=utc_aware(expires_at),
            rotated_from_token_id=old_record.id,
        )
        self.session.add(new_record)
        self.session.flush()
        return old_record, new_record
