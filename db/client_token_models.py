"""Durable metadata and digest persistence for scoped bridge client tokens."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ScopedClientToken(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persisted metadata and SHA-256 digest for one scoped bridge client token."""

    __tablename__ = "scoped_client_tokens"
    __table_args__ = (
        CheckConstraint("client_id <> ''", name="client_id_nonempty"),
        CheckConstraint("token_digest <> ''", name="token_digest_nonempty"),
        UniqueConstraint("token_digest", name="uq_scoped_client_tokens_token_digest"),
        Index("ix_scoped_client_tokens_client_id", "client_id"),
        Index("ix_scoped_client_tokens_expires_at", "expires_at"),
        Index("ix_scoped_client_tokens_revoked_at", "revoked_at"),
        Index("ix_scoped_client_tokens_rotated_from_token_id", "rotated_from_token_id"),
    )

    client_id: Mapped[str] = mapped_column(String(128), nullable=False)
    token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    repo_keys: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rotated_from_token_id: Mapped[str | None] = mapped_column(
        ForeignKey("scoped_client_tokens.id", ondelete="SET NULL"),
        nullable=True,
    )
