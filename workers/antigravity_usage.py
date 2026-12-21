"""Antigravity stream-json token extraction with explicit unknown cost accounting."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from db.enums import CostUnit
from workers.base import WorkerRequest
from workers.usage_common import (
    resolve_request_stage,
    resolve_traffic_source,
)

_TOKEN_KEY_MAP: dict[str, tuple[str, ...]] = {
    "input_tokens": ("input_tokens", "prompt_tokens", "promptTokenCount", "inputTokenCount"),
    "cached_input_tokens": (
        "cached_input_tokens",
        "cached_tokens",
        "cache_read_tokens",
        "cachedContentTokenCount",
    ),
    "output_tokens": (
        "output_tokens",
        "completion_tokens",
        "candidatesTokenCount",
        "outputTokenCount",
    ),
    "reasoning_output_tokens": (
        "reasoning_output_tokens",
        "reasoning_tokens",
        "thinking_tokens",
        "thoughtsTokenCount",
    ),
    "total_tokens": ("total_tokens", "totalTokenCount"),
}


def _coerce_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, str):
        stripped = value.strip()
        if len(stripped) <= 16 and stripped.isascii() and stripped.isdigit():
            value = int(stripped)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**53 - 1:
        return value
    return None


def _extract_tokens_from_mapping(payload: Mapping[str, Any]) -> dict[str, int]:
    extracted: dict[str, int] = {}
    for canonical_key, aliases in _TOKEN_KEY_MAP.items():
        for alias in aliases:
            if alias in payload:
                parsed = _coerce_nonnegative_int(payload[alias])
                if parsed is not None:
                    extracted[canonical_key] = parsed
                    break
    if (
        "total_tokens" not in extracted
        and "input_tokens" in extracted
        and "output_tokens" in extracted
    ):
        extracted["total_tokens"] = (
            extracted["input_tokens"]
            + extracted["output_tokens"]
            + extracted.get("reasoning_output_tokens", 0)
        )
    return extracted


def _extract_direct_usage_dict(event: Mapping[str, Any]) -> dict[str, int]:
    nested_keys = ("usage", "usageMetadata", "token_usage", "stats")
    for key in nested_keys:
        nested = event.get(key)
        if isinstance(nested, Mapping):
            tokens = _extract_tokens_from_mapping(nested)
            if tokens:
                return tokens
            nested_models = nested.get("models")
            if isinstance(nested_models, Mapping):
                agg = _aggregate_model_stats(nested_models)
                if agg:
                    return agg
    return {}


def _extract_candidate_usage_dict(event: Mapping[str, Any]) -> dict[str, int]:
    direct = _extract_direct_usage_dict(event)
    if direct:
        return direct
    for envelope_key in ("result", "step_update"):
        envelope = event.get(envelope_key)
        if isinstance(envelope, Mapping):
            tokens = _extract_direct_usage_dict(envelope) or _extract_tokens_from_mapping(envelope)
            if tokens:
                return tokens
    return _extract_tokens_from_mapping(event)


def _aggregate_model_stats(models_payload: Mapping[str, Any]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for model_entry in models_payload.values():
        if not isinstance(model_entry, Mapping):
            continue
        sub = model_entry.get("tokens")
        source = sub if isinstance(sub, Mapping) else model_entry
        tokens = _extract_tokens_from_mapping(source)
        for key, value in tokens.items():
            totals[key] = totals.get(key, 0) + value
    return totals


def parse_antigravity_stream_json_tokens(stdout: str) -> dict[str, int]:
    """Extract the final token-count snapshot from Antigravity stream-json stdout."""
    text = stdout or ""
    latest_tokens: dict[str, int] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping):
            continue
        tokens = _extract_candidate_usage_dict(event)
        if tokens:
            latest_tokens = tokens
    if not latest_tokens:
        stripped = text.strip()
        if stripped.startswith("{"):
            try:
                envelope = json.loads(stripped)
            except json.JSONDecodeError:
                envelope = None
            if isinstance(envelope, Mapping):
                latest_tokens = _extract_candidate_usage_dict(envelope)
    return latest_tokens


class AntigravityUsageObserver:
    """Capture Antigravity stream-json token counts while tagging cost_unit='unknown'."""

    def __init__(
        self,
        request: WorkerRequest,
        *,
        model: str | None,
        reasoning_effort: str | None,
    ) -> None:
        context = request.usage_context
        self.task_id = context.task_id if context is not None else request.task_id
        self.stage = resolve_request_stage(request).value
        self.traffic_source = resolve_traffic_source(request).value
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.invocation_id = uuid4().hex
        self.attempts: list[dict[str, Any]] = []

    def observe(
        self,
        stdout: str,
        termination_reason: str | None,
        exit_code: int | None,
        *,
        duration_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Parse tokens from stdout and append one Antigravity attempt usage record."""
        attempt_number = len(self.attempts) + 1
        tokens = parse_antigravity_stream_json_tokens(stdout)
        usage_available = bool(tokens)
        record: dict[str, Any] = {
            "attempt_id": f"{self.invocation_id}:{attempt_number}",
            "task_id": self.task_id,
            "worker_type": "antigravity",
            "stage": self.stage,
            "traffic_source": self.traffic_source,
            "invocation_id": self.invocation_id,
            "attempt": attempt_number,
            "attempt_number": attempt_number,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "termination_reason": termination_reason,
            "exit_code": exit_code,
            "duration_seconds": duration_seconds,
            "usage_available": usage_available,
            "cost_unit": CostUnit.UNKNOWN.value,
            "pricing_version": None,
            "billed_usd": None,
            "estimated_credits": None,
            "input_tokens": tokens.get("input_tokens"),
            "cached_input_tokens": tokens.get("cached_input_tokens"),
            "output_tokens": tokens.get("output_tokens"),
            "reasoning_output_tokens": tokens.get("reasoning_output_tokens"),
            "total_tokens": tokens.get("total_tokens"),
            "metadata_payload": {},
        }
        self.attempts.append(record)
        return record

    def observe_stdout(self, stdout: str, termination_reason: str, exit_code: int | None) -> str:
        self.observe(stdout, termination_reason, exit_code)
        return stdout
