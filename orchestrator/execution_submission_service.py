"""Submission, replay, and persistence-loading helpers for task execution."""

from __future__ import annotations

import copy
import logging
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from apps.observability import capture_trace_context
from db.base import utc_now
from db.enums import OrchestrationRuntime, TaskStatus, WorkerRunStatus
from db.models import Session as ConversationSession
from db.models import User
from orchestrator.execution_policy import (
    _deep_merge,
    _sanitize_submission_constraints,
    normalize_scout_submission,
)
from orchestrator.execution_resume_service import restore_decomposed_execution_state
from orchestrator.execution_types import (
    POST_TERMINAL_QUALITY_EVALUATION_CONSTRAINT,
    DeliveryKey,
    DeliveryPayloadConflictError,
    SubmissionSession,
    TaskReplayRequest,
    TaskReplayResult,
    TaskSubmission,
    TaskSubmissionValidationError,
    _PersistedTaskContext,
)
from orchestrator.execution_types import (
    REPLAYABLE_STATUSES as _REPLAYABLE_STATUSES,
)
from orchestrator.execution_types import (
    RESERVED_INTERNAL_CONSTRAINT_KEYS as _RESERVED_INTERNAL_CONSTRAINT_KEYS,
)
from orchestrator.scheduled_submission import lock_and_check_occurrence
from orchestrator.task_spec import build_task_spec
from privacy.redaction import redact_private_tags, redact_private_tags_recursive
from repositories import (
    ExecutionPlanRepository,
    HumanInteractionRepository,
    InboundDeliveryRepository,
    SessionRepository,
    TaskRepository,
    TaskTimelineRepository,
    TemporalCommandRepository,
    UserRepository,
    WorkerRunRepository,
    session_scope,
)
from sandbox.secrets import (
    DEFAULT_SECRET_REGISTRY,
    DeprecatedLegacySecretsError,
    SecretRef,
)

logger = logging.getLogger("orchestrator.execution")


class ScheduledSessionBusyError(Exception):
    """A scheduled session already has an unfinished task."""


def _normalize_and_validate_submission(self: Any, submission: TaskSubmission) -> TaskSubmission:
    """Normalize execution overrides and validate profile selections before persistence."""
    if submission.post_terminal_quality_evaluation:
        if not getattr(self, "enable_post_terminal_quality_evaluation", False):
            raise TaskSubmissionValidationError(
                "Post-terminal quality evaluation mode is disabled for this task service."
            )
        if getattr(self, "enable_independent_verifier", False):
            raise TaskSubmissionValidationError(
                "Post-terminal evaluation requires the in-task verifier to be disabled."
            )
        if submission.constraints.get("skip_independent_review") is not True:
            raise TaskSubmissionValidationError(
                "Post-terminal quality evaluation mode requires skip_independent_review=true."
            )

    if submission.secrets:
        raise DeprecatedLegacySecretsError(
            "Legacy raw secrets are no longer accepted. Use secret_refs instead."
        )
    registry = (
        self.secret_registry
        if getattr(self, "secret_registry", None) is not None
        else DEFAULT_SECRET_REGISTRY
    )
    for ref in submission.secret_refs:
        if ref.metadata:
            raise TaskSubmissionValidationError(
                f"Secret reference '{ref.name}' contains non-empty metadata, "
                "which is not permitted at ingress."
            )
        definition = registry.get(ref.name)
        if definition is None:
            raise TaskSubmissionValidationError(
                f"Secret reference '{ref.name}' is not registered in authoritative SecretRegistry"
            )
    if (
        submission.worker_profile_override is not None
        and self.enable_worker_profiles
        and submission.worker_profile_override not in self.worker_profiles
    ):
        raise TaskSubmissionValidationError(
            "worker_profile_override must reference a configured worker profile when "
            f"profile routing is enabled. Unknown profile: '{submission.worker_profile_override}'."
        )
    try:
        normalized_constraints, normalized_budget = normalize_scout_submission(
            submission.constraints, submission.budget
        )
    except ValueError as e:
        raise TaskSubmissionValidationError(str(e)) from e
    return submission.model_copy(
        update={"constraints": normalized_constraints, "budget": normalized_budget}
    )


