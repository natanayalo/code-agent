"""Versioned, allowlisted, repo-scoped task observation service for the M32 bridge."""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC, datetime, time, timedelta
from typing import Final, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session, sessionmaker

from apps.api.client_token_auth import authorize_principal_repo
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from db.enums import TaskStatus, WorkerRunStatus
from orchestrator.github_repo import github_repo_spec_from_url
from privacy.completion import ReviewVerdict, TestVerdict, build_completion_details
from privacy.redaction import sanitize_untrusted_prose
from repositories import BridgeObservedTaskRecord, BridgeTaskObservationRepository, session_scope

BRIDGE_TASK_SCHEMA_VERSION: Final[Literal["v1"]] = "v1"
OPERATOR_TIMEZONE_NAME = "Asia/Jerusalem"
OPERATOR_TIMEZONE = ZoneInfo(OPERATOR_TIMEZONE_NAME)
DEFAULT_BRIDGE_PAGE_LIMIT = 20
MAX_BRIDGE_PAGE_LIMIT = 100
MAX_BRIDGE_PROSE_CHARS = 500
MAX_BRIDGE_HINT_CHARS = 128
UNTRUSTED_PROSE_FIELDS: tuple[str, ...] = (
    "result_summary",
    "changed_files",
    "failure.error_summary",
    "failure.next_action_hint",
    "approval.reason",
)
_FAILURE_HINT_BY_KIND: dict[str, str] = {
    "permission_denied": "request_higher_permission",
    "test_regression": "inspect_test_failures",
    "timeout": "inspect_workspace_artifacts",
    "auth_error": "fix_provider_prerequisites",
    "quota_exhausted": "fix_provider_prerequisites",
    "provider_error": "fix_provider_prerequisites",
    "sandbox_infra": "inspect_worker_configuration",
    "incomplete_delivery": "inspect_delivery_status",
    "approval_rejected": "review_rejected_approval",
}


class SafeObservationModel(BaseModel):
    """Strict allowlisted base schema rejecting undeclared fields."""

    model_config = ConfigDict(extra="forbid")


class SafeTaskWorker(SafeObservationModel):
    """Sanitized worker execution summary without internal workspace or command logs."""

    chosen_worker: str | None = None
    chosen_profile: str | None = None
    runtime_mode: str | None = None
    latest_run_worker: str | None = None
    latest_run_status: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class SafeTaskApproval(SafeObservationModel):
    """Sanitized approval requirement summary without interaction payloads or tokens."""

    required: bool = False
    status: str | None = None
    approval_type: str | None = None
    reason: str | None = None


class SafeTaskFailure(SafeObservationModel):
    """Structured failure projection with bounded, redacted error prose."""

    failure_kind: str
    next_action_hint: str | None = None
    source: Literal["verifier", "worker_node", "timeline", "worker_run", "task"]
    error_summary: str | None = None


class SafeTaskSummary(SafeObservationModel):
    """Versioned, allowlisted bridge task summary."""

    schema_version: Literal["v1"] = BRIDGE_TASK_SCHEMA_VERSION
    task_id: str
    repo_key: str
    branch: str | None = None
    status: str
    created_by_client_id: str | None = None
    created_at: datetime
    updated_at: datetime
    worker: SafeTaskWorker
    approval: SafeTaskApproval
    result_summary: str | None = None
    failure: SafeTaskFailure | None = None
    pr_url: str | None = None
    changed_files: tuple[str, ...] = ()
    test_verdict: TestVerdict | None = None
    review_verdict: ReviewVerdict | None = None
    prose_trust: Literal["untrusted_external"] = "untrusted_external"
    untrusted_fields: tuple[str, ...] = UNTRUSTED_PROSE_FIELDS


class SafeTaskDetail(SafeTaskSummary):
    """Versioned, allowlisted single-task bridge projection."""

    attempt_count: int = Field(ge=0)
    orchestration_runtime: str | None = None
    pending_interaction_count: int = Field(ge=0)
    has_verifier_report: bool = False


