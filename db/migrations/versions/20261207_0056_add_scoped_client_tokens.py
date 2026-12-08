"""Add scoped client tokens table for bridge authentication."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261207_0056"
down_revision = "20261031_0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create scoped_client_tokens persistence."""
    op.create_table(
        "scoped_client_tokens",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("client_id", sa.String(length=128), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("repo_keys", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(length=255), nullable=True),
        sa.Column("rotated_from_token_id", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "client_id <> ''",
            name=op.f("ck_scoped_client_tokens_client_id_nonempty"),
        ),
        sa.CheckConstraint(
            "token_digest <> ''",
            name=op.f("ck_scoped_client_tokens_token_digest_nonempty"),
        ),
        sa.ForeignKeyConstraint(
            ["rotated_from_token_id"],
            ["scoped_client_tokens.id"],
            name=op.f("fk_scoped_client_tokens_rotated_from_token_id_scoped_client_tokens"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scoped_client_tokens")),
        sa.UniqueConstraint("token_digest", name="uq_scoped_client_tokens_token_digest"),
    )
    op.create_index(
        "ix_scoped_client_tokens_client_id",
        "scoped_client_tokens",
        ["client_id"],
        unique=False,
    )
    op.create_index(
        "ix_scoped_client_tokens_expires_at",
        "scoped_client_tokens",
        ["expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_scoped_client_tokens_revoked_at",
        "scoped_client_tokens",
        ["revoked_at"],
        unique=False,
    )
    op.create_index(
        "ix_scoped_client_tokens_rotated_from_token_id",
        "scoped_client_tokens",
        ["rotated_from_token_id"],
        unique=False,
    )


def downgrade() -> None:
    """Drop scoped_client_tokens persistence."""
    op.drop_index(
        "ix_scoped_client_tokens_rotated_from_token_id",
        table_name="scoped_client_tokens",
    )
    op.drop_index("ix_scoped_client_tokens_revoked_at", table_name="scoped_client_tokens")
    op.drop_index("ix_scoped_client_tokens_expires_at", table_name="scoped_client_tokens")
    op.drop_index("ix_scoped_client_tokens_client_id", table_name="scoped_client_tokens")
    op.drop_table("scoped_client_tokens")
