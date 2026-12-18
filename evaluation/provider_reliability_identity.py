"""Execution identity extraction and cohort validation for provider reliability."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from db.models import Task, WorkerRun
from evaluation.provider_reliability_models import (
    ExecutionIdentity,
    ExecutionIdentityStatus,
)
from workers.usage_common import normalize_canonical_stage


def _extract_run_model_execution(
    run: WorkerRun,
) -> tuple[dict[str, Any] | None, Literal["verified", "absent", "mixed"]]:
    """Safely extract authoritative model_execution dictionary from worker run."""
    if not run.budget_usage or not isinstance(run.budget_usage, dict):
        return None, "absent"

    # Case 1: Standard single execution run
    native_meta = run.budget_usage.get("native_agent")
    if isinstance(native_meta, dict):
        model_exec = native_meta.get("model_execution")
        if isinstance(model_exec, dict):
            provider = model_exec.get("provider")
            model = model_exec.get("model")
            if provider and isinstance(provider, str) and model and isinstance(model, str):
                return model_exec, "verified"
            return None, "absent"

    # Case 2: Decomposed execution with node dictionary
    nodes = run.budget_usage.get("nodes")
    if isinstance(nodes, dict) and nodes:
        node_execs: list[dict[str, Any]] = []
        for node_payload in nodes.values():
            if not isinstance(node_payload, dict):
                return None, "absent"
            n_meta = node_payload.get("native_agent")
            if not isinstance(n_meta, dict):
                return None, "absent"
            n_exec = n_meta.get("model_execution")
            if not isinstance(n_exec, dict):
                return None, "absent"
            node_execs.append(n_exec)
        if not node_execs:
            return None, "absent"
        first = node_execs[0]
        for other in node_execs[1:]:
            if (
                other.get("provider") != first.get("provider")
                or other.get("model") != first.get("model")
                or other.get("reasoning_effort") != first.get("reasoning_effort")
            ):
                return None, "mixed"
        provider = first.get("provider")
        model = first.get("model")
        if provider and isinstance(provider, str) and model and isinstance(model, str):
            return first, "verified"
        return None, "absent"

    return None, "absent"


def resolve_task_execution_identity(
    task: Task, runs: list[WorkerRun]
) -> tuple[ExecutionIdentity | None, ExecutionIdentityStatus]:
    """Resolve authoritative execution identity across all worker runs for a task.

    Rules:
    - Only budget_usage["native_agent"]["model_execution"] constitutes verified identity.
    - Zero heuristic inference from profile name, runtime manifest, or environment.
    - If no runs exist or all runs lack model_execution: unknown_legacy.
    - If any run has conflicting decomposed node identities: mixed_execution_identity.
    - If some runs have model_execution and some lack it: mixed_execution_identity.
    - If multiple verified runs disagree on provider, model, or effort: mixed_execution_identity.
    - If all runs agree on identical metadata: verified.
    """
    return _resolve_run_execution_identity(runs)


def _resolve_run_execution_identity(
    runs: Sequence[WorkerRun],
) -> tuple[ExecutionIdentity | None, ExecutionIdentityStatus]:
    if not runs:
        return None, "unknown_legacy"

    verified_payloads: list[dict[str, Any]] = []
    has_absent = False

    for r in runs:
        payload, run_status = _extract_run_model_execution(r)
        if run_status == "mixed":
            return None, "mixed_execution_identity"
        if run_status == "absent":
            has_absent = True
        elif run_status == "verified" and payload is not None:
            verified_payloads.append(payload)

    if has_absent and verified_payloads:
        return None, "mixed_execution_identity"

    if has_absent and not verified_payloads:
        return None, "unknown_legacy"

    identities: set[tuple[str, str, str | None]] = set()
    for p in verified_payloads:
        provider = str(p["provider"])
        model = str(p["model"])
        effort = str(p["reasoning_effort"]) if p.get("reasoning_effort") is not None else None
        identities.add((provider, model, effort))

    if len(identities) != 1:
        return None, "mixed_execution_identity"

    resolved_provider, resolved_model, resolved_effort = next(iter(identities))
    return (
        ExecutionIdentity(
            provider=resolved_provider,
            model=resolved_model,
            reasoning_effort=resolved_effort,
        ),
        "verified",
    )


def is_execution_identity_matching(
    actual: ExecutionIdentity | None, expected: ExecutionIdentity | None
) -> bool:
    """Determine whether an actual verified execution identity matches the expected cohort."""
    if actual is None or expected is None:
        return False
    return (
        actual.provider == expected.provider
        and actual.model == expected.model
        and actual.reasoning_effort == expected.reasoning_effort
    )


def check_cohort_membership(
    evidence_scope: str,
    profile: str,
    identity: ExecutionIdentity | None,
    identity_status: ExecutionIdentityStatus,
    expected_identities: dict[str, ExecutionIdentity],
) -> str | None:
    """Check cohort membership and return exclusion reason if task should be excluded."""
    if evidence_scope != "current_execution_cohort":
        return None
    if identity_status == "unknown_legacy":
        return "unknown_execution_identity"
    if identity_status == "mixed_execution_identity":
        return "mixed_execution_identity"
    expected = expected_identities.get(profile)
    if not is_execution_identity_matching(identity, expected):
        return "execution_identity_mismatch"
    return None


StageExecutionIdentityStatus = Literal[
    "verified",
    "unknown_legacy",
    "mixed_execution_identity",
    "execution_identity_mismatch",
]


@dataclass(frozen=True)
class StageExecutionIdentityResult:
    """Resolved per-stage execution identities for one task across worker attempts."""

    status: StageExecutionIdentityStatus
    stage_identities: dict[str, ExecutionIdentity] = field(default_factory=dict)
    mismatched_stages: tuple[str, ...] = ()
    unknown_stages: tuple[str, ...] = ()
    reason: str | None = None


def _usage_attr(record: Any, key: str) -> Any:
    if isinstance(record, Mapping):
        return record.get(key)
    return getattr(record, key, None)


def _identity_from_usage(record: Any) -> ExecutionIdentity | None:
    provider = _usage_attr(record, "worker_type") or _usage_attr(record, "provider")
    model = _usage_attr(record, "model")
    effort = _usage_attr(record, "reasoning_effort")
    if not isinstance(provider, str) or not provider.strip():
        return None
    if not isinstance(model, str) or not model.strip():
        return None
    norm_effort = effort.strip() if isinstance(effort, str) and effort.strip() else None
    return ExecutionIdentity(
        provider=provider.strip(),
        model=model.strip(),
        reasoning_effort=norm_effort,
    )


def resolve_stage_execution_identities(
    attempt_usages: Sequence[Mapping[str, Any] | Any],
    *,
    expected_stage_configs: Mapping[str, ExecutionIdentity] | None = None,
    fallback_worker_runs: Sequence[WorkerRun] | None = None,
) -> StageExecutionIdentityResult:
    """Validate per-stage identities against policy without conflating multi-stage tasks."""
    per_stage_identities: dict[str, dict[tuple[str, str, str | None], ExecutionIdentity]] = {}
    unknown_stages: list[str] = []

    for usage in attempt_usages:
        stage = normalize_canonical_stage(_usage_attr(usage, "stage")).value
        ident = _identity_from_usage(usage)
        if ident is None:
            if stage not in unknown_stages:
                unknown_stages.append(stage)
            continue
        bucket = per_stage_identities.setdefault(stage, {})
        bucket[(ident.provider, ident.model, ident.reasoning_effort)] = ident

    if not per_stage_identities and not unknown_stages and fallback_worker_runs:
        legacy_identity, legacy_status = _resolve_run_execution_identity(fallback_worker_runs)
        if legacy_status != "verified" or legacy_identity is None:
            return StageExecutionIdentityResult(status=legacy_status, reason="legacy_runs")
        per_stage_identities["coding"] = {
            (
                legacy_identity.provider,
                legacy_identity.model,
                legacy_identity.reasoning_effort,
            ): legacy_identity
        }

    resolved_stages: dict[str, ExecutionIdentity] = {}
    mixed_stages: list[str] = []
    mismatched_stages: list[str] = []

    for stage, variants in per_stage_identities.items():
        if len(variants) > 1:
            mixed_stages.append(stage)
            continue
        resolved = next(iter(variants.values()))
        resolved_stages[stage] = resolved
        if expected_stage_configs is not None and not is_execution_identity_matching(
            resolved, expected_stage_configs.get(stage)
        ):
            mismatched_stages.append(stage)

    if mixed_stages:
        return StageExecutionIdentityResult(
            status="mixed_execution_identity",
            stage_identities=resolved_stages,
            mismatched_stages=tuple(mismatched_stages),
            unknown_stages=tuple(unknown_stages),
            reason=f"mixed_within_stage:{','.join(sorted(mixed_stages))}",
        )
    if mismatched_stages:
        return StageExecutionIdentityResult(
            status="execution_identity_mismatch",
            stage_identities=resolved_stages,
            mismatched_stages=tuple(mismatched_stages),
            unknown_stages=tuple(unknown_stages),
            reason=f"stage_policy_mismatch:{','.join(sorted(mismatched_stages))}",
        )
    if not resolved_stages or unknown_stages:
        return StageExecutionIdentityResult(
            status="unknown_legacy",
            stage_identities=resolved_stages,
            unknown_stages=tuple(unknown_stages),
            reason="missing_stage_identity",
        )
    return StageExecutionIdentityResult(
        status="verified",
        stage_identities=resolved_stages,
    )


__all__ = [
    "ExecutionIdentity",
    "ExecutionIdentityStatus",
    "StageExecutionIdentityResult",
    "StageExecutionIdentityStatus",
    "check_cohort_membership",
    "is_execution_identity_matching",
    "resolve_stage_execution_identities",
    "resolve_task_execution_identity",
]
