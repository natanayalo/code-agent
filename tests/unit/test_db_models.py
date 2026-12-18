"""Unit tests for the initial ORM metadata."""

from __future__ import annotations

import pytest
from sqlalchemy import JSON, DateTime, create_engine
from sqlalchemy import Enum as SQLAlchemyEnum
from sqlalchemy.exc import IntegrityError

import db.models  # noqa: F401
from db.base import Base
from db.enums import (
    ArtifactType,
    ExecutionPlanNodeStatus,
    HumanInteractionHitlMode,
    HumanInteractionStatus,
    HumanInteractionType,
    MemoryProposalCategory,
    MemoryProposalStatus,
    OrchestrationRuntime,
    ProposalStatus,
    ProposalType,
    SessionStatus,
    TaskStatus,
    TimelineEventType,
    WorkerNodeStatus,
    WorkerRunStatus,
    WorkerType,
)

EXPECTED_TABLES = {
    "artifacts",
    "execution_plans",
    "execution_plan_nodes",
    "execution_plan_node_attempts",
    "execution_capacity_permits",
    "human_interactions",
    "inbound_deliveries",
    "memory_admission_decisions",
    "memory_observations",
    "memory_personal",
    "memory_proposals",
    "memory_project",
    "proposals",
    "runtime_cutovers",
    "scoped_client_tokens",
    "sessions",
    "session_states",
    "tasks",
    "temporal_commands",
    "temporal_task_states",
    "task_timeline_events",
    "users",
    "worker_nodes",
    "worker_runs",
    "ephemeral_secret_records",
    "readiness_alert_states",
    "readiness_alert_deliveries",
    "readiness_alert_acknowledgments",
    "webhook_alert_deliveries",
    "worker_attempt_usage",
    "worker_reliability_reviews",
    "worker_reliability_snapshots",
    "benchmark_pair_outcomes",
}


def test_model_metadata_defines_expected_tables() -> None:
    """The ORM metadata contains the initial persistence tables."""
    assert EXPECTED_TABLES == set(Base.metadata.tables)


def test_model_metadata_uses_canonical_enums_for_constrained_columns() -> None:
    """Persisted enum-like columns are backed by explicit SQLAlchemy enum types."""

    expected_columns = {
        ("sessions", "status"): SessionStatus,
        ("tasks", "status"): TaskStatus,
        ("tasks", "chosen_worker"): WorkerType,
        ("tasks", "orchestration_runtime"): OrchestrationRuntime,
        ("worker_nodes", "worker_type"): WorkerType,
        ("worker_nodes", "status"): WorkerNodeStatus,
        ("worker_runs", "worker_type"): WorkerType,
        ("worker_runs", "status"): WorkerRunStatus,
        ("worker_runs", "orchestration_runtime"): OrchestrationRuntime,
        ("artifacts", "artifact_type"): ArtifactType,
        ("human_interactions", "interaction_type"): HumanInteractionType,
        ("human_interactions", "status"): HumanInteractionStatus,
        ("human_interactions", "hitl_mode"): HumanInteractionHitlMode,
        ("memory_proposals", "category"): MemoryProposalCategory,
        ("memory_proposals", "status"): MemoryProposalStatus,
        ("proposals", "status"): ProposalStatus,
        ("proposals", "proposal_type"): ProposalType,
        ("task_timeline_events", "event_type"): TimelineEventType,
        ("execution_plan_nodes", "status"): ExecutionPlanNodeStatus,
    }

    for (table_name, column_name), enum_class in expected_columns.items():
        column_type = Base.metadata.tables[table_name].c[column_name].type
        assert isinstance(column_type, SQLAlchemyEnum)
        assert column_type.enum_class is enum_class
        assert list(column_type.enums) == [member.value for member in enum_class]
        assert not column_type.native_enum
        assert column_type.create_constraint


def test_model_metadata_defines_retention_expiry_column_type() -> None:
    """Retention cleanup needs an explicit timestamp on worker runs."""
    column_type = Base.metadata.tables["worker_runs"].c["retention_expires_at"].type
    assert isinstance(column_type, DateTime)


def test_model_metadata_defines_task_spec_column_type() -> None:
    """TaskSpec generation needs an inspectable JSON contract on tasks."""
    column_type = Base.metadata.tables["tasks"].c["task_spec"].type
    assert isinstance(column_type, JSON)


def test_model_metadata_defines_trace_context_column_type() -> None:
    """Distributed tracing needs a serializable JSON contract on tasks."""
    column_type = Base.metadata.tables["tasks"].c["trace_context"].type
    assert isinstance(column_type, JSON)


def test_model_metadata_defines_runtime_manifest_column_type() -> None:
    """Runtime operating contract metadata needs a JSON column on worker runs."""
    column_type = Base.metadata.tables["worker_runs"].c["runtime_manifest"].type
    assert isinstance(column_type, JSON)


def test_execution_capacity_permits_store_a_fenced_acquisition_token() -> None:
    """Permit release and renewal require more than a reusable logical owner."""
    assert "lease_token" in Base.metadata.tables["execution_capacity_permits"].c