def replay_task(
    self: Any,
    *,
    source_task_id: str,
    replay_request: TaskReplayRequest | None = None,
    raw_secrets: dict[str, str] | None = None,
    delivery_key: DeliveryKey | None = None,
) -> TaskReplayResult:
    """Create a new task by replaying a prior terminal task with optional overrides."""
    if raw_secrets or (replay_request is not None and replay_request.secrets):
        raise DeprecatedLegacySecretsError(
            "Legacy raw secrets are no longer accepted. Use secret_refs instead."
        )
    source_snapshot = self.get_task(source_task_id)
    if source_snapshot is None:
        return TaskReplayResult(
            status="not_found",
            source_task_id=source_task_id,
            detail=f"Task '{source_task_id}' was not found.",
        )
    if source_snapshot.status not in _REPLAYABLE_STATUSES:
        return TaskReplayResult(
            status="not_replayable",
            source_task_id=source_task_id,
            detail=(
                f"Task '{source_task_id}' has status '{source_snapshot.status}' "
                "and cannot be replayed. Only terminal tasks "
                "(completed, failed, cancelled) are replayable."
            ),
        )

    loaded = self._load_submission_for_task(task_id=source_task_id)
    if loaded is None:
        return TaskReplayResult(
            status="not_found",
            source_task_id=source_task_id,
            detail=(
                f"Task '{source_task_id}' exists but its session or user "
                "could not be resolved for replay."
            ),
        )
    submission, persisted_context = loaded
    if getattr(persisted_context, "has_legacy_credentials", False):
        if not (replay_request is not None and replay_request.secret_refs):
            return TaskReplayResult(
                status="validation_error",
                source_task_id=source_task_id,
                detail=(
                    "This task uses legacy credentials. "
                    "Submit a new task with registered secret_refs."
                ),
            )
    updates: dict[str, Any] = {}
    if replay_request is not None:
        if replay_request.worker_override is not None:
            updates["worker_override"] = replay_request.worker_override
        if replay_request.worker_profile_override is not None:
            updates["worker_profile_override"] = replay_request.worker_profile_override
        if replay_request.constraints is not None:
            updates["constraints"] = _deep_merge(
                submission.constraints,
                replay_request.constraints,
                reserved_keys={"replayed_from"},
            )
        if replay_request.budget is not None:
            updates["budget"] = _deep_merge(
                submission.budget,
                replay_request.budget,
                reserved_keys={"replayed_from"},
            )
        if replay_request.secret_refs is not None:
            updates["secret_refs"] = tuple(replay_request.secret_refs)

    if "constraints" in updates:
        updates["constraints"] = _sanitize_submission_constraints(
            updates["constraints"],
            reserved_keys=_RESERVED_INTERNAL_CONSTRAINT_KEYS,
        )

    base_constraints = updates.get("constraints", submission.constraints)
    existing_chain_raw = base_constraints.get("replayed_from")
    if isinstance(existing_chain_raw, str):
        existing_chain = [existing_chain_raw]
    elif isinstance(existing_chain_raw, list):
        existing_chain = list(existing_chain_raw)
    elif existing_chain_raw is None:
        existing_chain = []
    else:
        logger.warning(
            "Unexpected replayed_from type in task constraints; resetting provenance chain.",
            extra={"task_id": source_task_id, "actual_type": type(existing_chain_raw).__name__},
        )
        existing_chain = []

    existing_chain = [task_ref for task_ref in existing_chain if task_ref != source_task_id]
    if "constraints" not in updates:
        updates["constraints"] = copy.deepcopy(base_constraints)
    updates["constraints"]["replayed_from"] = [source_task_id, *existing_chain]

    submission = submission.model_copy(update=updates)
    outcome = self.create_task_outcome(submission, delivery_key=delivery_key)
    if outcome.duplicate:
        logger.warning(
            "Duplicate task delivery detected during replay",
            extra={
                "source_task_id": source_task_id,
                "replayed_task_id": outcome.task_snapshot.task_id,
                "delivery_id": delivery_key.delivery_id if delivery_key else None,
            },
        )
        return TaskReplayResult(
            status="duplicate",
            task_snapshot=outcome.task_snapshot,
            source_task_id=source_task_id,
            detail="Duplicate delivery deduplicated.",
        )
    task_snapshot = outcome.task_snapshot
    logger.info(
        "Replayed task created from source",
        extra={
            "source_task_id": source_task_id,
            "new_task_id": task_snapshot.task_id,
            "worker_override": submission.worker_override,
            "worker_profile_override": submission.worker_profile_override,
        },
    )
    return TaskReplayResult(
        status="created",
        task_snapshot=task_snapshot,
        source_task_id=source_task_id,
    )


