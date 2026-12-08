"""Execution-path persistence service for the T-044 HTTP vertical slice."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from anyio import to_thread
from sqlalchemy.orm import Session, sessionmaker

from apps.observability import bind_current_trace_context
from db.enums import TaskStatus
from db.models import Task as _Task
from orchestrator import (
    execution_improvement_proposal_service,
    execution_interaction_service,
    execution_outcome_service,
    execution_proposal_service,
    execution_retention_service,
    execution_snapshot_service,
    execution_submission_service,
    execution_worker_service,
    operational_health,
)
from orchestrator import (
    execution_policy as _execution_policy_module,
)
from orchestrator.brain import OrchestratorBrain
from orchestrator.execution_policy import (
    _apply_execution_budget_policy,
    _deep_merge,
    _sanitize_submission_constraints,
    _validate_callback_url,
    shutdown_callback_dns_executor,
    validate_callback_url,
)
from orchestrator.execution_serialization import (
    _approval_constraints_payload,
    _artifact_type_for_persistence,
    _enum_value,
    _get_trace_id_from_context,
    _review_result_artifact_entry,
    _serialize_review_result,
    _serialize_verification_report,
    _to_json_compatible,
    _workspace_id_from_artifacts,
)
from orchestrator.execution_tracing import (
    _clear_tracing_config_cache,
    _get_phoenix_url,
    _get_project_id,
    _get_tracing_config,
    bootstrap_phoenix_project_id,
)
from orchestrator.execution_types import (
    ApprovalDecisionResult,
    ArtifactSnapshot,
    CreateTaskOutcome,
    DeliveryKey,
    DeliveryPayloadConflictError,
    ExecutionModel,
    HumanInteractionSnapshot,
    InteractionInboxCard,
    InteractionResponse,
    OperationalMetrics,
    PersonalMemorySnapshot,
    PersonalMemoryUpsertRequest,
    ProgressEvent,
    ProgressNotifier,
    ProgressPhase,
    ProjectMemorySnapshot,
    ProjectMemoryUpsertRequest,
    ProposalSnapshot,
    SessionSnapshot,
    SessionWorkingContextSnapshot,
    SubmissionSession,
    TaskApprovalDecision,
    TaskReplayRequest,
    TaskReplayResult,
    TaskSnapshot,
    TaskSubmission,
    TaskSubmissionValidationError,
    TaskSummarySnapshot,
    TaskTimelineEventSnapshot,
    WorkerRunSnapshot,
    _PersistedTaskContext,
)
from orchestrator.improvement_suggestions import ImprovementSuggestionScorer
from orchestrator.operational_health import TemporalOperationalProbeProtocol
from orchestrator.operational_health_types import ExecutionHealthMetrics, ReadinessSnapshot
from sandbox import WorkspaceManager
from sandbox.secrets import (
    DEFAULT_SECRET_REGISTRY,
    DeprecatedLegacySecretsError,
    SecretRegistry,
)
from workers import Worker, WorkerProfile

logger = logging.getLogger(__name__)


class TemporalUnavailableError(RuntimeError):
    """Raised when Temporal cannot accept a new task submission."""


socket = _execution_policy_module.socket
_task_status_from_result = _execution_policy_module._task_status_from_result
_worker_run_status_from_result = _execution_policy_module._worker_run_status_from_result
_worker_type_for_persistence = _execution_policy_module._worker_type_for_persistence
Task = _Task


class TaskExecutionService:
    """Submit tasks through the orchestrator and persist execution-path state."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session],
        worker: Worker,
        worker_profiles: Mapping[str, WorkerProfile] | None = None,
        enable_worker_profiles: bool = False,
        enable_independent_verifier: bool = False,
        enable_post_terminal_quality_evaluation: bool = False,
        orchestrator_brain: OrchestratorBrain | None = None,
        improvement_scorer: ImprovementSuggestionScorer | None = None,
        enable_improvement_llm_scoring: bool = False,
        progress_notifier: ProgressNotifier | None = None,
        default_task_max_attempts: int = 3,
        workspace_root: str | Path | None = None,
        retention_seconds: int | None = 7 * 24 * 60 * 60,
        decomposed_fanout_enabled: bool = False,
        enforce_temporal_availability: bool = False,
        temporal_operational_probe: TemporalOperationalProbeProtocol | None = None,
        context_envelope_enabled: bool = True,
        secret_registry: SecretRegistry | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.worker = worker
        self.worker_profiles = dict(worker_profiles or {})
        self.enable_worker_profiles = enable_worker_profiles
        self.enable_independent_verifier = enable_independent_verifier
        self.enable_post_terminal_quality_evaluation = enable_post_terminal_quality_evaluation
        self.orchestrator_brain = orchestrator_brain
        self.improvement_scorer = improvement_scorer
        self.enable_improvement_llm_scoring = enable_improvement_llm_scoring
        self.progress_notifier = progress_notifier
        self.default_task_max_attempts = max(1, default_task_max_attempts)
        self.workspace_root = None
        if workspace_root is not None:
            self.workspace_root = Path(workspace_root).expanduser().resolve()
        self.workspace_manager = (
            WorkspaceManager(self.workspace_root) if self.workspace_root else None
        )
        self.retention_seconds = None if retention_seconds is None else max(0, retention_seconds)
        # Read once at service construction; Temporal workflows replay the
        # decision returned by selection rather than consulting process state.
        self.decomposed_fanout_enabled = decomposed_fanout_enabled
        self.enforce_temporal_availability = enforce_temporal_availability
        self.temporal_operational_probe = temporal_operational_probe
        self.context_envelope_enabled = context_envelope_enabled
        self.secret_registry = (
            secret_registry if secret_registry is not None else DEFAULT_SECRET_REGISTRY
        )

    async def __aenter__(self) -> TaskExecutionService:
        """Enter the service lifecycle."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        """Exit the service lifecycle."""
        return None

    _workspace_path_for_run = execution_retention_service._workspace_path_for_run
    _delete_retained_workspace_path = execution_retention_service._delete_retained_workspace_path
    _prune_retained_runs = execution_retention_service._prune_retained_runs

    def create_task(
        self,
        submission: TaskSubmission,
        *,
        raw_secrets: dict[str, str] | None = None,
    ) -> tuple[TaskSnapshot, _PersistedTaskContext]:
        """Persist a new task request and return the initial pollable snapshot."""
        if raw_secrets or submission.secrets:
            raise DeprecatedLegacySecretsError(
                "Legacy raw secrets are no longer accepted. Use secret_refs instead."
            )
        outcome = self.create_task_outcome(submission)
        if outcome.persisted is None:
            raise RuntimeError("Expected a fresh task, but a duplicate delivery was returned.")
        return outcome.task_snapshot, outcome.persisted

    def create_task_outcome(
        self,
        submission: TaskSubmission,
        *,
        delivery_key: DeliveryKey | None = None,
        raw_secrets: dict[str, str] | None = None,
        skip_if_session_busy: bool = False,
    ) -> CreateTaskOutcome:
        """Persist a task request or return the previously created task for a duplicate delivery."""
        if raw_secrets or submission.secrets:
            raise DeprecatedLegacySecretsError(
                "Legacy raw secrets are no longer accepted. Use secret_refs instead."
            )
        submission = self._normalize_and_validate_submission(submission)
        if delivery_key is not None and delivery_key.channel != submission.session.channel:
            raise ValueError(
                "delivery_key.channel must match submission.session.channel for dedupe."
            )
        if delivery_key is not None:
            from repositories import InboundDeliveryRepository, session_scope

            with session_scope(self.session_factory) as session:
                existing = InboundDeliveryRepository(session).get_by_channel_delivery(
                    channel=delivery_key.channel, delivery_id=delivery_key.delivery_id
                )
                if existing is not None:
                    execution_submission_service._ensure_matching_delivery_digest(
                        existing, delivery_key.payload_digest
                    )
                if existing is not None and existing.task_id is not None:
                    snapshot = self.get_task(existing.task_id)
                    if snapshot is None:
                        raise RuntimeError("Inbound delivery references a missing task.")
                    logger.warning(
                        "Duplicate task delivery detected and deduplicated",
                        extra={
                            "task_id": existing.task_id,
                            "delivery_id": delivery_key.delivery_id,
                            "channel": delivery_key.channel,
                        },
                    )
                    return CreateTaskOutcome(task_snapshot=snapshot, persisted=None, duplicate=True)
        if self.enforce_temporal_availability:
            self.ensure_temporal_available()
        persisted, duplicate_task_id = self._persist_submission(
            submission,
            status=TaskStatus.PENDING,
            max_attempts=self.default_task_max_attempts,
            delivery_key=delivery_key,
            skip_if_session_busy=skip_if_session_busy,
        )
        if skip_if_session_busy and duplicate_task_id == "":
            raise execution_submission_service.ScheduledSessionBusyError(
                submission.session.external_thread_id
            )
        task_id = duplicate_task_id or (persisted.task_id if persisted is not None else None)
        if task_id is None:
            raise RuntimeError("Task persistence did not produce a task id.")

        task_snapshot = self.get_task(task_id)
        if task_snapshot is None:
            raise RuntimeError(f"Persisted task '{task_id}' could not be reloaded.")
        outcome = CreateTaskOutcome(
            task_snapshot=task_snapshot,
            persisted=persisted,
            duplicate=duplicate_task_id is not None,
        )
        if outcome.duplicate:
            logger.warning(
                "Duplicate task delivery detected and deduplicated",
                extra={
                    "task_id": task_id,
                    "delivery_id": delivery_key.delivery_id if delivery_key else None,
                    "channel": delivery_key.channel if delivery_key else None,
                },
            )
        return outcome

    def ensure_temporal_available(self) -> None:
        """Fail new submissions unless the Temporal SDK completes its readiness RPC."""
        operational_health.ensure_temporal_available(self)

    _normalize_and_validate_submission = (
        execution_submission_service._normalize_and_validate_submission
    )
    is_execution_busy = execution_snapshot_service.is_execution_busy
    get_task = execution_snapshot_service.get_task
    list_tasks = execution_snapshot_service.list_tasks
    list_sessions = execution_snapshot_service.list_sessions
    get_session = execution_snapshot_service.get_session
    get_knowledge_base_stats = execution_snapshot_service.get_knowledge_base_stats
    list_personal_memory = execution_snapshot_service.list_personal_memory
    search_personal_memory = execution_snapshot_service.search_personal_memory
    upsert_personal_memory = execution_snapshot_service.upsert_personal_memory
    delete_personal_memory = execution_snapshot_service.delete_personal_memory
    list_project_memory = execution_snapshot_service.list_project_memory
    search_project_memory = execution_snapshot_service.search_project_memory
    upsert_project_memory = execution_snapshot_service.upsert_project_memory
    delete_project_memory = execution_snapshot_service.delete_project_memory
    create_memory_proposal = execution_snapshot_service.create_memory_proposal
    list_memory_proposals = execution_snapshot_service.list_memory_proposals
    list_memory_observations = execution_snapshot_service.list_memory_observations
    get_memory_observation = execution_snapshot_service.get_memory_observation
    list_memory_admission_decisions = execution_snapshot_service.list_memory_admission_decisions
    accept_memory_proposal = execution_snapshot_service.accept_memory_proposal
    reject_memory_proposal = execution_snapshot_service.reject_memory_proposal
    _map_task_to_snapshot = execution_snapshot_service._map_task_to_snapshot
    _map_task_to_summary = execution_snapshot_service._map_task_to_summary
    _map_to_snapshot = execution_proposal_service._map_to_snapshot
    list_proposals = execution_proposal_service.list_proposals
    accept_proposal = execution_proposal_service.accept_proposal
    reject_proposal = execution_proposal_service.reject_proposal
    _is_pending_interaction = staticmethod(execution_snapshot_service._is_pending_interaction)
    _map_human_interaction_snapshot = staticmethod(
        execution_snapshot_service._map_human_interaction_snapshot
    )
    _pending_interaction_snapshots = execution_snapshot_service._pending_interaction_snapshots
    _count_pending_interactions = execution_snapshot_service._count_pending_interactions
    _ensure_verifier_outcome_ids = execution_snapshot_service._ensure_verifier_outcome_ids
    _map_session_to_snapshot = execution_snapshot_service._map_session_to_snapshot
    _map_personal_memory_to_snapshot = staticmethod(
        execution_snapshot_service._map_personal_memory_to_snapshot
    )
    _map_project_memory_to_snapshot = staticmethod(
        execution_snapshot_service._map_project_memory_to_snapshot
    )
    _map_memory_proposal_to_snapshot = staticmethod(
        execution_snapshot_service._map_memory_proposal_to_snapshot
    )
    _map_memory_observation_to_snapshot = staticmethod(
        execution_snapshot_service._map_memory_observation_to_snapshot
    )
    _map_memory_admission_decision_to_snapshot = staticmethod(
        execution_snapshot_service._map_memory_admission_decision_to_snapshot
    )
    list_pending_interactions = execution_interaction_service.list_pending_interactions
    record_interaction_response = execution_interaction_service.record_interaction_response
    apply_task_approval_decision = execution_interaction_service.apply_task_approval_decision
    cancel_task = execution_interaction_service.cancel_task
    get_operational_metrics = execution_snapshot_service.get_operational_metrics
    get_execution_health = operational_health.get_execution_health
    get_stuck_interaction_task_ids = operational_health.get_stuck_interaction_task_ids
    get_readiness = operational_health.get_readiness
    is_secret_encryption_active = execution_snapshot_service.is_secret_encryption_active
    replay_task = execution_submission_service.replay_task
    _persist_submission = execution_submission_service._persist_submission
    _link_delivery_to_task = execution_submission_service._link_delivery_to_task
    _task_summary = staticmethod(execution_snapshot_service._task_summary)
    _load_submission_for_task = execution_submission_service._load_submission_for_task
    register_worker_node = execution_worker_service.register_worker_node
    ensure_worker_node = execution_worker_service.ensure_worker_node
    heartbeat_worker_node = execution_worker_service.heartbeat_worker_node
    sweep_worker_nodes = execution_worker_service.sweep_worker_nodes
    record_worker_node_success = execution_worker_service.record_worker_node_success
    record_worker_node_failure = execution_worker_service.record_worker_node_failure

    async def _run_blocking(
        self,
        func: Callable[..., Any],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """Run a synchronous persistence operation in a worker thread, propagating trace context."""

        def _invoke() -> Any:
            return func(*args, **kwargs)

        wrapped = bind_current_trace_context(_invoke, original_func=func)
        return await to_thread.run_sync(wrapped)

    _create_or_get_user = execution_submission_service._create_or_get_user
    _create_or_get_session = execution_submission_service._create_or_get_session
    _persist_execution_outcome = execution_outcome_service._persist_execution_outcome
    _build_friction_proposal_drafts = (
        execution_improvement_proposal_service._build_friction_proposal_drafts
    )
    _score_friction_proposal_drafts = (
        execution_improvement_proposal_service._score_friction_proposal_drafts
    )
    _persist_scored_friction_proposals = (
        execution_improvement_proposal_service._persist_scored_friction_proposals
    )
    _log_task_outcome = execution_snapshot_service._log_task_outcome


__all__ = [
    "ApprovalDecisionResult",
    "ArtifactSnapshot",
    "CreateTaskOutcome",
    "DeliveryKey",
    "DeliveryPayloadConflictError",
    "ExecutionHealthMetrics",
    "ExecutionModel",
    "HumanInteractionSnapshot",
    "InteractionInboxCard",
    "InteractionResponse",
    "OperationalMetrics",
    "PersonalMemorySnapshot",
    "PersonalMemoryUpsertRequest",
    "ProgressEvent",
    "ProgressNotifier",
    "ProgressPhase",
    "ProjectMemorySnapshot",
    "ProjectMemoryUpsertRequest",
    "ReadinessSnapshot",
    "ProposalSnapshot",
    "SessionSnapshot",
    "SessionWorkingContextSnapshot",
    "SubmissionSession",
    "TaskApprovalDecision",
    "TaskExecutionService",
    "TaskReplayRequest",
    "TaskReplayResult",
    "TaskSnapshot",
    "TaskSubmission",
    "TaskSubmissionValidationError",
    "TaskSummarySnapshot",
    "TaskTimelineEventSnapshot",
    "WorkerRunSnapshot",
    "_PersistedTaskContext",
    "_apply_execution_budget_policy",
    "_approval_constraints_payload",
    "_artifact_type_for_persistence",
    "_clear_tracing_config_cache",
    "_deep_merge",
    "_enum_value",
    "_get_phoenix_url",
    "_get_project_id",
    "_get_trace_id_from_context",
    "_get_tracing_config",
    "_review_result_artifact_entry",
    "_sanitize_submission_constraints",
    "_serialize_review_result",
    "_serialize_verification_report",
    "_to_json_compatible",
    "_validate_callback_url",
    "_workspace_id_from_artifacts",
    "bootstrap_phoenix_project_id",
    "shutdown_callback_dns_executor",
    "validate_callback_url",
]