class SafeTaskFilterSummary(SafeObservationModel):
    """Normalized server-side filters applied before pagination."""

    repo_key: str | None = None
    statuses: list[str] = Field(default_factory=list)
    time_window: Literal["today"] | None = None
    time_field: Literal["created_at", "updated_at"] = "created_at"
    timezone: str = OPERATOR_TIMEZONE_NAME
    created_after: datetime | None = None
    created_before: datetime | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None


class SafeTaskListResponse(SafeObservationModel):
    """Paginated response envelope for safe bridge task listing."""

    schema_version: Literal["v1"] = BRIDGE_TASK_SCHEMA_VERSION
    items: list[SafeTaskSummary]
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=MAX_BRIDGE_PAGE_LIMIT)
    offset: int = Field(ge=0)
    has_more: bool
    applied_filters: SafeTaskFilterSummary
    prose_trust: Literal["untrusted_external"] = "untrusted_external"


class ResolvedTimeFilters(SafeObservationModel):
    """UTC-normalized half-open interval bounds for task list queries."""

    time_window: Literal["today"] | None = None
    time_field: Literal["created_at", "updated_at"] = "created_at"
    created_after: datetime | None = None
    created_before: datetime | None = None
    updated_after: datetime | None = None
    updated_before: datetime | None = None


class BridgeTaskNotFoundError(Exception):
    """Raised identically for nonexistent, unassigned, or out-of-grant tasks."""


def ensure_utc_interval_bound(value: datetime | None, *, field_name: str) -> datetime | None:
    """Validate that an interval boundary is timezone-aware and normalize to UTC."""
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (include 'Z' or UTC offset).")
    return value.astimezone(UTC)