def _persist_submission(
    self: Any,
    submission: TaskSubmission,
    *,
    status: TaskStatus,
    max_attempts: int,
    delivery_key: DeliveryKey | None = None,
    skip_if_session_busy: bool = False,
) -> tuple[_PersistedTaskContext | None, str | None]:
    """Create or restore the session scaffolding for a submitted task."""
    now = utc_now()
    with session_scope(self.session_factory) as session:
        delivery_repo = InboundDeliveryRepository(session)
        user_repo = UserRepository(session)
        session_repo = SessionRepository(session)
        task_repo = TaskRepository(session)
        interaction_repo = HumanInteractionRepository(session)
        queue_lane = "scout" if submission.constraints.get("task_type") == "scout" else "primary"
        persisted_task_text, _ = redact_private_tags(submission.task_text)
        redacted_constraints, _ = redact_private_tags_recursive(submission.constraints)

        sanitized_constraints = _sanitize_submission_constraints(
            redacted_constraints,
            reserved_keys=_RESERVED_INTERNAL_CONSTRAINT_KEYS,
        )
        persisted_constraints = dict(sanitized_constraints)
        if (
            isinstance(submission.worker_profile_override, str)
            and submission.worker_profile_override.strip()
        ):
            persisted_constraints["worker_profile_override"] = submission.worker_profile_override
        if submission.tools is not None:
            persisted_constraints["tools"] = submission.tools
        if submission.post_terminal_quality_evaluation:
            persisted_constraints[POST_TERMINAL_QUALITY_EVALUATION_CONSTRAINT] = True
        task_spec = build_task_spec(
            task_text=persisted_task_text,
            repo_url=submission.repo_url,
            target_branch=submission.branch,
            constraints=sanitized_constraints,
        ).model_dump(mode="json")

        user = user_repo.get_by_external_user_id(submission.session.external_user_id)
        if user is None:
            user = self._create_or_get_user(
                session,
                user_repo,
                external_user_id=submission.session.external_user_id,
                display_name=submission.session.display_name,
            )

        conversation_session = session_repo.get_by_channel_thread(
            channel=submission.session.channel,
            external_thread_id=submission.session.external_thread_id,
        )
        if conversation_session is None:
            conversation_session = self._create_or_get_session(
                session,
                session_repo,
                user_id=user.id,
                channel=submission.session.channel,
                external_thread_id=submission.session.external_thread_id,
                last_seen_at=now,
            )
        if skip_if_session_busy:
            outcome = lock_and_check_occurrence(session, conversation_session.id, delivery_key, now)
            if outcome is not None:
                return None, outcome
        session_repo.touch(session_id=conversation_session.id, seen_at=now)

        task_id = str(uuid.uuid4())
        trace_context = capture_trace_context()

        assert not submission.secrets, "submission.secrets must be empty"

        task = task_repo.create(
            task_id=task_id,
            session_id=conversation_session.id,
            task_text=persisted_task_text,
            repo_url=submission.repo_url,
            branch=submission.branch,
            callback_url=submission.callback_url,
            worker_override=submission.worker_override,
            budget=submission.budget,
            secrets={},
            secret_refs=submission.secret_refs,
            task_spec=task_spec,
            trace_context=trace_context,
            constraints=persisted_constraints,
            secrets_encrypted=self.is_secret_encryption_active(),
            status=status,
            max_attempts=max(1, max_attempts),
            priority=submission.priority,
            queue_lane=queue_lane,
            repair_for_task_id=submission.repair_for_task_id,
            created_by_client_id=submission.created_by_client_id,
            orchestration_runtime=OrchestrationRuntime.TEMPORAL,
        )
        interaction_repo.sync_task_spec_flags(task_id=task.id, task_spec=task_spec)
        TemporalCommandRepository(session).enqueue(
            task_id=task.id,
            command_type="start",
            command_key=f"task:{task.id}:start",
            payload={},
        )
        session_repo.set_active_task(session_id=conversation_session.id, active_task_id=task.id)
        if delivery_key is not None:
            duplicate_task_id = self._link_delivery_to_task(
                delivery_repo=delivery_repo,
                delivery_key=delivery_key,
                task_id=task.id,
            )
            if duplicate_task_id is not None:
                session.rollback()
                return None, duplicate_task_id

        if task.orchestration_runtime is None:
            raise RuntimeError("Newly persisted task is missing its orchestration runtime.")

        return (
            _PersistedTaskContext(
                user_id=user.id,
                session_id=conversation_session.id,
                channel=conversation_session.channel,
                external_thread_id=conversation_session.external_thread_id,
                task_id=task.id,
                attempt_count=task.attempt_count,
                task_spec=task_spec,
                orchestration_runtime=task.orchestration_runtime.value,
            ),
            None,
        )


