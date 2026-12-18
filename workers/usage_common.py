"""Shared canonical stage normalization and fallback attempt-usage helpers."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from db.enums import CanonicalStage, CostUnit, TrafficSource
from workers.base import WorkerRequest

_STAGE_ALIASES: dict[str, CanonicalStage] = {
    "execution": CanonicalStage.CODING,
    "coding": CanonicalStage.CODING,
    "primary": CanonicalStage.CODING,
    "repair": CanonicalStage.CODING,
    "read_only": CanonicalStage.INVESTIGATION,
    "investigation": CanonicalStage.INVESTIGATION,
    "verification": CanonicalStage.VERIFICATION,
    "review": CanonicalStage.REVIEW,
    "scout": CanonicalStage.SCOUT,
    "other": CanonicalStage.OTHER,
}


def normalize_canonical_stage(raw_stage: str | CanonicalStage | None) -> CanonicalStage:
    """Map legacy or worker-local stage strings to CanonicalStage."""
    if isinstance(raw_stage, CanonicalStage):
        return raw_stage
    normalized = (raw_stage or "").strip().lower()
    return _STAGE_ALIASES.get(normalized, CanonicalStage.OTHER)


def resolve_request_stage(request: WorkerRequest) -> CanonicalStage:
    """Resolve the canonical execution stage for a WorkerRequest."""
    if context := request.usage_context:
        return normalize_canonical_stage(context.stage)
    if (request.task_spec or {}).get("task_type") == "scout":
        return CanonicalStage.SCOUT
    if request.read_only or request.constraints.get("read_only"):
        return CanonicalStage.INVESTIGATION
    return CanonicalStage.CODING


def resolve_traffic_source(request: WorkerRequest) -> TrafficSource:
    """Determine live vs benchmark traffic tag from request constraints/task_spec."""
    raw = (request.constraints or {}).get("traffic_source")
    if not raw and request.task_spec:
        raw = request.task_spec.get("traffic_source")
    if str(raw or "").strip().lower() == TrafficSource.BENCHMARK.value:
        return TrafficSource.BENCHMARK
    return TrafficSource.LIVE


def build_fallback_attempt_usage(
    request: WorkerRequest,
    *,
    worker_type: str,
    model: str | None,
    reasoning_effort: str | None,
    termination_reason: str | None,
    exit_code: int | None,
    duration_seconds: float | None = None,
    invocation_id: str | None = None,
    attempt_number: int = 1,
    metadata_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit a deterministic unknown-cost fallback attempt usage record."""
    inv_id = invocation_id or uuid4().hex
    task_id = request.usage_context.task_id if request.usage_context else request.task_id
    return {
        "attempt_id": f"{inv_id}:{attempt_number}",
        "task_id": task_id,
        "worker_type": worker_type,
        "stage": resolve_request_stage(request).value,
        "traffic_source": resolve_traffic_source(request).value,
        "invocation_id": inv_id,
        "attempt": attempt_number,
        "attempt_number": attempt_number,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "termination_reason": termination_reason,
        "exit_code": exit_code,
        "duration_seconds": duration_seconds,
        "usage_available": False,
        "cost_unit": CostUnit.UNKNOWN.value,
        "pricing_version": None,
        "billed_usd": None,
        "estimated_credits": None,
        "input_tokens": None,
        "cached_input_tokens": None,
        "output_tokens": None,
        "reasoning_output_tokens": None,
        "total_tokens": None,
        "metadata_payload": dict(metadata_payload or {}),
    }


def enrich_attempt_usages_duration(
    attempts: list[dict[str, Any]],
    duration_seconds: float | None,
) -> list[dict[str, Any]]:
    """Attribute native runtime to its attempt when no retries shared the measurement."""
    if duration_seconds is None or len(attempts) != 1:
        return [dict(item) for item in attempts]
    enriched: list[dict[str, Any]] = []
    for item in attempts:
        copy_item = dict(item)
        if copy_item.get("duration_seconds") is None:
            copy_item["duration_seconds"] = duration_seconds
        enriched.append(copy_item)
    return enriched