def resolve_asia_jerusalem_day_bounds(
    now: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Return the UTC [start, end) half-open bounds for 'today' in Asia/Jerusalem."""
    reference_utc = (
        ensure_utc_interval_bound(now, field_name="now") if now is not None else datetime.now(UTC)
    )
    assert reference_utc is not None
    local_date = reference_utc.astimezone(OPERATOR_TIMEZONE).date()
    next_local_date = local_date + timedelta(days=1)
    start_utc = datetime.combine(local_date, time.min, tzinfo=OPERATOR_TIMEZONE).astimezone(UTC)
    end_utc = datetime.combine(next_local_date, time.min, tzinfo=OPERATOR_TIMEZONE).astimezone(UTC)
    return start_utc, end_utc


def resolve_task_time_filters(
    *,
    time_window: Literal["today"] | None = None,
    time_field: Literal["created_at", "updated_at"] = "created_at",
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    now: datetime | None = None,
) -> ResolvedTimeFilters:
    """Validate and normalize timezone-aware task interval filters to UTC."""
    c_after = ensure_utc_interval_bound(created_after, field_name="created_after")
    c_before = ensure_utc_interval_bound(created_before, field_name="created_before")
    u_after = ensure_utc_interval_bound(updated_after, field_name="updated_after")
    u_before = ensure_utc_interval_bound(updated_before, field_name="updated_before")

    if c_after is not None and c_before is not None and c_after > c_before:
        raise ValueError("created_after must be earlier than or equal to created_before.")
    if u_after is not None and u_before is not None and u_after > u_before:
        raise ValueError("updated_after must be earlier than or equal to updated_before.")

    if time_window == "today":
        if time_field == "created_at" and (c_after is not None or c_before is not None):
            raise ValueError("Cannot combine time_window='today' with created_after/before.")
        if time_field == "updated_at" and (u_after is not None or u_before is not None):
            raise ValueError("Cannot combine time_window='today' with updated_after/before.")
        day_start, day_end = resolve_asia_jerusalem_day_bounds(now)
        if time_field == "updated_at":
            u_after, u_before = day_start, day_end
        else:
            c_after, c_before = day_start, day_end

    return ResolvedTimeFilters(
        time_window=time_window,
        time_field=time_field,
        created_after=c_after,
        created_before=c_before,
        updated_after=u_after,
        updated_before=u_before,
    )


def _candidate_repo_aliases(configured_url: str) -> set[str]:
    """Generate safe URL normalization aliases for a configured repository URL."""
    stripped = configured_url.strip()
    if not stripped:
        return set()
    aliases = {stripped, stripped.rstrip("/")}
    base = stripped.rstrip("/")
    if base.endswith(".git"):
        aliases.add(base[:-4])
    else:
        aliases.add(f"{base}.git")
    repo_slug = github_repo_spec_from_url(stripped)
    if repo_slug is not None:
        aliases.add(f"https://github.com/{repo_slug}.git")
        aliases.add(f"https://github.com/{repo_slug}")
        aliases.add(f"git@github.com:{repo_slug}.git")
    return {alias for alias in aliases if alias}


def resolve_authorized_repo_url_map(
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    repo_key: str | None = None,
    operation: str = "bridge.tasks",
) -> tuple[dict[str, str], str | None]:
    """Build a fail-closed mapping from allowed DB repo_url strings to authorized repo keys."""
    normalized_repo_key: str | None = None
    authorized_keys = principal.authorized_repo_keys(system_config)
    if repo_key is not None:
        normalized_repo_key = repo_key.strip()
        if not normalized_repo_key:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"code": "invalid_query", "detail": "repo_key must not be blank."},
            )
        authorize_principal_repo(
            principal=principal,
            system_config=system_config,
            repo_key=normalized_repo_key,
            operation=operation,
        )
        selected_keys = [normalized_repo_key]
    else:
        selected_keys = sorted(authorized_keys)

    if not selected_keys:
        return {}, normalized_repo_key

    alias_owners: dict[str, set[str]] = {}
    for cfg_key, cfg_url in system_config.allowed_repos.items():
        for alias in _candidate_repo_aliases(cfg_url):
            alias_owners.setdefault(alias, set()).add(cfg_key)

    url_to_repo_key: dict[str, str] = {}
    for key in selected_keys:
        raw_url = (system_config.allowed_repos.get(key) or "").strip()
        if not raw_url:
            continue
        url_to_repo_key.setdefault(raw_url, key)
        for alias in _candidate_repo_aliases(raw_url):
            if alias_owners.get(alias) == {key}:
                url_to_repo_key.setdefault(alias, key)
    return url_to_repo_key, normalized_repo_key


def _extract_safe_worker(record: BridgeObservedTaskRecord) -> SafeTaskWorker:
    return SafeTaskWorker(
        chosen_worker=record.chosen_worker,
        chosen_profile=record.chosen_profile,
        runtime_mode=record.runtime_mode,
        latest_run_worker=record.latest_run_worker,
        latest_run_status=record.latest_run_status,
        started_at=record.latest_run_started_at,
        finished_at=record.latest_run_finished_at,
    )


def _extract_safe_approval(record: BridgeObservedTaskRecord) -> SafeTaskApproval:
    meta = record.approval_meta or {}
    approval_status = meta.get("status")
    if approval_status is None and record.pending_approval_count > 0:
        approval_status = "pending"
    approval_type = meta.get("approval_type") or record.pending_approval_type
    raw_reason = meta.get("reason") or record.pending_approval_reason
    required = (
        record.approval_required_flag
        or approval_status == "pending"
        or record.pending_approval_count > 0
    )
    return SafeTaskApproval(
        required=required,
        status=approval_status,
        approval_type=approval_type,
        reason=sanitize_untrusted_prose(raw_reason, max_chars=MAX_BRIDGE_PROSE_CHARS),
    )


def _extract_safe_failure(record: BridgeObservedTaskRecord) -> SafeTaskFailure | None:
    if record.status == TaskStatus.COMPLETED.value:
        return None
    approval_meta = record.approval_meta or {}
    run_failed = record.latest_run_status in {
        WorkerRunStatus.FAILURE.value,
        WorkerRunStatus.ERROR.value,
    }
    verifier = record.latest_run_verifier_meta or {}
    verifier_failed = verifier.get("passed") is False
    is_failed = (
        record.status == TaskStatus.FAILED.value
        or run_failed
        or verifier_failed
        or approval_meta.get("status") == "rejected"
        or record.failure_event_kind is not None
    )
    if not is_failed:
        return None

    source: Literal["verifier", "worker_node", "timeline", "worker_run", "task"]
    failure_kind: str
    if verifier.get("failure_kind"):
        failure_kind = str(verifier["failure_kind"])
        source = "verifier"
    elif record.failed_node_kind:
        failure_kind = record.failed_node_kind
        source = "worker_node"
    elif record.failure_event_kind:
        failure_kind = record.failure_event_kind
        source = "timeline"
    elif approval_meta.get("status") == "rejected":
        failure_kind = "approval_rejected"
        source = "task"
    elif record.latest_run_requested_permission:
        failure_kind = "permission_denied"
        source = "worker_run"
    elif record.failure_event_type == "infra_failure":
        failure_kind = "sandbox_infra"
        source = "timeline"
    elif record.failure_event_type == "delivery_failed":
        failure_kind = "incomplete_delivery"
        source = "timeline"
    else:
        failure_kind = "unknown"
        source = "worker_run" if run_failed else "task"

    raw_hint = verifier.get("next_action_hint") or record.failure_event_hint
    if raw_hint is not None:
        next_action_hint: str | None = sanitize_untrusted_prose(
            str(raw_hint), max_chars=MAX_BRIDGE_HINT_CHARS
        ) or _FAILURE_HINT_BY_KIND.get(failure_kind)
    elif record.latest_run_requested_permission:
        next_action_hint = "request_higher_permission"
    else:
        next_action_hint = _FAILURE_HINT_BY_KIND.get(failure_kind)

    raw_error = (
        record.last_error
        or (str(verifier["summary"]) if verifier_failed and verifier.get("summary") else None)
        or record.failure_event_message
        or (record.latest_run_summary if run_failed else None)
    )
    return SafeTaskFailure(
        failure_kind=failure_kind,
        next_action_hint=next_action_hint,
        source=source,
        error_summary=sanitize_untrusted_prose(raw_error, max_chars=MAX_BRIDGE_PROSE_CHARS),
    )


def _extract_safe_result_summary(record: BridgeObservedTaskRecord) -> str | None:
    verifier = record.latest_run_verifier_meta or {}
    raw_summary = record.latest_run_summary
    if raw_summary is None and verifier.get("summary"):
        raw_summary = str(verifier["summary"])
    return sanitize_untrusted_prose(raw_summary, max_chars=MAX_BRIDGE_PROSE_CHARS)


def project_safe_task_summary(
    record: BridgeObservedTaskRecord,
    *,
    repo_key: str,
) -> SafeTaskSummary:
    """Project an authorized repository record into a versioned SafeTaskSummary."""
    completion = {}
    if record.status in (TaskStatus.COMPLETED.value, TaskStatus.FAILED.value):
        completion = asdict(
            build_completion_details(
                repo_spec=github_repo_spec_from_url(record.repo_url),
                pr_url=(
                    record.latest_run_draft_pr_url
                    if record.status == TaskStatus.COMPLETED.value
                    else None
                ),
                files_changed=record.latest_run_changed_files or (),
                test_verdict=record.latest_run_test_verdict,
                review_verdict=record.latest_run_review_verdict,
            )
        )
    return SafeTaskSummary(
        task_id=record.task_id,
        repo_key=repo_key,
        branch=record.branch,
        status=record.status,
        created_by_client_id=record.created_by_client_id,
        created_at=record.created_at,
        updated_at=record.updated_at,
        worker=_extract_safe_worker(record),
        approval=_extract_safe_approval(record),
        result_summary=_extract_safe_result_summary(record),
        failure=_extract_safe_failure(record),
        **completion,
    )


def project_safe_task_detail(
    record: BridgeObservedTaskRecord,
    *,
    repo_key: str,
) -> SafeTaskDetail:
    """Project an authorized repository record into a versioned SafeTaskDetail."""
    return SafeTaskDetail(
        **project_safe_task_summary(record, repo_key=repo_key).model_dump(),
        attempt_count=record.attempt_count,
        orchestration_runtime=record.orchestration_runtime,
        pending_interaction_count=record.pending_interaction_count,
        has_verifier_report=bool(record.latest_run_verifier_meta),
    )


def list_safe_tasks(
    session_factory: sessionmaker[Session],
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    repo_key: str | None = None,
    statuses: list[TaskStatus] | None = None,
    time_window: Literal["today"] | None = None,
    time_field: Literal["created_at", "updated_at"] = "created_at",
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    updated_after: datetime | None = None,
    updated_before: datetime | None = None,
    limit: int = DEFAULT_BRIDGE_PAGE_LIMIT,
    offset: int = 0,
    now: datetime | None = None,
) -> SafeTaskListResponse:
    """Query authorized tasks with pre-pagination repo filtering and safe projection."""
    if limit < 1 or limit > MAX_BRIDGE_PAGE_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_BRIDGE_PAGE_LIMIT}.")
    if offset < 0:
        raise ValueError("offset must be greater than or equal to 0.")

    url_to_repo_key, normalized_repo_key = resolve_authorized_repo_url_map(
        principal=principal,
        system_config=system_config,
        repo_key=repo_key,
        operation="bridge.list_tasks",
    )
    resolved_times = resolve_task_time_filters(
        time_window=time_window,
        time_field=time_field,
        created_after=created_after,
        created_before=created_before,
        updated_after=updated_after,
        updated_before=updated_before,
        now=now,
    )
    unique_statuses = list(dict.fromkeys(statuses or []))

    records: list[BridgeObservedTaskRecord]
    if not url_to_repo_key:
        records, total = [], 0
    else:
        with session_scope(session_factory) as session:
            repo = BridgeTaskObservationRepository(session)
            records, total = repo.list_authorized_tasks(
                authorized_repo_urls=list(url_to_repo_key.keys()),
                statuses=unique_statuses or None,
                created_after=resolved_times.created_after,
                created_before=resolved_times.created_before,
                updated_after=resolved_times.updated_after,
                updated_before=resolved_times.updated_before,
                limit=limit,
                offset=offset,
            )

    items = [
        project_safe_task_summary(rec, repo_key=url_to_repo_key[rec.repo_url])
        for rec in records
        if rec.repo_url in url_to_repo_key
    ]
    return SafeTaskListResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
        applied_filters=SafeTaskFilterSummary(
            repo_key=normalized_repo_key,
            statuses=[item.value for item in unique_statuses],
            time_window=resolved_times.time_window,
            time_field=resolved_times.time_field,
            created_after=resolved_times.created_after,
            created_before=resolved_times.created_before,
            updated_after=resolved_times.updated_after,
            updated_before=resolved_times.updated_before,
        ),
    )


def get_safe_task(
    session_factory: sessionmaker[Session],
    *,
    task_id: str,
    principal: ClientPrincipal,
    system_config: SystemConfig,
) -> SafeTaskDetail:
    """Return SafeTaskDetail or raise BridgeTaskNotFoundError when unauthorized."""
    url_to_repo_key, _ = resolve_authorized_repo_url_map(
        principal=principal,
        system_config=system_config,
        operation="bridge.get_task",
    )
    if not url_to_repo_key:
        raise BridgeTaskNotFoundError(task_id)

    with session_scope(session_factory) as session:
        record = BridgeTaskObservationRepository(session).get_authorized_task(
            task_id,
            authorized_repo_urls=list(url_to_repo_key.keys()),
        )

    if record is None or record.repo_url not in url_to_repo_key:
        raise BridgeTaskNotFoundError(task_id)
    return project_safe_task_detail(record, repo_key=url_to_repo_key[record.repo_url])