def _ensure_matching_delivery_digest(existing_delivery: Any, expected_digest: str | None) -> None:
    existing_digest = getattr(existing_delivery, "payload_digest", None)
    if (
        expected_digest is not None
        and existing_digest is not None
        and existing_digest != expected_digest
    ):
        raise DeliveryPayloadConflictError(
            "Idempotency key was already used with a different request payload."
        )


def _link_delivery_to_task(
    self: Any,
    *,
    delivery_repo: InboundDeliveryRepository,
    delivery_key: DeliveryKey,
    task_id: str,
) -> str | None:
    """Atomically bind a delivery key to a task or return the existing duplicate task id."""
    try:
        with delivery_repo.session.begin_nested():
            delivery_repo.create(
                channel=delivery_key.channel,
                delivery_id=delivery_key.delivery_id,
                task_id=task_id,
                payload_digest=delivery_key.payload_digest,
            )
        return None
    except IntegrityError:
        existing_delivery = delivery_repo.get_by_channel_delivery(
            channel=delivery_key.channel,
            delivery_id=delivery_key.delivery_id,
        )
        if existing_delivery is None:
            raise
        _ensure_matching_delivery_digest(existing_delivery, delivery_key.payload_digest)
        if existing_delivery.task_id is None:
            claimed_delivery = delivery_repo.attach_task_if_unassigned(
                channel=delivery_key.channel,
                delivery_id=delivery_key.delivery_id,
                task_id=task_id,
                payload_digest=delivery_key.payload_digest,
            )
            if claimed_delivery is not None:
                return None
            existing_delivery = delivery_repo.get_by_channel_delivery(
                channel=delivery_key.channel,
                delivery_id=delivery_key.delivery_id,
            )
            if existing_delivery is None:
                raise
            _ensure_matching_delivery_digest(existing_delivery, delivery_key.payload_digest)
            if existing_delivery.task_id is None:
                raise RuntimeError("Inbound delivery exists without a task_id after dedupe retry.")
        return existing_delivery.task_id


