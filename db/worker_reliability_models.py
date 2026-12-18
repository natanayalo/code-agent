"""SQLAlchemy models for worker reliability telemetry, cohorts, snapshots, and reviews."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from db.enums import CanonicalStage, CostUnit, TrafficSource, build_sql_enum

TRAFFIC_SOURCE_ENUM = build_sql_enum(TrafficSource, name="traffic_source")
COST_UNIT_ENUM = build_sql_enum(CostUnit, name="cost_unit")
BASELINE_COST_UNIT_ENUM = build_sql_enum(CostUnit, name="baseline_cost_unit")
CANDIDATE_COST_UNIT_ENUM = build_sql_enum(CostUnit, name="candidate_cost_unit")
CANONICAL_STAGE_ENUM = build_sql_enum(CanonicalStage, name="canonical_stage")


class WorkerAttemptUsage(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Durable per-attempt worker telemetry covering usage, cost unit, and stage identity."""

    __tablename__ = "worker_attempt_usage"
    __table_args__ = (
        UniqueConstraint("attempt_id", name="uq_worker_attempt_usage_attempt_id"),
        Index("ix_worker_attempt_usage_task_stage", "task_id", "stage"),
        Index("ix_worker_attempt_usage_run_id", "worker_run_id"),
        Index("ix_worker_attempt_usage_source_recorded", "traffic_source", "recorded_at"),
        Index("ix_worker_attempt_usage_provider_source", "worker_type", "traffic_source"),
    )

    attempt_id: Mapped[str] = mapped_column(String(128), nullable=False)
    task_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    worker_run_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("worker_runs.id", ondelete="SET NULL"), nullable=True
    )
    invocation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    worker_type: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[CanonicalStage] = mapped_column(
        CANONICAL_STAGE_ENUM, nullable=False, default=CanonicalStage.OTHER
    )
    traffic_source: Mapped[TrafficSource] = mapped_column(
        TRAFFIC_SOURCE_ENUM, nullable=False, default=TrafficSource.LIVE
    )
    model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reasoning_effort: Mapped[str | None] = mapped_column(String(64), nullable=True)
    termination_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    usage_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cost_unit: Mapped[CostUnit] = mapped_column(
        COST_UNIT_ENUM, nullable=False, default=CostUnit.UNKNOWN
    )
    pricing_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    billed_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_credits: Mapped[float | None] = mapped_column(Float, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cached_input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reasoning_output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    metadata_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class WorkerReliabilitySnapshot(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persisted operational + paired-benchmark snapshot under a pinned cohort version."""

    __tablename__ = "worker_reliability_snapshots"
    __table_args__ = (
        Index(
            "ix_worker_reliability_snapshots_version_computed", "comparison_version", "computed_at"
        ),
        Index("ix_worker_reliability_snapshots_status_computed", "status", "computed_at"),
    )

    comparison_version: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready")
    checkpoint: Mapped[int | None] = mapped_column(Integer, nullable=True)
    decision_status: Mapped[str] = mapped_column(String(64), nullable=False, default="collecting")
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    is_latest_good: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class WorkerReliabilityReview(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Deduplication and retry-state ledger keyed by (comparison_version, checkpoint)."""

    __tablename__ = "worker_reliability_reviews"
    __table_args__ = (
        UniqueConstraint(
            "comparison_version",
            "checkpoint",
            name="uq_worker_reliability_review_cohort_checkpoint",
        ),
        Index("ix_worker_reliability_reviews_status", "status"),
    )

    comparison_version: Mapped[str] = mapped_column(String(64), nullable=False)
    checkpoint: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("worker_reliability_snapshots.id", ondelete="SET NULL"),
        nullable=True,
    )
    proposal_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("proposals.id", ondelete="SET NULL"),
        nullable=True,
    )
    task_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("tasks.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="claimed")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    recommendation_payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BenchmarkPairOutcome(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Sanitized matched-pair benchmark result imported from isolated execution."""

    __tablename__ = "benchmark_pair_outcomes"
    __table_args__ = (
        UniqueConstraint(
            "batch_id",
            "pair_group",
            name="uq_benchmark_pair_batch_group",
        ),
        Index("ix_benchmark_pair_cohort", "comparison_version", "recorded_at"),
    )

    batch_id: Mapped[str] = mapped_column(String(64), nullable=False)
    pair_group: Mapped[str] = mapped_column(String(128), nullable=False)
    comparison_version: Mapped[str] = mapped_column(String(64), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False)
    mode: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    baseline_worker: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_worker: Mapped[str] = mapped_column(String(64), nullable=False)
    is_valid_pair: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    exclusion_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    baseline_verified_delivery: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    candidate_verified_delivery: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    baseline_failure_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    candidate_failure_reason: Mapped[str | None] = mapped_column(String(128), nullable=True)
    baseline_latency_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    candidate_latency_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    baseline_cost_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    candidate_cost_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    baseline_cost_unit: Mapped[CostUnit] = mapped_column(
        BASELINE_COST_UNIT_ENUM, nullable=False, default=CostUnit.UNKNOWN
    )
    candidate_cost_unit: Mapped[CostUnit] = mapped_column(
        CANDIDATE_COST_UNIT_ENUM, nullable=False, default=CostUnit.UNKNOWN
    )
    baseline_usage_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    candidate_usage_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    evaluator_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evaluator_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    evidence_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    metadata_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
