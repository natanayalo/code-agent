"""Delivery synchronization handlers for GitHub webhooks (M30)."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload
from sqlalchemy.orm.attributes import flag_modified

from db.enums import TimelineEventType
from db.models import Task, WorkerRun
from orchestrator.execution import TaskExecutionService
from orchestrator.github_delivery_reconciliation import (
    _known_superseded_pr_event,
    _prepare_pending_pr_payload,
)
from orchestrator.github_repo import github_repo_spec_from_url
from repositories import InboundDeliveryRepository, TaskTimelineRepository, session_scope

logger = logging.getLogger(__name__)


def _lock_delivery_updates(session: Session, repo_url: str) -> bool:
    """Acquire a delivery transaction lock without waiting on PostgreSQL."""
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        repo = (github_repo_spec_from_url(repo_url) or repo_url).lower()
        digest = hashlib.sha256(f"github-delivery:{repo}".encode()).digest()
        lock_id = int.from_bytes(digest[:8], byteorder="big", signed=True)
        return bool(
            session.scalar(text("SELECT pg_try_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})
        )
    elif dialect == "sqlite":
        session.execute(text("BEGIN IMMEDIATE"))
    return True


def extract_delivery_identifiers(
    payload: dict[str, Any], event: str
) -> tuple[int | None, str | None, str | None]:
    """Extract pr_number, head_sha, and branch_name from a delivery webhook payload."""
    if event == "pull_request":
        pr = payload.get("pull_request") or {}
        return (
            pr.get("number"),
            (pr.get("head") or {}).get("sha"),
            (pr.get("head") or {}).get("ref"),
        )
    if event == "check_run":
        check_run = payload.get("check_run") or {}
        check_suite = check_run.get("check_suite") or {}
        prs = check_run.get("pull_requests") or check_suite.get("pull_requests") or []
        return (
            prs[0].get("number") if prs else None,
            check_run.get("head_sha"),
            check_suite.get("head_branch"),
        )
    if event == "check_suite":
        check_suite = payload.get("check_suite") or {}
        prs = check_suite.get("pull_requests") or []
        return (
            prs[0].get("number") if prs else None,
            check_suite.get("head_sha"),
            check_suite.get("head_branch"),
        )
    return None, None, None


def sync_pr_metadata(
    meta: dict[str, Any],
    pr: dict[str, Any],
    *,
    is_pending: bool = False,
    is_authoritative: bool = False,
) -> bool:
    """Update delivery_metadata dictionary from a pull_request payload.

    Returns True if the PR metadata was applied, False if ignored as older/superseded.
    """
    head_sha = (pr.get("head") or {}).get("sha")
    incoming_updated_at = pr.get("updated_at")
    current_updated_at = meta.get("pr_updated_at")

    if (
        not is_authoritative
        and incoming_updated_at
        and current_updated_at
        and incoming_updated_at < current_updated_at
    ):
        logger.info("Ignoring pull_request event older than current pr_updated_at")
        return False

    current_head = meta.get("head_sha")
    head_history = list(meta.get("head_history") or [])

    if current_head and head_sha and head_sha != current_head:
        has_newer_ordering = bool(
            incoming_updated_at and current_updated_at and incoming_updated_at > current_updated_at
        )
        if (is_pending or head_sha in head_history) and not (
            has_newer_ordering or is_authoritative
        ):
            logger.info("Ignoring pull_request event for an older or superseded head")
            return False

    meta["pr_number"] = pr.get("number")
    meta["pr_url"] = pr.get("html_url")
    meta["pr_node_id"] = pr.get("node_id")
    meta["pr_state"] = "merged" if pr.get("merged") else pr.get("state")
    meta["pr_draft"] = pr.get("draft", False)
    if incoming_updated_at:
        meta["pr_updated_at"] = incoming_updated_at

    if head_sha:
        if current_head != head_sha:
            meta["check_runs"] = [
                c for c in (meta.get("check_runs") or []) if c.get("head_sha") == head_sha
            ]
            meta["ci_status"] = "pending"
            meta["ci_failed_jobs"] = []
            meta["ci_last_checked_at"] = None
        meta["head_sha"] = head_sha
        if head_sha not in head_history:
            head_history.append(head_sha)
        meta["head_history"] = head_history

    if branch_name := (pr.get("head") or {}).get("ref"):
        meta["branch_name"] = branch_name
    if base_branch := (pr.get("base") or {}).get("ref"):
        meta["base_branch"] = base_branch
    return True


def build_check_entry(payload: dict[str, Any], event: str, head_sha: str | None) -> dict[str, Any]:
    """Build a normalized check entry dictionary for a check_run or check_suite."""
    if event == "check_run":
        cr = payload.get("check_run") or {}
        return {
            "id": cr.get("id"),
            "name": cr.get("name") or "unknown",
            "status": cr.get("status") or "unknown",
            "conclusion": cr.get("conclusion"),
            "html_url": cr.get("html_url"),
            "head_sha": head_sha,
        }
    cs = payload.get("check_suite") or {}
    return {
        "id": cs.get("id"),
        "name": (cs.get("app") or {}).get("name") or "Check Suite",
        "status": cs.get("status") or "unknown",
        "conclusion": cs.get("conclusion"),
        "html_url": cs.get("url"),
        "head_sha": head_sha,
    }


def upsert_check_run(meta: dict[str, Any], check_entry: dict[str, Any]) -> bool:
    """Upsert a check run into delivery_metadata and update aggregate CI status.

    Returns True if the check was applied, False if ignored.
    """
    head_sha = check_entry.get("head_sha")
    if not head_sha or (meta.get("head_sha") and head_sha != meta["head_sha"]):
        logger.info("Ignoring GitHub check for a noncurrent or unknown head")
        return False
    if meta.get("head_sha") != head_sha:
        meta["head_sha"] = head_sha

    raw_check_runs = [c for c in (meta.get("check_runs") or []) if c.get("head_sha") == head_sha]

    check_runs = raw_check_runs
    updated = False
    for i, existing in enumerate(check_runs):
        same_id = existing.get("id") is not None and existing.get("id") == check_entry.get("id")
        same_name = bool(existing.get("name") and existing.get("name") == check_entry.get("name"))
        if same_id or same_name:
            check_runs[i] = check_entry
            updated = True
            break
    if not updated:
        check_runs.append(check_entry)
    meta["check_runs"] = check_runs

    failed_jobs = [
        c.get("name")
        for c in check_runs
        if c.get("conclusion") in {"failure", "timed_out", "action_required", "cancelled"}
        and c.get("name")
    ]
    if failed_jobs:
        ci_status = "failed"
    elif any(
        c.get("status") in {"queued", "in_progress"} or c.get("conclusion") is None
        for c in check_runs
    ):
        ci_status = "pending"
    elif any(c.get("conclusion") in {"success", "neutral", "skipped"} for c in check_runs):
        ci_status = "passed"
    else:
        ci_status = "pending"

    meta["ci_status"] = ci_status
    meta["ci_failed_jobs"] = failed_jobs
    meta["ci_last_checked_at"] = datetime.now(UTC).isoformat()
    return True


def find_matching_delivery_run(
    session: Session,
    repo_url: str,
    pr_number: int | None,
    head_sha: str | None,
    branch_name: str | None,
) -> tuple[WorkerRun | None, Task | None]:
    """Find the latest matching WorkerRun and Task for an allowlisted repo."""
    repo_spec = github_repo_spec_from_url(repo_url)
    if not repo_spec:
        return None, None

    run_stmt = (
        select(WorkerRun)
        .join(WorkerRun.task)
        .options(selectinload(WorkerRun.task))
        .where(
            WorkerRun.delivery_metadata.is_not(None),
            Task.repo_url.ilike(f"%{repo_spec}%"),
        )
        .order_by(WorkerRun.started_at.desc(), WorkerRun.id.desc())
        .limit(100)
    )
    branch_matches: list[WorkerRun] = []
    for run in session.scalars(run_stmt):
        if not run.task or github_repo_spec_from_url(run.task.repo_url) != repo_spec:
            continue
        meta = run.delivery_metadata or {}
        if pr_number is not None and meta.get("pr_number") == pr_number:
            return run, run.task
        if head_sha is not None and meta.get("head_sha") == head_sha:
            return run, run.task
        if branch_name is not None and meta.get("branch_name") == branch_name:
            branch_matches.append(run)

    if branch_matches:
        return branch_matches[0], branch_matches[0].task

    task_stmt = (
        select(Task)
        .options(selectinload(Task.worker_runs))
        .where(Task.repo_url.ilike(f"%{repo_spec}%"))
        .order_by(Task.created_at.desc(), Task.id.desc())
        .limit(50)
    )
    for task in session.scalars(task_stmt):
        if github_repo_spec_from_url(task.repo_url) != repo_spec:
            continue
        delivery_branch = (task.constraints or {}).get("delivery_branch")
        if branch_name is not None and (
            task.branch == branch_name or delivery_branch == branch_name
        ):
            latest_run = (
                max(task.worker_runs, key=lambda r: (r.started_at, r.id))
                if task.worker_runs
                else None
            )
            return latest_run, task

    return None, None


def record_delivery_timeline_event(
    *,
    session: Session,
    task: Task,
    event: str,
    action: str | None,
    delivery_id: str,
    pr_number: int | None,
    head_sha: str | None,
    branch_name: str | None,
    worker_run: WorkerRun | None,
    check_entry: dict[str, Any] | None,
    pr_payload: dict[str, Any],
) -> None:
    """Record a deduplicated delivery timeline event on the task."""
    meta = worker_run.delivery_metadata or {} if worker_run else {}
    if event == "pull_request":
        event_type = TimelineEventType.DELIVERY_COMPLETED
        msg = f"GitHub pull request #{pr_number} ({meta.get('pr_state', 'open')})"
        timeline_payload = {
            "event": "pull_request",
            "action": action,
            "pr_number": pr_number,
            "pr_url": meta.get("pr_url") or pr_payload.get("html_url"),
            "pr_state": meta.get("pr_state") or pr_payload.get("state"),
            "pr_draft": meta.get("pr_draft", False),
            "head_sha": head_sha,
            "branch": branch_name,
        }
    else:
        conclusion = check_entry.get("conclusion") if check_entry else None
        is_failed = conclusion in {"failure", "timed_out", "action_required", "cancelled"}
        event_type = (
            TimelineEventType.DELIVERY_FAILED if is_failed else TimelineEventType.DELIVERY_COMPLETED
        )
        name = check_entry.get("name", "check") if check_entry else "check"
        status_str = check_entry.get("status", "unknown") if check_entry else "unknown"
        msg = f"GitHub {event.replace('_', ' ')} '{name}' ({status_str}/{conclusion or 'pending'})"
        timeline_payload = {
            "event": event,
            "action": action,
            "check_run": check_entry,
            "ci_status": meta.get("ci_status"),
            "ci_failed_jobs": meta.get("ci_failed_jobs", []),
        }
        if pr_number is not None:
            timeline_payload["pr_number"] = pr_number
        if head_sha is not None:
            timeline_payload["head_sha"] = head_sha

    source_issue_number = meta.get("source_issue_number")
    source_issue_url = meta.get("source_issue_url")
    if (
        (source_issue_number is None or not source_issue_url)
        and isinstance(task.constraints, dict)
        and isinstance(task.constraints.get("github"), dict)
    ):
        gh_constraints = task.constraints["github"]
        if source_issue_number is None:
            source_issue_number = gh_constraints.get("issue_number")
        if not source_issue_url:
            source_issue_url = gh_constraints.get("issue_url")

    if source_issue_number is not None:
        timeline_payload["source_issue_number"] = source_issue_number
    if source_issue_url:
        timeline_payload["source_issue_url"] = source_issue_url

    timeline_repo = TaskTimelineRepository(session)
    timeline_repo.create_next_for_attempt(
        task_id=task.id,
        attempt_number=task.attempt_count,
        event_type=event_type,
        event_key=f"github_delivery:{delivery_id}",
        message=msg,
        payload=timeline_payload,
    )


def _apply_worker_run_delivery_update(
    worker_run: WorkerRun | None,
    event: str,
    payload: dict[str, Any],
    head_sha: str | None,
    task: Task | None = None,
    *,
    is_pending: bool = False,
    is_authoritative: bool = False,
) -> tuple[dict[str, Any] | None, bool]:
    """Update worker_run delivery metadata and return check_entry and applied status."""
    if worker_run is None:
        return None, event == "pull_request"
    meta = dict(worker_run.delivery_metadata or {})
    target_task = task or getattr(worker_run, "task", None)
    if target_task and isinstance(target_task.constraints, dict):
        gh_constraints = target_task.constraints.get("github")
        if isinstance(gh_constraints, dict):
            issue_num = gh_constraints.get("issue_number")
            if issue_num is not None and not meta.get("source_issue_number"):
                meta["source_issue_number"] = issue_num
            issue_url = gh_constraints.get("issue_url")
            if issue_url and not meta.get("source_issue_url"):
                meta["source_issue_url"] = issue_url
    check_entry: dict[str, Any] | None = None
    applied = True
    if event == "pull_request":
        applied = sync_pr_metadata(
            meta,
            payload.get("pull_request") or {},
            is_pending=is_pending,
            is_authoritative=is_authoritative,
        )
    else:
        check_entry = build_check_entry(payload, event, head_sha)
        applied = upsert_check_run(meta, check_entry)
    if applied:
        worker_run.delivery_metadata = meta
        flag_modified(worker_run, "delivery_metadata")
    return check_entry, applied


def _record_delivery_claim(
    session: Session,
    repository: InboundDeliveryRepository,
    delivery_id: str,
    *,
    task_id: str | None,
) -> None:
    """Retain pending claims and attach reconciled tasks without duplicate inserts."""
    try:
        with session.begin_nested():
            repository.create(channel="github", delivery_id=delivery_id, task_id=task_id)
    except IntegrityError:
        if task_id is not None:
            repository.attach_task_if_unassigned(
                channel="github", delivery_id=delivery_id, task_id=task_id
            )


def _sync_result(
    status: str, task_id: str | None, run: WorkerRun | None, msg: str
) -> tuple[bool, str, bool, str | None, str | None, str | None]:
    return True, status, False, task_id, run.id if run else None, msg


def _ignored_delivery_result(
    session: Session,
    delivery_repo: InboundDeliveryRepository,
    delivery_id: str,
    task: Task,
    worker_run: WorkerRun,
    event: str,
    payload: dict[str, Any],
    head_sha: str | None,
    is_pending: bool,
) -> tuple[bool, str, bool, str | None, str | None, str | None]:
    """Keep uncertain pending checks retryable and settle known stale PR events."""
    meta = worker_run.delivery_metadata or {}
    if is_pending and _known_superseded_pr_event(payload, event, head_sha, meta):
        _record_delivery_claim(session, delivery_repo, delivery_id, task_id=task.id)
    return _sync_result(
        "ignored", task.id, worker_run, f"Ignored older or noncurrent {event} event."
    )


def _sync_matched_delivery(
    *,
    session: Session,
    delivery_repo: InboundDeliveryRepository,
    existing: Any,
    payload: dict[str, Any],
    event: str,
    action: str | None,
    delivery_id: str,
    repo_url: str,
    pr_number: int | None,
    head_sha: str | None,
    branch_name: str | None,
    worker_run: WorkerRun,
    task: Task,
    secret_registry: Any | None = None,
) -> tuple[bool, str, bool, str | None, str | None, str | None]:
    """Reconcile a matched delivery, retaining claims until its state is safe to apply."""
    is_pending = existing is not None and existing.task_id is None
    sync_payload: dict[str, Any] | None = payload
    is_authoritative = False
    if is_pending and event == "pull_request":
        sync_payload, is_authoritative, verification_status = _prepare_pending_pr_payload(
            payload,
            repo_url,
            pr_number,
            head_sha,
            worker_run.delivery_metadata or {},
            session,
            task,
            secret_registry=secret_registry,
        )
        if verification_status:
            detail = (
                "Current GitHub PR state is unavailable; redeliver after verification."
                if verification_status == "pending"
                else "Pending PR event is not the current PR head."
            )
            return _sync_result(verification_status, task.id, worker_run, detail)
    assert sync_payload is not None
    check_entry, applied = _apply_worker_run_delivery_update(
        worker_run,
        event,
        sync_payload,
        head_sha,
        task=task,
        is_pending=is_pending,
        is_authoritative=is_authoritative,
    )
    if not applied:
        return _ignored_delivery_result(
            session,
            delivery_repo,
            delivery_id,
            task,
            worker_run,
            event,
            payload,
            head_sha,
            is_pending,
        )

    record_delivery_timeline_event(
        session=session,
        task=task,
        event=event,
        action=action,
        delivery_id=delivery_id,
        pr_number=pr_number,
        head_sha=head_sha,
        branch_name=branch_name,
        worker_run=worker_run,
        check_entry=check_entry,
        pr_payload=sync_payload.get("pull_request") or {},
    )
    _record_delivery_claim(session, delivery_repo, delivery_id, task_id=task.id)
    return _sync_result(
        "synced", task.id, worker_run, f"Synchronized {event} event onto task {task.id}."
    )


def handle_delivery_sync(
    *,
    payload: dict[str, Any],
    event: str,
    action: str | None,
    delivery_id: str,
    repo_url: str,
    task_service: TaskExecutionService,
) -> tuple[bool, str, bool, str | None, str | None, str | None]:
    """Synchronize pull_request and check_run/check_suite events onto WorkerRun.

    Returns:
        (ok, status, duplicate, task_id, run_id, detail)
    """
    with session_scope(task_service.session_factory) as session:
        if not _lock_delivery_updates(session, repo_url):
            logger.info("GitHub delivery deferred while repository reconciliation is in progress")
            return _sync_result("busy", None, None, "Repository reconciliation is in progress.")
        delivery_repo = InboundDeliveryRepository(session)
        existing = delivery_repo.get_by_channel_delivery(channel="github", delivery_id=delivery_id)
        if existing is not None and existing.task_id is not None:
            return (
                True,
                "duplicate",
                True,
                existing.task_id,
                None,
                "Duplicate delivery deduplicated.",
            )

        pr_number, head_sha, branch_name = extract_delivery_identifiers(payload, event)
        worker_run, task = find_matching_delivery_run(
            session=session,
            repo_url=repo_url,
            pr_number=pr_number,
            head_sha=head_sha,
            branch_name=branch_name,
        )

        if task is None or worker_run is None or not worker_run.delivery_metadata:
            _record_delivery_claim(session, delivery_repo, delivery_id, task_id=None)
            logger.info("GitHub delivery awaiting persisted worker metadata")
            return _sync_result("pending", None, None, "Redeliver after worker metadata persists.")

        from sandbox.secrets import SecretRegistry

        raw_registry = getattr(task_service, "secret_registry", None)
        secret_registry = raw_registry if isinstance(raw_registry, SecretRegistry) else None
        return _sync_matched_delivery(
            session=session,
            delivery_repo=delivery_repo,
            existing=existing,
            payload=payload,
            event=event,
            action=action,
            delivery_id=delivery_id,
            repo_url=repo_url,
            pr_number=pr_number,
            head_sha=head_sha,
            branch_name=branch_name,
            worker_run=worker_run,
            task=task,
            secret_registry=secret_registry,
        )
