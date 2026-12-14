"""Interaction, approval, and cancellation helpers for task execution."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from db.base import utc_now
from db.enums import (
    HumanInteractionStatus,
    HumanInteractionType,
    OrchestrationRuntime,
    TaskStatus,
    TimelineEventType,
    WorkerRunStatus,
    WorkerType,
)
from db.utils import compute_interaction_content_hash
from orchestrator.execution_serialization import _approval_constraints_payload
from orchestrator.execution_types import (
    ApprovalDecisionResult,
    InteractionInboxCard,
    InteractionResponse,
    TaskSnapshot,
)
from repositories import (
    HumanInteractionRepository,
    TaskRepository,
    TaskTimelineRepository,
    TemporalCommandRepository,
    TemporalTaskStateRepository,
    WorkerRunRepository,
    session_scope,
)

logger = logging.getLogger(__name__)


def _capture_interaction_resolution_observation(
    *,
    session: Any,
    task: Any,
    interaction: Any,
) -> None:
    """Best-effort interaction observation capture."""
    try:
        from memory.observation import ObservationCaptureService

        ObservationCaptureService.capture_interaction_resolution(
            session=session,
            task=task,
            interaction=interaction,
        )
    except ImportError:
        pass
    except Exception:
        logger.warning(
            "Failed to capture interaction resolution observation; continuing.",
            exc_info=True,
        )


def _enqueue_temporal_signal(
    session: Any, task_id: str, signal_name: str, signal_arg: object, key: str
) -> None:
    """Persist a resumable Temporal signal in the same transaction as its decision."""
    TemporalCommandRepository(session).enqueue(
        task_id=task_id,
        command_type="signal",
        command_key=key,
        payload={"signal_name": signal_name, "signal_arg": signal_arg},
    )


def _enqueue_approval_signal(session: Any, task_id: str, approved: bool) -> None:
    """Persist the workflow approval signal with an idempotency key."""
    _enqueue_temporal_signal(
        session,
        task_id,
        "handle_approval",
        approved,
        f"task:{task_id}:approval:{approved}",
    )


def _persist_resolved_interaction(
    *,
    session: Any,
    task: Any,
    interaction: Any,
    response: InteractionResponse,
    timeline_repo: Any,
) -> None:
    interaction_data = interaction.data if isinstance(interaction.data, Mapping) else {}
    is_permission_escalation = interaction_data.get("source") == "worker_permission_escalation"
    content_hash = compute_interaction_content_hash(
        interaction.interaction_type,
        interaction.summary,
        interaction.data,
    )
    constraints = dict(task.constraints or {})
    interactions = dict(constraints.get("interactions") or {})
    interactions[content_hash] = {
        "status": "resolved",
        "response_data": response.response_data,
        "interaction_id": interaction.id,
        "interaction_type": interaction.interaction_type,
        "summary": interaction.summary,
        "data": dict(interaction.data or {}) if interaction.data is not None else {},
    }
    constraints["interactions"] = interactions

    response_data = response.response_data or {}
    approved = response_data.get("approved", True)
    is_normal_permission = (
        interaction.interaction_type == HumanInteractionType.PERMISSION
        and not is_permission_escalation
    )
    if is_normal_permission:
        constraints["requires_approval"] = False
        constraints["approval"] = {
            "status": "approved" if approved else "rejected",
            "source": "orchestrator",
            "reason": (
                f"Permission granted via interaction {interaction.id}"
                if approved
                else f"Permission rejected via interaction {interaction.id}"
            ),
            "updated_at": utc_now().isoformat(),
        }

    task.constraints = constraints
    task.status = TaskStatus.PENDING
    if is_normal_permission and not approved:
        task.status = TaskStatus.FAILED
        task.last_error = "Manual approval rejected via interaction response."
    event_type = (
        TimelineEventType.APPROVAL_GRANTED
        if is_normal_permission and approved
        else TimelineEventType.APPROVAL_REJECTED
        if is_normal_permission
        else TimelineEventType.INTERACTION_RESOLVED
    )
    timeline_repo.create_next_for_attempt(
        task_id=task.id,
        attempt_number=task.attempt_count,
        event_type=event_type,
        event_key=f"interaction:{interaction.id}:resolved",
        message=f"Interaction '{interaction.interaction_type}' resolved by operator.",
        payload={
            "interaction_id": interaction.id,
            "response_data": response.response_data,
        },
    )
    _capture_interaction_resolution_observation(
        session=session,
        task=task,
        interaction=interaction,
    )


def list_pending_interactions(self: Any) -> list[InteractionInboxCard]:
    """Retrieve all pending interactions across all tasks, enriched for the inbox."""
    from orchestrator.execution_snapshot_service import (
        _map_human_interaction_snapshot,
        _resolve_task_delivery_metadata,
    )

    with session_scope(self.session_factory) as session:
        repo = HumanInteractionRepository(session)
        rows = repo.list_pending_with_task_context()

        cards = []
        for interaction_row, task_row in rows:
            interaction_snapshot = _map_human_interaction_snapshot(interaction_row)
            delivery_metadata = _resolve_task_delivery_metadata(task_row)
            cards.append(
                InteractionInboxCard(
                    interaction=interaction_snapshot,
                    task_id=task_row.id,
                    task_text=task_row.task_text,
                    status=task_row.status.value if task_row.status else "unknown",
                    repo_url=task_row.repo_url,
                    branch=task_row.branch,
                    priority=task_row.priority,
                    delivery_metadata=delivery_metadata,
                )
            )
        return cards


def record_interaction_response(
    self: Any,
    task_id: str,
    interaction_id: str,
    response: InteractionResponse,
) -> TaskSnapshot | None:
    """Apply an operator response to a pending interaction and trigger task resumption."""
    temporal_signal: tuple[str, object] | None = None
    with session_scope(self.session_factory) as session:
        task_repo = TaskRepository(session)
        interaction_repo = HumanInteractionRepository(session)
        timeline_repo = TaskTimelineRepository(session)

        task = task_repo.get(task_id)
        if not task:
            return None

        interaction, applied = interaction_repo.record_response(
            interaction_id=interaction_id,
            task_id=task_id,
            response_data=response.response_data,
            status=response.status,
        )
        if interaction is None:
            return None

        if applied and interaction.status == HumanInteractionStatus.RESOLVED:
            _persist_resolved_interaction(
                session=session,
                task=task,
                interaction=interaction,
                response=response,
                timeline_repo=timeline_repo,
            )

        session.flush()

        is_temporal = task.orchestration_runtime == OrchestrationRuntime.TEMPORAL
        is_resolved = applied and interaction.status == HumanInteractionStatus.RESOLVED
        if is_temporal and is_resolved:
            interaction_data = interaction.data if isinstance(interaction.data, Mapping) else {}
            is_permission_escalation = (
                interaction_data.get("source") == "worker_permission_escalation"
            )
            if is_permission_escalation:
                resp_data = response.response_data
                approved = resp_data.get("approved", True) if resp_data else True
                temporal_signal = ("handle_permission_escalation", approved)
            elif interaction.interaction_type == HumanInteractionType.PERMISSION:
                resp_data = response.response_data
                approved = resp_data.get("approved", True) if resp_data else True
                temporal_signal = ("handle_approval", approved)
            elif interaction.interaction_type == HumanInteractionType.CLARIFICATION:
                temporal_signal = ("handle_clarification", None)
            if temporal_signal is not None:
                _enqueue_temporal_signal(
                    session,
                    task_id,
                    temporal_signal[0],
                    temporal_signal[1],
                    f"interaction:{interaction.id}:signal",
                )

    return self.get_task(task_id)


def _validate_approval_state(
    self: Any,
    task_id: str,
    approval_state: dict[str, Any] | None,
    approved: bool,
) -> ApprovalDecisionResult | None:
    if approval_state is None:
        return ApprovalDecisionResult(
            status="not_waiting",
            detail="Task is not currently awaiting a manual approval decision.",
        )

    current_status = str(approval_state.get("status") or "").strip().lower()
    requested_status = "approved" if approved else "rejected"
    if current_status in {"approved", "rejected"}:
        if current_status == requested_status:
            return ApprovalDecisionResult(
                status="already_applied",
                task_snapshot=self.get_task(task_id),
            )
        return ApprovalDecisionResult(
            status="conflict",
            detail=(
                "Task approval decision already recorded as "
                f"'{current_status}' and cannot be changed."
            ),
        )
    if current_status != "pending":
        return ApprovalDecisionResult(
            status="not_waiting",
            detail="Task is not currently awaiting a manual approval decision.",
        )
    return None


def _handle_approval_rejection(
    task: Any,
    worker_run_repo: Any,
    decided_at: Any,
    source: str = "api",
) -> None:
    task.status = TaskStatus.FAILED
    task.last_error = f"Manual approval rejected via {source}."
    worker_type = task.chosen_worker or task.worker_override or WorkerType.CODEX
    worker_run_repo.create_for_task(
        task=task,
        worker_type=worker_type,
        workspace_id=None,
        started_at=decided_at,
        finished_at=decided_at,
        status=WorkerRunStatus.FAILURE,
        summary=f"Manual approval rejected via {source}; task remains failed.",
        commands_run=[],
        files_changed_count=0,
        files_changed=[],
        artifact_index=[],
    )


def _resolve_pending_permission_interactions(
    interaction_repo: Any,
    task_id: str,
    *,
    approved: bool,
    source: str,
    reason: str | None,
    decided_at: Any,
) -> None:
    for interaction in interaction_repo.list_by_task(
        task_id=task_id,
        interaction_types=(HumanInteractionType.PERMISSION,),
        statuses=(HumanInteractionStatus.PENDING,),
    ):
        interaction.status = (
            HumanInteractionStatus.RESOLVED if approved else HumanInteractionStatus.REJECTED
        )
        interaction.response_data = {
            "approved": approved,
            "source": source,
            "reason": reason or interaction.summary,
        }
        interaction.updated_at = decided_at


def _apply_approval_mutation(
    task: Any,
    constraints: dict[str, Any],
    worker_run_repo: Any,
    interaction_repo: Any,
    timeline_repo: Any,
    *,
    approved: bool,
    source: str,
    reason: str | None,
    requested_status: str,
    decided_at: Any,
) -> None:
    if approved:
        constraints["requires_approval"] = False
        task.status = TaskStatus.PENDING
        task.last_error = None
    else:
        _handle_approval_rejection(task, worker_run_repo, decided_at, source=source)

    _resolve_pending_permission_interactions(
        interaction_repo,
        task.id,
        approved=approved,
        source=source,
        reason=reason,
        decided_at=decided_at,
    )

    event_type = (
        TimelineEventType.APPROVAL_GRANTED if approved else TimelineEventType.APPROVAL_REJECTED
    )
    timeline_repo.create_next_for_attempt(
        task_id=task.id,
        attempt_number=task.attempt_count,
        event_type=event_type,
        event_key=f"task:{task.id}:approval:{requested_status}",
        message=f"Manual approval {'granted' if approved else 'rejected'} via {source}.",
        payload={"approved": approved, "source": source},
    )
    task.constraints = constraints


def apply_task_approval_decision(
    self: Any,
    *,
    task_id: str,
    approved: bool,
    source: str = "api",
    enqueue_signal: bool = True,
) -> ApprovalDecisionResult:
    """Apply an idempotent approval decision for a paused task."""
    decided_at = utc_now()
    with session_scope(self.session_factory) as session:
        task_repo = TaskRepository(session)
        interaction_repo = HumanInteractionRepository(session)
        worker_run_repo = WorkerRunRepository(session)
        timeline_repo = TaskTimelineRepository(session)

        task = task_repo.get(task_id)
        if task is None:
            return ApprovalDecisionResult(
                status="not_found",
                detail=f"Task '{task_id}' was not found.",
            )
        if task.status in {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}:
            return ApprovalDecisionResult(
                status="conflict",
                detail=(
                    f"Task '{task_id}' is already {task.status.value} "
                    "and cannot accept approval decisions."
                ),
            )

        constraints = dict(task.constraints or {})
        approval_state_raw = constraints.get("approval")
        approval_state = (
            dict(approval_state_raw) if isinstance(approval_state_raw, Mapping) else None
        )
        validation_error = _validate_approval_state(self, task_id, approval_state, approved)
        if validation_error:
            return validation_error

        # We know approval_state is not None after validation
        assert approval_state is not None
        reason = str(approval_state.get("reason") or "").strip() or None
        requested_status = "approved" if approved else "rejected"
        constraints["approval"] = _approval_constraints_payload(
            status=requested_status,
            approval_type=str(approval_state.get("approval_type") or "").strip() or None,
            reason=reason,
            resume_token=str(approval_state.get("resume_token") or "").strip() or None,
            updated_at=decided_at,
            source=source,
            approved=approved,
        )

        _apply_approval_mutation(
            task,
            constraints,
            worker_run_repo,
            interaction_repo,
            timeline_repo,
            approved=approved,
            source=source,
            reason=reason,
            requested_status=requested_status,
            decided_at=decided_at,
        )

        if enqueue_signal and task.orchestration_runtime == OrchestrationRuntime.TEMPORAL:
            _enqueue_approval_signal(session, task_id, approved)
        session.flush()

    snapshot = self.get_task(task_id)
    if snapshot is None:
        return ApprovalDecisionResult(
            status="not_found",
            detail=f"Task '{task_id}' was not found after applying decision.",
        )
    return ApprovalDecisionResult(status="applied", task_snapshot=snapshot)


def cancel_task(self: Any, *, task_id: str) -> TaskSnapshot | None:
    """Terminally cancel a task and record the lifecycle event."""
    with session_scope(self.session_factory) as session:
        task_repo = TaskRepository(session)
        timeline_repo = TaskTimelineRepository(session)

        task, was_cancelled = task_repo.cancel(task_id=task_id)
        if task is None:
            return None
        if was_cancelled:
            TemporalTaskStateRepository(session).delete(task_id=task_id)
            timeline_repo.create_next_for_attempt(
                task_id=task_id,
                attempt_number=task.attempt_count,
                event_type=TimelineEventType.TASK_CANCELLED,
                event_key=f"task:{task_id}:cancelled",
                message="Task was cancelled by operator.",
            )
            if task.orchestration_runtime == OrchestrationRuntime.TEMPORAL:
                temporal_commands = TemporalCommandRepository(session)
                temporal_commands.enqueue(
                    task_id=task_id,
                    command_type="cancel",
                    command_key=f"task:{task_id}:cancel",
                    payload={},
                )
                temporal_commands.supersede_for_cancel(task_id=task_id)
    return self.get_task(task_id)
