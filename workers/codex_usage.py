"""Record managed Codex CLI usage without requiring a retained event stream."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import uuid4

from apps.observability import set_current_span_attribute
from workers.base import WorkerRequest

logger = logging.getLogger(__name__)

# Credits per million uncached input, cached input, and output tokens at Standard speed.
# https://learn.chatgpt.com/docs/pricing#token-rates
_STANDARD_CREDIT_RATES = {
    "gpt-6-luna": (2.5, 0.25, 12.5),
    "gpt-6.1-terra": (25, 1.25, 125),
    "gpt-6.1-sol": (50, 2.5, 250),
    "gpt-6.2-sol": (50, 2.5, 250),
}


def _usage_stage(request: WorkerRequest) -> str:
    if context := request.usage_context:
        return context.stage
    if (request.task_spec or {}).get("task_type") == "scout":
        return "scout"
    if request.read_only or request.constraints.get("read_only"):
        return "read_only"
    return "execution"


def _token_count(usage: dict[str, Any], name: str) -> int | None:
    value = usage.get(name)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 2**53 - 1:
        return value
    return None


def _usage_counts(usage: dict[str, Any], model: str) -> dict[str, int | float]:
    input_tokens = _token_count(usage, "input_tokens")
    cached_input = _token_count(usage, "cached_input_tokens")
    output_tokens = _token_count(usage, "output_tokens")
    counts: dict[str, int | float] = {
        name: value
        for name, value in (("input_tokens", input_tokens), ("output_tokens", output_tokens))
        if value is not None
    }
    if cached_input is None or input_tokens is None or cached_input > input_tokens:
        return counts

    metrics: dict[str, int | float] = {**counts, "cached_input_tokens": cached_input}
    if input_tokens:
        metrics["cached_input_share"] = cached_input / input_tokens
    rates = _STANDARD_CREDIT_RATES.get(model)
    if rates is not None and output_tokens is not None:
        uncached_rate, cached_rate, output_rate = rates
        metrics["estimated_standard_credits"] = (
            (input_tokens - cached_input) * uncached_rate
            + cached_input * cached_rate
            + output_tokens * output_rate
        ) / 1_000_000
    return metrics


def _read_codex_stream(stdout: str) -> tuple[dict[str, Any] | None, str, str]:
    """Read the CLI's terminal usage and preserve the plain-text result fallback."""
    usage = None
    final_message = ""
    error_message = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "turn.completed" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
        elif event_type == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str):
                    final_message = text
        elif event_type in ("turn.failed", "error"):
            error = event.get("error") if event_type == "turn.failed" else event
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                error_message = error["message"]
    return usage, final_message, error_message


class CodexUsageObserver:
    def __init__(
        self, request: WorkerRequest, *, model: str, reasoning_effort: str | None, keep_events: bool
    ) -> None:
        context = request.usage_context
        self.task_id = context.task_id if context is not None else request.task_id
        self.stage = _usage_stage(request)
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.keep_events = keep_events
        self.invocation_id = uuid4().hex
        self.attempts: list[dict[str, Any]] = []

    def observe(self, stdout: str, termination_reason: str, exit_code: int | None) -> str:
        usage, final_message, error_message = _read_codex_stream(stdout)
        metrics = _usage_counts(usage, self.model) if usage is not None else {}
        record = {
            "task_id": self.task_id,
            "stage": self.stage,
            "invocation_id": self.invocation_id,
            "attempt": len(self.attempts) + 1,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "termination_reason": termination_reason,
            "exit_code": exit_code,
            "usage_available": bool(metrics),
            **metrics,
        }
        self.attempts.append(record)
        logger.info("codex_usage %s", json.dumps(record, separators=(",", ":")))
        for key, value in metrics.items():
            set_current_span_attribute(f"code_agent.codex.usage.{key}", value)
        if self.keep_events:
            return stdout
        if exit_code and error_message:
            return error_message
        return final_message
