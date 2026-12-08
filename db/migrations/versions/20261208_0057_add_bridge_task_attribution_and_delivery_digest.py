"""Add created_by_client_id on tasks and payload_digest on inbound_deliveries."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261208_0057"
down_revision = "20261207_0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable bridge attribution on tasks and payload digest on inbound_deliveries."""
    with op.batch_alter_table("tasks") as batch_op:
        batch_op.add_column(sa.Column("created_by_client_id", sa.String(length=128), nullable=True))
        batch_op.create_index("ix_tasks_created_by_client_id", ["created_by_client_id"])

    with op.batch_alter_table("inbound_deliveries") as batch_op:
        batch_op.add_column(sa.Column("payload_digest", sa.String(length=64), nullable=True))


def downgrade() -> None:
    """Remove bridge attribution and inbound delivery payload digest columns."""
    with op.batch_alter_table("inbound_deliveries") as batch_op:
        batch_op.drop_column("payload_digest")

    with op.batch_alter_table("tasks") as batch_op:
        batch_op.drop_index("ix_tasks_created_by_client_id")
        batch_op.drop_column("created_by_client_id")
