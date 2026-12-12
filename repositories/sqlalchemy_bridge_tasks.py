"""Server-side filtered SQLAlchemy repository queries for bridge task observation."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from db.enums import (
    ExecutionPlanNodeStatus,
    HumanInteractionStatus,
    HumanInteractionType,
    TaskStatus,
    TimelineEventType,
)
from db.models import (
    ExecutionPlan,
    ExecutionPlanNode,
    HumanInteraction,
    Task,
    TaskTimelineEvent,
    WorkerRun,
)
from privacy.completion import (
    ReviewVerdict,
    TestVerdict,
    draft_pr_url,
    independent_review_verdict,
    select_test_verdict,
)
from repositories.sqlalchemy_client_tokens import utc_aware

_APPROVAL_INTERACTION_TYPES = frozenset(
    {
        HumanInteractionType.PERMISSION.value,
        HumanInteractionType.REVIEW.value,
        HumanInteractionType.MERGE.value,
    }
)
_FAILURE_EVENT_TYPES = (
    TimelineEventType.TASK_FAILED.value,
    TimelineEventType.INFRA_FAILURE.value,
    TimelineEventType.DELIVERY_FAILED.value,
    TimelineEventType.WORKER_FAILED.value,
    TimelineEventType.WORKER_ERROR.value,
    TimelineEventType.APPROVAL_REJECTED.value,
)


def _enum_str(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _copy_safe_approval_meta(constraints: Mapping[str, Any] | None) -> dict[str, str] | None:
    """Extract only safe scalar approval status fields from task constraints."""
    if not isinstance(constraints, Mapping):
        return None
    raw = constraints.get("approval")
    if not isinstance(raw, Mapping):
        return None
    copied: dict[str, str] = {}
    for key in ("status", "approval_type", "reason"):
        value = raw.get(key)
        if value is not None:
            copied[key] = str(value)
    return copied or None


def _copy_safe_verifier_meta(outcome: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Extract only allowlisted scalar verifier summary fields without raw command logs."""
    if not isinstance(outcome, Mapping):
        return None
    copied: dict[str, Any] = {}
    if "passed" in outcome and isinstance(outcome.get("passed"), bool):
        copied["passed"] = outcome["passed"]
    for key in ("status", "summary", "failure_kind", "next_action_hint"):
        value = outcome.get(key)
        if value is not None:
            copied[key] = str(value)
    return copied or None


@dataclass(frozen=True)
class BridgeObservedTaskRecord:
    """Allowlisted task observation data hydrated only for authorized tasks."""

    task_id: str
    repo_url: str
    branch: str | None
    status: str
    chosen_worker: str | None
    chosen_profile: str | None
    runtime_mode: str | None
    orchestration_runtime: str | None
    attempt_count: int
    created_at: datetime
    updated_at: datetime
    last_error: str | None
    approval_required_flag: bool
    approval_meta: dict[str, str] | None
    latest_run_worker: str | None
    latest_run_status: str | None
    latest_run_summary: str | None
    latest_run_verifier_meta: dict[str, Any] | None
    latest_run_requested_permission: str | None
    latest_run_started_at: datetime | None
    latest_run_finished_at: datetime | None
    pending_interaction_count: int
    pending_approval_count: int
    pending_approval_type: str | None
    pending_approval_reason: str | None
    failed_node_kind: str | None
    failure_event_type: str | None
    failure_event_kind: str | None
    failure_event_hint: str | None
    failure_event_message: str | None
    created_by_client_id: str | None = None
    latest_run_draft_pr_url: str | None = None
    latest_run_changed_files: list[str] | None = None
    latest_run_test_verdict: TestVerdict | None = None
    latest_run_review_verdict: ReviewVerdict | None = None


@dataclass(frozen=True)
class BridgeTaskAttributionRecord:
    """Minimal read-only attribution metadata checked before cancelling a bridge task."""

    task_id: str
    repo_url: str | None
    created_by_client_id: str | None