def test_temporal_commands_store_a_task_local_delivery_sequence() -> None:
    """The durable outbox needs a stable order for each task."""
    commands = Base.metadata.tables["temporal_commands"]
    assert "sequence_number" in commands.c
    assert any(
        constraint.name == "uq_temporal_commands_task_sequence"
        for constraint in commands.constraints
    )
    assert "superseded_at" in commands.c


def test_model_metadata_excludes_only_legacy_scheduler_fields() -> None:
    """Temporal-owned retry and capacity leases must survive task lease cleanup."""
    tasks = Base.metadata.tables["tasks"]
    worker_nodes = Base.metadata.tables["worker_nodes"]
    temporal_commands = Base.metadata.tables["temporal_commands"]
    capacity_permits = Base.metadata.tables["execution_capacity_permits"]

    assert {"lease_owner", "lease_expires_at", "next_attempt_at"}.isdisjoint(tasks.c)
    assert {"attempt_count", "max_attempts", "priority", "queue_lane"} <= set(tasks.c.keys())
    assert "current_load" not in worker_nodes.c
    assert "capacity" in worker_nodes.c
    assert "next_attempt_at" in temporal_commands.c
    assert {"lease_owner", "lease_expires_at"} <= set(capacity_permits.c.keys())


def test_model_metadata_enforces_memory_observation_constraints() -> None:
    """Metadata-created DBs should match migration constraints for observations."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    observations = Base.metadata.tables["memory_observations"]
    proposals = Base.metadata.tables["memory_proposals"]
    decisions = Base.metadata.tables["memory_admission_decisions"]

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                observations.insert().values(
                    id="obs-invalid-status",
                    source="worker",
                    event_type="worker_completed",
                    summary="summary",
                    content="content",
                    metadata_payload={},
                    privacy_stripped=False,
                    admission_status="surprising",
                )
            )

    with engine.begin() as connection:
        connection.execute(
            proposals.insert(),
            [
                _proposal_values("proposal-null-1", "key-null-1", None),
                _proposal_values("proposal-null-2", "key-null-2", None),
                _proposal_values("proposal-source-1", "key-source-1", "obs-1"),
            ],
        )
        connection.execute(
            decisions.insert(),
            [
                _decision_values("decision-null-1", "key-null-1", None),
                _decision_values("decision-null-2", "key-null-2", None),
                _decision_values("decision-source-1", "key-source-1", "obs-1"),
            ],
        )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                proposals.insert().values(
                    _proposal_values("proposal-source-2", "key-source-2", "obs-1")
                )
            )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                decisions.insert().values(
                    _decision_values("decision-source-2", "key-source-2", "obs-1")
                )
            )


def _proposal_values(
    proposal_id: str,
    memory_key: str,
    source_observation_id: str | None,
) -> dict[str, object]:
    return {
        "id": proposal_id,
        "category": MemoryProposalCategory.PERSONAL.value,
        "repo_url": None,
        "memory_key": memory_key,
        "value": {},
        "confidence": 1.0,
        "requires_verification": True,
        "status": MemoryProposalStatus.PENDING_REVIEW.value,
        "source_observation_id": source_observation_id,
    }


def _decision_values(
    decision_id: str,
    memory_key: str,
    source_observation_id: str | None,
) -> dict[str, object]:
    return {
        "id": decision_id,
        "category": "personal",
        "memory_key": memory_key,
        "candidate_payload": {},
        "decision": "create",
        "risk_level": "low",
        "reason": "Looks useful.",
        "source_observation_id": source_observation_id,
    }


def test_model_metadata_enforces_scoped_client_token_constraints() -> None:
    """Scoped client token metadata requires non-empty identity and unique digests."""
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)

    tokens = Base.metadata.tables["scoped_client_tokens"]
    assert {"client_id", "token_digest", "scopes", "repo_keys", "expires_at", "revoked_at"} <= set(
        tokens.c.keys()
    )

    with engine.begin() as connection:
        connection.execute(
            tokens.insert().values(
                id="tok-1",
                client_id="hermes-assistant",
                token_digest="a" * 64,
                scopes=["tasks:read"],
                repo_keys=["dummy"],
                expires_at=Base.metadata.tables["tasks"].c.created_at.default.arg(None),
            )
        )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                tokens.insert().values(
                    id="tok-dup-digest",
                    client_id="hermes-assistant",
                    token_digest="a" * 64,
                    scopes=["tasks:read"],
                    repo_keys=["dummy"],
                    expires_at=Base.metadata.tables["tasks"].c.created_at.default.arg(None),
                )
            )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                tokens.insert().values(
                    id="tok-empty-client",
                    client_id="",
                    token_digest="b" * 64,
                    scopes=["tasks:read"],
                    repo_keys=["dummy"],
                    expires_at=Base.metadata.tables["tasks"].c.created_at.default.arg(None),
                )
            )


def test_model_metadata_defines_bridge_attribution_and_delivery_digest() -> None:
    """Tasks accept nullable created_by_client_id and inbound_deliveries accept payload_digest."""
    tasks_col = Base.metadata.tables["tasks"].c["created_by_client_id"]
    assert tasks_col.nullable is True
    assert "ix_tasks_created_by_client_id" in {
        idx.name for idx in Base.metadata.tables["tasks"].indexes
    }

    digest_col = Base.metadata.tables["inbound_deliveries"].c["payload_digest"]
    assert digest_col.nullable is True
