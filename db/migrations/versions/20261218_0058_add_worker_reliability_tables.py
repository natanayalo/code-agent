"""Add worker reliability telemetry, snapshot, review, and benchmark pair tables.

Revision ID: 20261218_0058
Revises: 20261208_0057
Create Date: 2026-12-18 12:00:00+00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "20261218_0058"
down_revision = "20261208_0057"
branch_labels = None
depends_on = None

_PROPOSAL_TYPE_CHECK_OLD = "proposal_type IN ('scout', 'reflection')"
_PROPOSAL_TYPE_CHECK_NEW = "proposal_type IN ('scout', 'reflection', 'worker_reliability')"
_TRAFFIC_SOURCE_CHECK = "traffic_source IN ('live', 'benchmark')"
_COST_UNIT_CHECK = "cost_unit IN ('usd', 'standard_credits', 'unknown')"
_CANONICAL_STAGE_CHECK = (
    "stage IN ('scout', 'investigation', 'coding', 'verification', 'review', 'other')"
)
_BASELINE_COST_UNIT_CHECK = "baseline_cost_unit IN ('usd', 'standard_credits', 'unknown')"
_CANDIDATE_COST_UNIT_CHECK = "candidate_cost_unit IN ('usd', 'standard_credits', 'unknown')"


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )


def _create_worker_attempt_usage() -> None:
    op.create_table(
        "worker_attempt_usage",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("attempt_id", sa.String(length=128), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("worker_run_id", sa.String(length=36), nullable=True),
        sa.Column("invocation_id", sa.String(length=64), nullable=True),
        sa.Column("attempt_number", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("worker_type", sa.String(length=64), nullable=False),
        sa.Column("stage", sa.String(length=13), nullable=False),
        sa.Column("traffic_source", sa.String(length=9), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("reasoning_effort", sa.String(length=64), nullable=True),
        sa.Column("termination_reason", sa.String(length=128), nullable=True),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("usage_available", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cost_unit", sa.String(length=16), nullable=False),
        sa.Column("pricing_version", sa.String(length=64), nullable=True),
        sa.Column("billed_usd", sa.Float(), nullable=True),
        sa.Column("estimated_credits", sa.Float(), nullable=True),
        sa.Column("input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("cached_input_tokens", sa.BigInteger(), nullable=True),
        sa.Column("output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("reasoning_output_tokens", sa.BigInteger(), nullable=True),
        sa.Column("total_tokens", sa.BigInteger(), nullable=True),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("metadata_payload", sa.JSON(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            _CANONICAL_STAGE_CHECK,
            name=op.f("ck_worker_attempt_usage_canonical_stage"),
        ),
        sa.CheckConstraint(
            _TRAFFIC_SOURCE_CHECK,
            name=op.f("ck_worker_attempt_usage_traffic_source"),
        ),
        sa.CheckConstraint(
            _COST_UNIT_CHECK,
            name=op.f("ck_worker_attempt_usage_cost_unit"),
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name=op.f("fk_worker_attempt_usage_task_id_tasks"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["worker_run_id"],
            ["worker_runs.id"],
            name=op.f("fk_worker_attempt_usage_worker_run_id_worker_runs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_worker_attempt_usage")),
        sa.UniqueConstraint("attempt_id", name=op.f("uq_worker_attempt_usage_attempt_id")),
    )


def _index_worker_attempt_usage() -> None:
    op.create_index(
        "ix_worker_attempt_usage_task_stage",
        "worker_attempt_usage",
        ["task_id", "stage"],
    )
    op.create_index(
        "ix_worker_attempt_usage_run_id",
        "worker_attempt_usage",
        ["worker_run_id"],
    )
    op.create_index(
        "ix_worker_attempt_usage_source_recorded",
        "worker_attempt_usage",
        ["traffic_source", "recorded_at"],
    )
    op.create_index(
        "ix_worker_attempt_usage_provider_source",
        "worker_attempt_usage",
        ["worker_type", "traffic_source"],
    )


def _create_worker_reliability_snapshots() -> None:
    op.create_table(
        "worker_reliability_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("comparison_version", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("checkpoint", sa.Integer(), nullable=True),
        sa.Column("decision_status", sa.String(length=64), nullable=False),
        sa.Column("evidence_digest", sa.String(length=64), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("is_latest_good", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_worker_reliability_snapshots")),
    )
    op.create_index(
        "ix_worker_reliability_snapshots_version_computed",
        "worker_reliability_snapshots",
        ["comparison_version", "computed_at"],
    )
    op.create_index(
        "ix_worker_reliability_snapshots_status_computed",
        "worker_reliability_snapshots",
        ["status", "computed_at"],
    )


def _create_worker_reliability_reviews() -> None:
    op.create_table(
        "worker_reliability_reviews",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("comparison_version", sa.String(length=64), nullable=False),
        sa.Column("checkpoint", sa.Integer(), nullable=False),
        sa.Column("snapshot_id", sa.String(length=36), nullable=True),
        sa.Column("proposal_id", sa.String(length=36), nullable=True),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("recommendation_payload", sa.JSON(), nullable=True),
        sa.Column(
            "claimed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            ["proposals.id"],
            name=op.f("fk_worker_reliability_reviews_proposal_id_proposals"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["worker_reliability_snapshots.id"],
            name=op.f("fk_worker_reliability_reviews_snapshot_id_worker_reliability_snapshots"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name=op.f("fk_worker_reliability_reviews_task_id_tasks"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_worker_reliability_reviews")),
        sa.UniqueConstraint(
            "comparison_version",
            "checkpoint",
            name="uq_worker_reliability_review_cohort_checkpoint",
        ),
    )
    op.create_index(
        "ix_worker_reliability_reviews_status",
        "worker_reliability_reviews",
        ["status"],
    )


def _create_benchmark_pair_outcomes() -> None:
    op.create_table(
        "benchmark_pair_outcomes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("batch_id", sa.String(length=64), nullable=False),
        sa.Column("pair_group", sa.String(length=128), nullable=False),
        sa.Column("comparison_version", sa.String(length=64), nullable=False),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("task_type", sa.String(length=64), nullable=False),
        sa.Column("mode", sa.String(length=64), nullable=False),
        sa.Column("prompt_sha256", sa.String(length=64), nullable=False),
        sa.Column("baseline_worker", sa.String(length=64), nullable=False),
        sa.Column("candidate_worker", sa.String(length=64), nullable=False),
        sa.Column("is_valid_pair", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("exclusion_reason", sa.String(length=128), nullable=True),
        sa.Column(
            "baseline_verified_delivery",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "candidate_verified_delivery",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("baseline_failure_reason", sa.String(length=128), nullable=True),
        sa.Column("candidate_failure_reason", sa.String(length=128), nullable=True),
        sa.Column("baseline_latency_seconds", sa.Float(), nullable=True),
        sa.Column("candidate_latency_seconds", sa.Float(), nullable=True),
        sa.Column("baseline_cost_value", sa.Float(), nullable=True),
        sa.Column("candidate_cost_value", sa.Float(), nullable=True),
        sa.Column("baseline_cost_unit", sa.String(length=16), nullable=False),
        sa.Column("candidate_cost_unit", sa.String(length=16), nullable=False),
        sa.Column(
            "baseline_usage_available",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "candidate_usage_available",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("evaluator_provider", sa.String(length=64), nullable=True),
        sa.Column("evaluator_model", sa.String(length=128), nullable=True),
        sa.Column("evidence_digest", sa.String(length=64), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("metadata_payload", sa.JSON(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            _BASELINE_COST_UNIT_CHECK,
            name=op.f("ck_benchmark_pair_outcomes_baseline_cost_unit"),
        ),
        sa.CheckConstraint(
            _CANDIDATE_COST_UNIT_CHECK,
            name=op.f("ck_benchmark_pair_outcomes_candidate_cost_unit"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_benchmark_pair_outcomes")),
        sa.UniqueConstraint(
            "batch_id",
            "pair_group",
            name="uq_benchmark_pair_batch_group",
        ),
    )
    op.create_index(
        "ix_benchmark_pair_cohort",
        "benchmark_pair_outcomes",
        ["comparison_version", "recorded_at"],
    )


def upgrade() -> None:
    """Create worker reliability tables and extend proposal_type constraint."""
    _create_worker_attempt_usage()
    _index_worker_attempt_usage()
    _create_worker_reliability_snapshots()
    _create_worker_reliability_reviews()
    _create_benchmark_pair_outcomes()
    with op.batch_alter_table("proposals", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_proposals_proposal_type"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_proposals_proposal_type"),
            _PROPOSAL_TYPE_CHECK_NEW,
        )


def downgrade() -> None:
    """Remove worker reliability tables and restore proposal_type constraint."""
    op.execute(sa.text("DELETE FROM proposals WHERE proposal_type = 'worker_reliability'"))
    with op.batch_alter_table("proposals", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_proposals_proposal_type"), type_="check")
        batch_op.create_check_constraint(
            op.f("ck_proposals_proposal_type"),
            _PROPOSAL_TYPE_CHECK_OLD,
        )

    op.drop_index("ix_benchmark_pair_cohort", table_name="benchmark_pair_outcomes")
    op.drop_table("benchmark_pair_outcomes")

    op.drop_index(
        "ix_worker_reliability_reviews_status",
        table_name="worker_reliability_reviews",
    )
    op.drop_table("worker_reliability_reviews")

    op.drop_index(
        "ix_worker_reliability_snapshots_status_computed",
        table_name="worker_reliability_snapshots",
    )
    op.drop_index(
        "ix_worker_reliability_snapshots_version_computed",
        table_name="worker_reliability_snapshots",
    )
    op.drop_table("worker_reliability_snapshots")

    op.drop_index(
        "ix_worker_attempt_usage_provider_source",
        table_name="worker_attempt_usage",
    )
    op.drop_index(
        "ix_worker_attempt_usage_source_recorded",
        table_name="worker_attempt_usage",
    )
    op.drop_index("ix_worker_attempt_usage_run_id", table_name="worker_attempt_usage")
    op.drop_index("ix_worker_attempt_usage_task_stage", table_name="worker_attempt_usage")
    op.drop_table("worker_attempt_usage")