@dataclass(frozen=True)
class _PendingInteractionSummary:
    total_count: int = 0
    approval_count: int = 0
    approval_type: str | None = None
    approval_reason: str | None = None


@dataclass(frozen=True)
class _FailureEventSummary:
    event_type: str | None = None
    failure_kind: str | None = None
    next_action_hint: str | None = None
    message: str | None = None


def _build_observed_task_record(
    *,
    task: Task,
    latest_run: WorkerRun | None,
    pending: _PendingInteractionSummary,
    failure_event: _FailureEventSummary,
    failed_node_kind: str | None,
) -> BridgeObservedTaskRecord:
    """Assemble one hydrated BridgeObservedTaskRecord from loaded task relations."""
    constraints = task.constraints if isinstance(task.constraints, Mapping) else None
    outcome = latest_run.verifier_outcome if latest_run else None
    verification_items = outcome.get("items") if isinstance(outcome, Mapping) else None
    changed_files = latest_run.files_changed if latest_run else None
    artifact_index = latest_run.artifact_index if latest_run else None
    return BridgeObservedTaskRecord(
        task_id=task.id,
        repo_url=str(task.repo_url),
        branch=task.branch,
        status=_enum_str(task.status) or "pending",
        chosen_worker=_enum_str(task.chosen_worker),
        chosen_profile=task.chosen_profile,
        runtime_mode=_enum_str(task.runtime_mode),
        orchestration_runtime=_enum_str(task.orchestration_runtime),
        attempt_count=int(task.attempt_count or 0),
        created_at=utc_aware(task.created_at),
        updated_at=utc_aware(task.updated_at),
        last_error=task.last_error,
        approval_required_flag=bool(constraints.get("requires_approval") if constraints else False),
        approval_meta=_copy_safe_approval_meta(constraints),
        latest_run_worker=_enum_str(latest_run.worker_type) if latest_run else None,
        latest_run_status=_enum_str(latest_run.status) if latest_run else None,
        latest_run_summary=latest_run.summary if latest_run else None,
        latest_run_verifier_meta=_copy_safe_verifier_meta(
            latest_run.verifier_outcome if latest_run else None
        ),
        latest_run_requested_permission=(latest_run.requested_permission if latest_run else None),
        latest_run_started_at=(
            utc_aware(latest_run.started_at)
            if latest_run and latest_run.started_at is not None
            else None
        ),
        latest_run_finished_at=(
            utc_aware(latest_run.finished_at)
            if latest_run and latest_run.finished_at is not None
            else None
        ),
        pending_interaction_count=pending.total_count,
        pending_approval_count=pending.approval_count,
        pending_approval_type=pending.approval_type,
        pending_approval_reason=pending.approval_reason,
        failed_node_kind=failed_node_kind,
        failure_event_type=failure_event.event_type,
        failure_event_kind=failure_event.failure_kind,
        failure_event_hint=failure_event.next_action_hint,
        failure_event_message=failure_event.message,
        created_by_client_id=task.created_by_client_id,
        latest_run_draft_pr_url=draft_pr_url(latest_run.delivery_metadata if latest_run else None),
        latest_run_changed_files=changed_files if isinstance(changed_files, list) else None,
        latest_run_test_verdict=select_test_verdict(
            verification_items if isinstance(verification_items, list) else ()
        ),
        latest_run_review_verdict=independent_review_verdict(
            artifact_index if isinstance(artifact_index, list) else ()
        ),
    )


