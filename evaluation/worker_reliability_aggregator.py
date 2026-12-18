"""Live operational reliability & cost aggregator across 30d and 90d windows."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from db.base import utc_now
from db.enums import CanonicalStage, CostUnit, TaskStatus, TrafficSource
from db.models import Task, WorkerRun
from db.worker_reliability_models import WorkerAttemptUsage
from evaluation.provider_reliability_stages import (
    check_task_stages,
    determine_task_mutation_mode,
    resolve_failure_kind,
)


def _utc_aware(value: datetime) -> datetime:
    return value.replace(tzinfo=value.tzinfo or UTC)


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return round(sorted_values[0], 4)
    pos = (len(sorted_values) - 1) * pct
    low = int(pos)
    high = min(low + 1, len(sorted_values) - 1)
    frac = pos - low
    return round(sorted_values[low] * (1.0 - frac) + sorted_values[high] * frac, 4)


def _digest_payload(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class ProviderCostSummary(BaseModel):
    """Strictly separated cost metrics keeping USD, estimated credits, and unknown distinct."""

    model_config = ConfigDict(extra="forbid")

    total_attempts: int = 0
    usage_available_attempts: int = 0
    priced_cost_attempts: int = 0
    unknown_cost_count: int = 0
    usage_coverage_rate: float = 0.0
    cost_coverage_rate: float = 0.0
    dominant_cost_unit: str = CostUnit.UNKNOWN.value
    pricing_versions: list[str] = Field(default_factory=list)
    total_billed_usd: float | None = None
    cost_per_attempted_task_usd: float | None = None
    cost_per_verified_delivery_usd: float | None = None
    total_estimated_credits: float | None = None
    cost_per_attempted_task_credits: float | None = None
    cost_per_verified_delivery_credits: float | None = None
    spend_by_stage_usd: dict[str, float] = Field(default_factory=dict)
    spend_by_stage_credits: dict[str, float] = Field(default_factory=dict)


class ProviderWindowMetrics(BaseModel):
    """Aggregated operational reliability and cost metrics for one provider/window."""

    model_config = ConfigDict(extra="forbid")

    worker_type: str
    attempted_tasks: int = 0
    verified_delivery_count: int = 0
    verified_delivery_rate: float = 0.0
    workflow_completion_count: int = 0
    workflow_completion_rate: float = 0.0
    missing_verification_count: int = 0
    missing_verification_rate: float = 0.0
    first_pass_success_count: int = 0
    first_pass_success_rate: float = 0.0
    intervention_count: int = 0
    intervention_rate: float = 0.0
    legacy_incomplete_usage_tasks: int = 0
    median_latency_seconds: float | None = None
    p90_latency_seconds: float | None = None
    failure_reasons: dict[str, int] = Field(default_factory=dict)
    cost: ProviderCostSummary = Field(default_factory=ProviderCostSummary)


class OperationalWindowReport(BaseModel):
    """Windowed operational snapshot (e.g. 30d or 90d) across live traffic."""

    model_config = ConfigDict(extra="forbid")

    window_days: int
    window_start: datetime
    window_end: datetime
    excluded_benchmark_tasks: int = 0
    providers: dict[str, ProviderWindowMetrics] = Field(default_factory=dict)
    evidence_digest: str


def _is_benchmark_or_excluded_task(task: Task) -> bool:
    constraints = task.constraints if isinstance(task.constraints, dict) else {}
    if constraints.get("exclude_from_provider_reliability") is True:
        return True
    if (
        str(constraints.get("traffic_source") or "").strip().lower()
        == TrafficSource.BENCHMARK.value
    ):
        return True
    return False


def _task_worker_type(task: Task, runs: list[WorkerRun], usages: list[WorkerAttemptUsage]) -> str:
    if task.chosen_worker:
        return task.chosen_worker.value
    if task.worker_override:
        return task.worker_override.value
    if runs:
        return runs[-1].worker_type.value
    if usages:
        return usages[0].worker_type
    return "unknown"


def _has_explicit_acceptance_pass(task: Task, runs: list[WorkerRun], v_passed: bool) -> bool:
    constraints = task.constraints if isinstance(task.constraints, dict) else {}
    spec = task.task_spec or {}
    if v_passed and (spec.get("verification_commands") or constraints.get("verification_commands")):
        return True
    for run in runs:
        outcome = run.verifier_outcome if isinstance(run.verifier_outcome, dict) else {}
        if outcome.get("acceptance_verified") is True:
            return True
        if any(
            isinstance(item, dict)
            and item.get("label") == "independent_verifier"
            and item.get("status") == "passed"
            and not str(item.get("reason_code") or "").startswith("skip_")
            for item in outcome.get("items") or []
        ):
            return True
    return False


def _classify_task_delivery(task: Task, runs: list[WorkerRun]) -> tuple[bool, bool, bool]:
    """Return (workflow_completed, verified_delivery, missing_verification)."""
    completed = task.status == TaskStatus.COMPLETED
    if not completed:
        return False, False, False

    mode = determine_task_mutation_mode(task.task_spec, task.constraints, task.chosen_profile)
    _disp, _exec_ok, v_app, v_passed, _r_app, _r_ok, d_app, d_passed = check_task_stages(task, runs)
    explicit_pass = _has_explicit_acceptance_pass(task, runs, v_passed)

    if mode == "read_only":
        if explicit_pass:
            return True, True, False
        # Approved decision: live read-only investigations without explicit acceptance check
        # are NEVER silently promoted to verified_delivery.
        return True, False, True

    # Mutation tasks require verification or delivery verification when applicable.
    if v_passed or explicit_pass or (d_app and d_passed):
        return True, True, False
    if not v_app and not d_app:
        return True, False, True
    return True, False, False


def _task_duration_seconds(
    task: Task, runs: list[WorkerRun], usages: list[WorkerAttemptUsage]
) -> float | None:
    run_durations = [
        (run.finished_at - run.started_at).total_seconds()
        for run in runs
        if run.started_at is not None and run.finished_at is not None
    ]
    positive = [d for d in run_durations if d >= 0.0]
    if positive:
        return sum(positive)
    usage_durations = [u.duration_seconds for u in usages if u.duration_seconds is not None]
    if usage_durations:
        return sum(d for d in usage_durations if d >= 0.0)
    if task.created_at is not None and task.updated_at is not None:
        delta = (_utc_aware(task.updated_at) - _utc_aware(task.created_at)).total_seconds()
        return delta if delta >= 0.0 else None
    return None


def _summarize_provider_costs(
    usages: list[WorkerAttemptUsage],
    *,
    attempted_tasks: int,
    verified_delivery_count: int,
    legacy_incomplete_tasks: int,
) -> ProviderCostSummary:
    total_attempts = len(usages) + legacy_incomplete_tasks
    usage_avail = sum(1 for u in usages if u.usage_available)
    usd_rows = [u for u in usages if u.cost_unit == CostUnit.USD and u.billed_usd is not None]
    credit_rows = [
        u
        for u in usages
        if u.cost_unit == CostUnit.STANDARD_CREDITS and u.estimated_credits is not None
    ]
    priced_count = len(usd_rows) + len(credit_rows)
    unknown_count = (len(usages) - priced_count) + legacy_incomplete_tasks

    usage_cov = round(usage_avail / total_attempts, 4) if total_attempts else 0.0
    cost_cov = round(priced_count / total_attempts, 4) if total_attempts else 0.0

    stage_usd: dict[str, float] = defaultdict(float)
    for row in usd_rows:
        stage_usd[row.stage.value] += float(row.billed_usd or 0.0)

    stage_credits: dict[str, float] = defaultdict(float)
    for row in credit_rows:
        stage_credits[row.stage.value] += float(row.estimated_credits or 0.0)

    total_usd = round(sum(float(r.billed_usd or 0.0) for r in usd_rows), 6) if usd_rows else None
    total_credits = (
        round(sum(float(r.estimated_credits or 0.0) for r in credit_rows), 6)
        if credit_rows
        else None
    )

    if usd_rows and not credit_rows:
        dominant_unit = CostUnit.USD.value
    elif credit_rows and not usd_rows:
        dominant_unit = CostUnit.STANDARD_CREDITS.value
    else:
        dominant_unit = CostUnit.UNKNOWN.value

    pricing_versions = sorted({r.pricing_version for r in usages if r.pricing_version})
    return ProviderCostSummary(
        total_attempts=total_attempts,
        usage_available_attempts=usage_avail,
        priced_cost_attempts=priced_count,
        unknown_cost_count=unknown_count,
        usage_coverage_rate=usage_cov,
        cost_coverage_rate=cost_cov,
        dominant_cost_unit=dominant_unit,
        pricing_versions=pricing_versions,
        total_billed_usd=total_usd,
        cost_per_attempted_task_usd=(
            round(total_usd / attempted_tasks, 6)
            if total_usd is not None and attempted_tasks > 0
            else None
        ),
        cost_per_verified_delivery_usd=(
            round(total_usd / verified_delivery_count, 6)
            if total_usd is not None and verified_delivery_count > 0
            else None
        ),
        total_estimated_credits=total_credits,
        cost_per_attempted_task_credits=(
            round(total_credits / attempted_tasks, 6)
            if total_credits is not None and attempted_tasks > 0
            else None
        ),
        cost_per_verified_delivery_credits=(
            round(total_credits / verified_delivery_count, 6)
            if total_credits is not None and verified_delivery_count > 0
            else None
        ),
        spend_by_stage_usd={k: round(v, 6) for k, v in sorted(stage_usd.items())},
        spend_by_stage_credits={k: round(v, 6) for k, v in sorted(stage_credits.items())},
    )


def _aggregate_provider_metrics(
    provider: str,
    provider_tasks: list[Task],
    live_usages_by_task: dict[str, list[WorkerAttemptUsage]],
) -> ProviderWindowMetrics:
    attempted = len(provider_tasks)
    verified = 0
    completed = 0
    missing_verif = 0
    first_pass = 0
    interventions = 0
    legacy_incomplete = 0
    latencies: list[float] = []
    failures: Counter[str] = Counter()
    provider_usages: list[WorkerAttemptUsage] = []

    for task in provider_tasks:
        runs = sorted(task.worker_runs, key=lambda r: (r.started_at, r.id))
        usages = live_usages_by_task.get(task.id, [])
        provider_usages.extend(usages)
        if not usages:
            legacy_incomplete += 1

        is_completed, is_verified, is_missing_verif = _classify_task_delivery(task, runs)
        if is_completed:
            completed += 1
        if is_verified:
            verified += 1
        if is_missing_verif:
            missing_verif += 1

        had_intervention = bool(task.human_interactions) or (task.attempt_count > 1)
        if had_intervention:
            interventions += 1
        execution_attempts = sum(
            usage.stage
            in {CanonicalStage.CODING, CanonicalStage.INVESTIGATION, CanonicalStage.SCOUT}
            for usage in usages
        )
        if is_completed and not had_intervention and len(runs) <= 1 and execution_attempts <= 1:
            first_pass += 1

        if task.status in {TaskStatus.FAILED, TaskStatus.CANCELLED}:
            reason = (
                "cancelled"
                if task.status == TaskStatus.CANCELLED
                else resolve_failure_kind(task, False, runs) or "unknown"
            )
            failures[reason] += 1

        dur = _task_duration_seconds(task, runs, usages)
        if dur is not None:
            latencies.append(dur)

    latencies.sort()
    cost_summary = _summarize_provider_costs(
        provider_usages,
        attempted_tasks=attempted,
        verified_delivery_count=verified,
        legacy_incomplete_tasks=legacy_incomplete,
    )
    return ProviderWindowMetrics(
        worker_type=provider,
        attempted_tasks=attempted,
        verified_delivery_count=verified,
        verified_delivery_rate=round(verified / attempted, 4) if attempted else 0.0,
        workflow_completion_count=completed,
        workflow_completion_rate=round(completed / attempted, 4) if attempted else 0.0,
        missing_verification_count=missing_verif,
        missing_verification_rate=round(missing_verif / attempted, 4) if attempted else 0.0,
        first_pass_success_count=first_pass,
        first_pass_success_rate=round(first_pass / attempted, 4) if attempted else 0.0,
        intervention_count=interventions,
        intervention_rate=round(interventions / attempted, 4) if attempted else 0.0,
        legacy_incomplete_usage_tasks=legacy_incomplete,
        median_latency_seconds=_percentile(latencies, 0.50),
        p90_latency_seconds=_percentile(latencies, 0.90),
        failure_reasons=dict(sorted(failures.items())),
        cost=cost_summary,
    )


def aggregate_operational_window(
    session: Session,
    *,
    window_days: int,
    as_of: datetime | None = None,
) -> OperationalWindowReport:
    """Compute live operational reliability & cost metrics strictly isolated from benchmarks."""
    end_dt = _utc_aware(as_of or utc_now())
    start_dt = end_dt - timedelta(days=window_days)

    tasks_stmt = (
        select(Task)
        .options(
            selectinload(Task.worker_runs),
            selectinload(Task.timeline_events),
            selectinload(Task.human_interactions),
        )
        .where(Task.created_at >= start_dt, Task.created_at <= end_dt)
        .order_by(Task.created_at.asc(), Task.id.asc())
    )
    benchmark_task_ids = set(
        session.scalars(
            select(WorkerAttemptUsage.task_id)
            .join(Task, Task.id == WorkerAttemptUsage.task_id)
            .where(
                Task.created_at >= start_dt,
                Task.created_at <= end_dt,
                WorkerAttemptUsage.traffic_source == TrafficSource.BENCHMARK,
            )
            .distinct()
        )
    )

    live_tasks: list[Task] = []
    excluded_benchmarks = 0
    for task in session.scalars(tasks_stmt):
        if task.id in benchmark_task_ids or _is_benchmark_or_excluded_task(task):
            excluded_benchmarks += 1
            continue
        live_tasks.append(task)

    live_task_ids = {t.id for t in live_tasks}
    live_usages_by_task: dict[str, list[WorkerAttemptUsage]] = defaultdict(list)
    if live_task_ids:
        usage_stmt = select(WorkerAttemptUsage).where(
            WorkerAttemptUsage.task_id.in_(list(live_task_ids)),
            WorkerAttemptUsage.traffic_source == TrafficSource.LIVE,
        )
        for row in session.scalars(usage_stmt).all():
            if row.task_id:
                live_usages_by_task[row.task_id].append(row)

    grouped_tasks: dict[str, list[Task]] = defaultdict(list)
    for task in live_tasks:
        runs = sorted(task.worker_runs, key=lambda r: (r.started_at, r.id))
        usages = live_usages_by_task.get(task.id, [])
        if task.status in {TaskStatus.PENDING, TaskStatus.IN_PROGRESS} and not (runs or usages):
            continue
        grouped_tasks[_task_worker_type(task, runs, usages)].append(task)

    providers = {
        provider: _aggregate_provider_metrics(provider, provider_tasks, live_usages_by_task)
        for provider, provider_tasks in sorted(grouped_tasks.items())
    }

    digest_source = {
        "window_days": window_days,
        "window_start": start_dt.isoformat(),
        "window_end": end_dt.isoformat(),
        "providers": {k: v.model_dump(mode="json") for k, v in sorted(providers.items())},
    }
    return OperationalWindowReport(
        window_days=window_days,
        window_start=start_dt,
        window_end=end_dt,
        excluded_benchmark_tasks=excluded_benchmarks,
        providers=providers,
        evidence_digest=_digest_payload(digest_source),
    )


def build_operational_trends(
    session: Session,
    *,
    as_of: datetime | None = None,
) -> dict[str, OperationalWindowReport]:
    """Compute both 30d and 90d operational windows consistently."""
    end_dt = _utc_aware(as_of or utc_now())
    return {
        "30d": aggregate_operational_window(session, window_days=30, as_of=end_dt),
        "90d": aggregate_operational_window(session, window_days=90, as_of=end_dt),
    }