def _load_submission_for_task(
    self: Any,
    *,
    task_id: str,
) -> tuple[TaskSubmission, _PersistedTaskContext] | None:
    """Reconstruct a worker-run submission payload from persisted task/session state."""
    with session_scope(self.session_factory) as session:
        task_repo = TaskRepository(session)
        session_repo = SessionRepository(session)
        user_repo = UserRepository(session)

        task = task_repo.get(task_id)
        if task is None:
            return None
        conversation_session = session_repo.get(task.session_id)
        if conversation_session is None:
            return None
        user = user_repo.get(conversation_session.user_id)
        if user is None:
            return None
        task_constraints = dict(task.constraints or {})
        worker_profile_override = task_constraints.pop("worker_profile_override", None)
        task_secrets = dict(task.secrets or {})
        task_secret_refs = tuple(SecretRef.model_validate(r) for r in (task.secret_refs or ()))
        has_legacy_credentials = bool(task_secrets) or any(
            r.name.startswith("ephem_") for r in task_secret_refs
        )
        submission = TaskSubmission(
            task_text=task.task_text,
            repo_url=task.repo_url,
            branch=task.branch,
            worker_override=task.worker_override,
            worker_profile_override=worker_profile_override,
            constraints=task_constraints,
            budget=dict(task.budget or {}),
            secrets={},
            secret_refs=task_secret_refs,
            callback_url=task.callback_url,
            tools=task_constraints.get("tools"),
            priority=task.priority,
            session=SubmissionSession(
                channel=conversation_session.channel,
                external_user_id=user.external_user_id or "unknown",
                external_thread_id=conversation_session.external_thread_id,
                display_name=user.display_name,
            ),
        )
        runs = WorkerRunRepository(session).list_by_task(task_id)
        execution_plan = ExecutionPlanRepository(session).get_by_task_id(task_id)
        decomposed_plan, node_outcomes = restore_decomposed_execution_state(
            execution_plan, session=session
        )
        last_run_dispatch = None
        last_run_result = None
        if runs:
            last_run = runs[-1]
            last_run_dispatch = {
                "run_id": last_run.id,
                "worker_type": (
                    last_run.worker_type.value
                    if last_run.worker_type and hasattr(last_run.worker_type, "value")
                    else str(last_run.worker_type)
                    if last_run.worker_type
                    else None
                ),
                "worker_profile": last_run.worker_profile,
                "runtime_mode": (
                    last_run.runtime_mode.value
                    if last_run.runtime_mode and hasattr(last_run.runtime_mode, "value")
                    else str(last_run.runtime_mode)
                    if last_run.runtime_mode
                    else None
                ),
                "workspace_id": last_run.workspace_id,
            }
            failure_kind = (
                last_run.verifier_outcome.get("failure_kind") if last_run.verifier_outcome else None
            )
            if not failure_kind and last_run.status == WorkerRunStatus.FAILURE:
                failure_kind = "unknown"
            last_run_result = {
                "status": last_run.status.value
                if hasattr(last_run.status, "value")
                else str(last_run.status),
                "summary": last_run.summary,
                "failure_kind": failure_kind,
                "workspace_id": last_run.workspace_id,
                "requested_permission": last_run.requested_permission,
                "budget_usage": last_run.budget_usage,
                "commands_run": last_run.commands_run or [],
                "files_changed": last_run.files_changed or [],
                "test_results": [],
                "artifacts": [],
            }

        timeline_events = TaskTimelineRepository(session).list_by_task(task_id)
        serialized_events = [
            {
                "event_type": event.event_type.value
                if hasattr(event.event_type, "value")
                else str(event.event_type),
                "attempt_number": event.attempt_number,
                "sequence_number": event.sequence_number,
                "message": event.message,
                "payload": event.payload,
                "created_at": event.created_at.isoformat() if event.created_at else None,
            }
            for event in timeline_events
        ]
        persisted = _PersistedTaskContext(
            user_id=user.id,
            session_id=conversation_session.id,
            channel=conversation_session.channel,
            external_thread_id=conversation_session.external_thread_id,
            task_id=task.id,
            attempt_count=task.attempt_count,
            task_spec=dict(task.task_spec) if isinstance(task.task_spec, dict) else None,
            trace_context=dict(task.trace_context or {}),
            last_run_dispatch=last_run_dispatch,
            last_run_result=last_run_result,
            timeline_events=serialized_events,
            decomposed_plan=decomposed_plan,
            node_outcomes=node_outcomes,
            orchestration_runtime=(
                task.orchestration_runtime.value if task.orchestration_runtime is not None else None
            ),
            has_legacy_credentials=has_legacy_credentials,
        )
        return submission, persisted


def _create_or_get_user(
    self: Any,
    session: Session,
    user_repo: UserRepository,
    *,
    external_user_id: str,
    display_name: str | None,
) -> User:
    try:
        with session.begin_nested():
            return user_repo.create(
                external_user_id=external_user_id,
                display_name=display_name,
            )
    except IntegrityError:
        existing_user = user_repo.get_by_external_user_id(external_user_id)
        if existing_user is None:
            raise
        return existing_user


def _create_or_get_session(
    self: Any,
    session: Session,
    session_repo: SessionRepository,
    *,
    user_id: str,
    channel: str,
    external_thread_id: str,
    last_seen_at: datetime,
) -> ConversationSession:
    try:
        with session.begin_nested():
            return session_repo.create(
                user_id=user_id,
                channel=channel,
                external_thread_id=external_thread_id,
                last_seen_at=last_seen_at,
            )
    except IntegrityError:
        existing_session = session_repo.get_by_channel_thread(
            channel=channel,
            external_thread_id=external_thread_id,
        )
        if existing_session is None:
            raise
        return existing_session