class BridgeTaskObservationRepository:
    """Read-only repository enforcing server-side repo filtering before pagination."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def list_authorized_tasks(
        self,
        *,
        authorized_repo_urls: Collection[str],
        statuses: Collection[TaskStatus] | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        updated_after: datetime | None = None,
        updated_before: datetime | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[BridgeObservedTaskRecord], int]:
        """List tasks matching authorized repositories and filters before pagination."""
        url_tuple = tuple(sorted({url for url in authorized_repo_urls if url}))
        if not url_tuple:
            return [], 0

        stmt = self._filtered_task_select(
            authorized_repo_urls=url_tuple,
            statuses=statuses,
            created_after=created_after,
            created_before=created_before,
            updated_after=updated_after,
            updated_before=updated_before,
        )
        total = int(self.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        if total == 0:
            return [], 0

        paged_stmt = (
            stmt.order_by(Task.created_at.desc(), Task.id.desc()).offset(offset).limit(limit)
        )
        tasks: list[Task] = list(self.session.scalars(paged_stmt).all())
        return self._hydrate_records(tasks), total

    def get_authorized_task(
        self,
        task_id: str,
        *,
        authorized_repo_urls: Collection[str],
    ) -> BridgeObservedTaskRecord | None:
        """Fetch one task only if it belongs to one of the authorized repositories."""
        clean_id = task_id.strip()
        url_tuple = tuple(sorted({url for url in authorized_repo_urls if url}))
        if not clean_id or not url_tuple:
            return None

        stmt = self._filtered_task_select(authorized_repo_urls=url_tuple).where(Task.id == clean_id)
        task: Task | None = self.session.scalars(stmt).first()
        if task is None:
            return None
        return self._hydrate_records([task])[0]

    def get_task_attribution_record(self, task_id: str) -> BridgeTaskAttributionRecord | None:
        """Fetch repo and client attribution metadata for fail-closed authorization."""
        clean_id = task_id.strip()
        if not clean_id:
            return None
        row = self.session.execute(
            select(Task.id, Task.repo_url, Task.created_by_client_id).where(Task.id == clean_id)
        ).first()
        if row is None:
            return None
        return BridgeTaskAttributionRecord(
            task_id=str(row.id),
            repo_url=str(row.repo_url) if row.repo_url is not None else None,
            created_by_client_id=(
                str(row.created_by_client_id) if row.created_by_client_id is not None else None
            ),
        )

    def _filtered_task_select(
        self,
        *,
        authorized_repo_urls: tuple[str, ...],
        statuses: Collection[TaskStatus] | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        updated_after: datetime | None = None,
        updated_before: datetime | None = None,
    ) -> Select[Any]:
        stmt = select(Task).where(
            Task.repo_url.is_not(None),
            Task.repo_url.in_(authorized_repo_urls),
        )
        if statuses:
            stmt = stmt.where(Task.status.in_(tuple(statuses)))
        if created_after is not None:
            stmt = stmt.where(Task.created_at >= utc_aware(created_after))
        if created_before is not None:
            stmt = stmt.where(Task.created_at < utc_aware(created_before))
        if updated_after is not None:
            stmt = stmt.where(Task.updated_at >= utc_aware(updated_after))
        if updated_before is not None:
            stmt = stmt.where(Task.updated_at < utc_aware(updated_before))
        return stmt

    def _hydrate_records(self, tasks: list[Task]) -> list[BridgeObservedTaskRecord]:
        if not tasks:
            return []
        task_ids = [task.id for task in tasks]
        latest_runs = self._load_latest_runs(task_ids)
        pending_map = self._load_pending_interactions(task_ids)
        non_completed_tasks = [
            task for task in tasks if _enum_str(task.status) != TaskStatus.COMPLETED.value
        ]
        non_completed_attempts = {
            task.id: int(task.attempt_count or 0) for task in non_completed_tasks
        }
        failed_node_map = (
            self._load_failed_node_kinds([task.id for task in non_completed_tasks])
            if non_completed_tasks
            else {}
        )
        failure_event_map = (
            self._load_latest_failure_events(non_completed_attempts)
            if non_completed_attempts
            else {}
        )
        return [
            _build_observed_task_record(
                task=task,
                latest_run=latest_runs.get(task.id),
                pending=pending_map.get(task.id, _PendingInteractionSummary()),
                failure_event=failure_event_map.get(task.id, _FailureEventSummary()),
                failed_node_kind=failed_node_map.get(task.id),
            )
            for task in tasks
        ]

    def _load_latest_runs(self, task_ids: list[str]) -> dict[str, WorkerRun]:
        stmt = (
            select(WorkerRun)
            .where(WorkerRun.task_id.in_(task_ids))
            .order_by(
                WorkerRun.started_at.desc().nulls_last(),
                WorkerRun.finished_at.desc().nulls_last(),
                WorkerRun.id.desc(),
            )
        )
        runs_by_task: dict[str, WorkerRun] = {}
        for run in self.session.scalars(stmt).all():
            runs_by_task.setdefault(run.task_id, run)
        return runs_by_task

    def _load_pending_interactions(
        self, task_ids: list[str]
    ) -> dict[str, _PendingInteractionSummary]:
        stmt = (
            select(HumanInteraction)
            .where(
                HumanInteraction.task_id.in_(task_ids),
                HumanInteraction.status == HumanInteractionStatus.PENDING,
            )
            .order_by(HumanInteraction.created_at.desc(), HumanInteraction.id.desc())
        )
        counts: dict[str, int] = {}
        approval_counts: dict[str, int] = {}
        first_approval: dict[str, tuple[str | None, str | None]] = {}
        for row in self.session.scalars(stmt).all():
            counts[row.task_id] = counts.get(row.task_id, 0) + 1
            itype = _enum_str(row.interaction_type)
            if itype in _APPROVAL_INTERACTION_TYPES:
                approval_counts[row.task_id] = approval_counts.get(row.task_id, 0) + 1
                first_approval.setdefault(row.task_id, (itype, row.summary))
        return {
            tid: _PendingInteractionSummary(
                total_count=total,
                approval_count=approval_counts.get(tid, 0),
                approval_type=first_approval.get(tid, (None, None))[0],
                approval_reason=first_approval.get(tid, (None, None))[1],
            )
            for tid, total in counts.items()
        }

    def _load_failed_node_kinds(self, task_ids: list[str]) -> dict[str, str]:
        stmt = (
            select(ExecutionPlan.task_id, ExecutionPlanNode.failure_kind)
            .join(ExecutionPlanNode, ExecutionPlanNode.plan_id == ExecutionPlan.id)
            .where(
                ExecutionPlan.task_id.in_(task_ids),
                ExecutionPlanNode.status == ExecutionPlanNodeStatus.FAILED,
                ExecutionPlanNode.failure_kind.is_not(None),
            )
            .order_by(ExecutionPlanNode.updated_at.desc(), ExecutionPlanNode.sequence_number.desc())
        )
        failed: dict[str, str] = {}
        for task_id, failure_kind in self.session.execute(stmt).all():
            if failure_kind:
                failed.setdefault(str(task_id), str(failure_kind))
        return failed

    def _load_latest_failure_events(
        self, current_attempts_by_task: Mapping[str, int]
    ) -> dict[str, _FailureEventSummary]:
        if not current_attempts_by_task:
            return {}
        stmt = (
            select(TaskTimelineEvent)
            .where(
                TaskTimelineEvent.task_id.in_(list(current_attempts_by_task.keys())),
                TaskTimelineEvent.event_type.in_(_FAILURE_EVENT_TYPES),
            )
            .order_by(
                TaskTimelineEvent.attempt_number.desc(),
                TaskTimelineEvent.sequence_number.desc(),
                TaskTimelineEvent.created_at.desc(),
            )
        )
        events: dict[str, _FailureEventSummary] = {}
        for row in self.session.scalars(stmt).all():
            if row.task_id in events:
                continue
            current_attempt = current_attempts_by_task.get(row.task_id, 0)
            if current_attempt > 0 and row.attempt_number != current_attempt:
                continue
            payload = row.payload if isinstance(row.payload, Mapping) else {}
            raw_kind = payload.get("failure_kind")
            raw_hint = payload.get("next_action_hint")
            events[row.task_id] = _FailureEventSummary(
                event_type=_enum_str(row.event_type),
                failure_kind=str(raw_kind) if raw_kind is not None else None,
                next_action_hint=str(raw_hint) if raw_hint is not None else None,
                message=row.message,
            )
        return events
