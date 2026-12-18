"""Durable extraction and persistence helpers for worker attempt usages."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from db.enums import CanonicalStage, CostUnit, TrafficSource
from db.worker_reliability_models import WorkerAttemptUsage
from repositories.worker_reliability import WorkerReliabilityRepository
from workers.usage_common import normalize_canonical_stage

if TYPE_CHECKING:
    from orchestrator.state import OrchestratorState


def _normalize_attempt_entry(
    raw: Mapping[str, Any],
    *,
    default_task_id: str | None = None,
    default_worker_type: str | None = None,
    default_stage: CanonicalStage | str | None = None,
) -> dict[str, Any] | None:
    attempt_id = str(raw.get("attempt_id") or "").strip()
    if not attempt_id:
        invocation_id = str(raw.get("invocation_id") or "").strip()
        attempt_num = raw.get("attempt_number") or raw.get("attempt")
        if invocation_id and attempt_num is not None:
            attempt_id = f"{invocation_id}:{attempt_num}"
    worker_type = str(raw.get("worker_type") or default_worker_type or "").strip()
    if not attempt_id or not worker_type:
        return None
    raw_stage = raw.get("stage") or default_stage
    normalized_stage = normalize_canonical_stage(str(raw_stage) if raw_stage is not None else None)
    return {
        **dict(raw),
        "attempt_id": attempt_id,
        "task_id": raw.get("task_id") or default_task_id,
        "worker_type": worker_type,
        "stage": normalized_stage.value,
        "cost_unit": str(raw.get("cost_unit") or CostUnit.UNKNOWN.value),
        "usage_available": bool(raw.get("usage_available", False)),
    }


def extract_attempt_usages(
    budget_usage: Mapping[str, Any] | None,
    *,
    default_task_id: str | None = None,
    default_worker_type: str | None = None,
    default_stage: CanonicalStage | str | None = None,
) -> list[dict[str, Any]]:
    """Extract normalized attempt usage records from a WorkerResult.budget_usage payload."""
    if not isinstance(budget_usage, Mapping):
        return []
    extracted: list[dict[str, Any]] = []
    direct = budget_usage.get("attempt_usages")
    if isinstance(direct, Sequence) and not isinstance(direct, str | bytes):
        for item in direct:
            if isinstance(item, Mapping):
                norm = _normalize_attempt_entry(
                    item,
                    default_task_id=default_task_id,
                    default_worker_type=default_worker_type,
                    default_stage=default_stage,
                )
                if norm is not None:
                    extracted.append(norm)
    native = budget_usage.get("native_agent")
    if not extracted and isinstance(native, Mapping):
        legacy_attempts = native.get("usage_attempts")
        if isinstance(legacy_attempts, Sequence) and not isinstance(legacy_attempts, str | bytes):
            for item in legacy_attempts:
                if isinstance(item, Mapping):
                    norm = _normalize_attempt_entry(
                        item,
                        default_task_id=default_task_id,
                        default_worker_type=default_worker_type,
                        default_stage=default_stage,
                    )
                    if norm is not None:
                        extracted.append(norm)
    nodes = budget_usage.get("nodes")
    if isinstance(nodes, Mapping):
        for node_budget in nodes.values():
            if isinstance(node_budget, Mapping):
                extracted.extend(
                    extract_attempt_usages(
                        node_budget,
                        default_task_id=default_task_id,
                        default_worker_type=default_worker_type,
                        default_stage=default_stage,
                    )
                )
    return merge_attempt_usages([], extracted)


def merge_attempt_usages(
    existing: Sequence[Mapping[str, Any]],
    incoming: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Merge attempt usage lists deduplicating deterministically by attempt_id."""
    merged: list[dict[str, Any]] = []
    seen_index: dict[str, int] = {}
    for entry in [*existing, *incoming]:
        attempt_id = str(entry.get("attempt_id") or "").strip()
        if not attempt_id:
            continue
        item = dict(entry)
        if attempt_id in seen_index:
            merged[seen_index[attempt_id]] = item
        else:
            seen_index[attempt_id] = len(merged)
            merged.append(item)
    return merged


def collect_state_attempt_usages(state: OrchestratorState) -> list[dict[str, Any]]:
    """Gather all deduplicated attempt usages accumulated across stages in OrchestratorState."""
    task_id = state.task.task_id
    worker_type = state.dispatch.worker_type
    collected: list[dict[str, Any]] = list(getattr(state, "attempt_usages", []) or [])
    if state.result is not None:
        collected = merge_attempt_usages(
            collected,
            extract_attempt_usages(
                state.result.budget_usage,
                default_task_id=task_id,
                default_worker_type=worker_type,
            ),
        )
    for outcome in getattr(state, "node_outcomes", []) or []:
        if getattr(outcome, "result", None) is not None:
            collected = merge_attempt_usages(
                collected,
                extract_attempt_usages(
                    outcome.result.budget_usage,
                    default_task_id=task_id,
                    default_worker_type=getattr(outcome, "worker_type", None) or worker_type,
                ),
            )
    return merge_attempt_usages([], collected)


def persist_state_attempt_usages(
    session: Session,
    *,
    task_id: str,
    state: OrchestratorState,
    worker_run_id: str | None = None,
) -> list[WorkerAttemptUsage]:
    """Durably persist all accumulated attempt usages from OrchestratorState."""
    records = collect_state_attempt_usages(state)
    if not records:
        return []
    if state.task.constraints.get("traffic_source") == TrafficSource.BENCHMARK.value:
        records = [
            {**record, "traffic_source": TrafficSource.BENCHMARK.value} for record in records
        ]
    return WorkerReliabilityRepository(session).record_attempt_usages_bulk(
        records,
        default_task_id=task_id,
        default_worker_run_id=worker_run_id,
    )
