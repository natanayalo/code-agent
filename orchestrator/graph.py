"""Reusable orchestration domain functions invoked by Temporal activities."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Final, Literal, cast

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload, sessionmaker

from apps.observability import (
    SPAN_KIND_CHAIN,
    SPAN_KIND_TOOL,
    add_current_span_event,
    set_current_span_attribute,
    set_span_input_output,
    set_span_status_from_outcome,
    start_optional_span,
)
from db.base import utc_now
from db.enums import ArtifactType, TimelineEventType
from db.models import Task
from db.utils import compute_interaction_content_hash
from memory.admission import (
    CustomMemoryAdmissionService,
    MemoryAdmissionBatchResult,
    MemoryAdmissionCandidate,
)
from orchestrator.brain import (
    OrchestratorBrain,
    RouteBrainMergeReport,
    RouteBrainSuggestion,
    TaskSpecBrainMergeReport,
    TaskSpecBrainSuggestion,
)
from orchestrator.constants import (
    COMPLEX_TASK_MARKERS,
    HIGH_QUALITY_REQUEST_MARKERS,
    LOW_COST_REQUEST_MARKERS,
)
from orchestrator.context_envelope import assemble_context_envelope
from orchestrator.decomposition import decompose_task_plan
from orchestrator.execution_planning import resolve_execution_plan
from orchestrator.hierarchical_budget import (
    attach_hierarchical_budget_usage,
    check_pre_dispatch_budget_gate,
    compute_hierarchical_budget_ledger,
    effective_slice_budget,
    resolve_budget_spec,
)
from orchestrator.node_execution import (
    NodeActivityInProgress,
    NodeActivityRequest,
    NodeExecutionService,
    logical_activity_key,
)
from orchestrator.nodes.utils import (
    CODEX_WORKER,
    GEMINI_WORKER,
    OPENROUTER_WORKER,
    _available_workers,
    _dedupe_preserving_order,
    _ensure_state,
    _progress_update,
    _task_complexity_reason,
    _timeline_event,
    _timeline_events,
)
from orchestrator.nodes.verification import VERIFIER_REPAIR_REQUEST_CONSTRAINT
from orchestrator.nodes.verification import (
    verify_result as verify_result,
)
from orchestrator.performance_routing import PerformanceRoutingPolicy
from orchestrator.provider_diagnostics import (
    ProviderDiagnosticsService,
    resolve_execution_context,
)
from orchestrator.provider_diagnostics_types import (
    ProviderExecutionContext,
    ProviderPreDispatchReport,
    compute_report_id,
)
from orchestrator.review import REPAIR_REQUEST_CONSTRAINT, SEVERITY_RANK, review_result
from orchestrator.runtime_manifest import build_runtime_manifest
from orchestrator.scout_proposals import (
    normalize_scout_worker_result,
    scout_response_schema_for_constraints,
)
from orchestrator.state import (
    SUPPORTED_WORKER_TYPES,
    ApprovalCheckpoint,
    DecomposedTaskNode,
    MemoryContext,
    MemoryEntry,
    NodeOutcome,
    OrchestratorState,
    PersistMemoryEntry,
    RouteDecision,
    SessionStateUpdate,
    TaskPlan,
    TaskSpec,
    WorkerDispatch,
    WorkerType,
    is_task_read_only,
)
from orchestrator.task_spec import (
    apply_repo_profile_to_task_spec,
    apply_task_spec_brain_suggestion,
    build_task_spec_for_request,
    contains_marker,
    is_destructive_task,
    validate_task_spec_policy,
)
from repositories.session import session_scope
from repositories.sqlalchemy import (
    PersonalMemoryRepository,
    ProjectMemoryRepository,
    SessionStateRepository,
)
from repositories.sqlalchemy_plan import ExecutionPlanRepository
from sandbox.secrets import SecretRegistry
from tools.numeric import coerce_positive_int_like
from workers import (
    ArtifactReference,
    FailureKind,
    ModelExecutionMetadata,
    Worker,
    WorkerProfile,
    WorkerRequest,
    WorkerResult,
    resolve_worker_model_execution,
    stamp_native_agent_model_execution,
)
from workers.constants import (
    DEFAULT_ORCHESTRATOR_GRACE_SECONDS,
    DEFAULT_WORKER_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

# [Moved to orchestrator/nodes/utils.py]

_COMPLEX_TASK_PATTERN = re.compile(
    rf"(?<![\w-])(?:{'|'.join(re.escape(marker) for marker in COMPLEX_TASK_MARKERS)})(?![\w-])"
)

DEFAULT_ORCHESTRATOR_TIMEOUT_SECONDS = (
    DEFAULT_WORKER_TIMEOUT_SECONDS + DEFAULT_ORCHESTRATOR_GRACE_SECONDS
)
ORCHESTRATOR_TIMEOUT_GRACE_SECONDS = DEFAULT_ORCHESTRATOR_GRACE_SECONDS
COMPACT_SESSION_REVIEW_FINDINGS_LIMIT = 10
COMPACT_SESSION_REVIEW_TEXT_LIMIT = 240
COMPACT_SESSION_REVIEWER_PRECEDENCE: Final[dict[str, int]] = {
    "independent_reviewer": 0,
    "worker_self_review": 1,
}
_WORKER_FAILURE_REROUTE_KINDS = frozenset(
    {
        "compile",
        "test",
        "tool_runtime",
        "context_window",
        "provider_error",
        "unknown",
        "timeout",
    }
)
_VERIFICATION_FAILURE_REROUTE_KINDS = frozenset(
    {"test_regression", "scope_mismatch", "unknown", "timeout", "worker_failure"}
)
_WORKER_FAILURE_RETRY_SAME_WORKER_KINDS = frozenset(
    {
        "sandbox_infra",
        "provider_auth",
        "permission_denied",
    }
)


def _resolve_orchestrator_timeout_seconds(state: OrchestratorState) -> int:
    """Resolve the outer worker timeout envelope from the task budget."""
    budget = state.task.budget

    explicit_timeout = coerce_positive_int_like(budget.get("orchestrator_timeout_seconds"))
    if explicit_timeout is not None:
        return explicit_timeout

    active_slice: Literal["primary", "node", "repair"] = (
        "repair"
        if state.completion_loop.phase == "repair_requested"
        else "node"
        if state.current_node_id
        or (state.decomposed_plan and state.decomposed_plan.status == "decomposed")
        else "primary"
    )
    slice_budget = effective_slice_budget(state, active_slice=active_slice)
    slice_timeout = coerce_positive_int_like(slice_budget.get("worker_timeout_seconds"))

    worker_timeout_seconds = coerce_positive_int_like(budget.get("worker_timeout_seconds"))
    if worker_timeout_seconds is None:
        max_minutes = coerce_positive_int_like(budget.get("max_minutes"))
        if max_minutes is not None:
            worker_timeout_seconds = max_minutes * 60

    effective_worker_timeout = (
        min(filter(None, [slice_timeout, worker_timeout_seconds]))
        if (slice_timeout or worker_timeout_seconds)
        else None
    )

    if effective_worker_timeout is not None:
        return effective_worker_timeout + ORCHESTRATOR_TIMEOUT_GRACE_SECONDS

    return DEFAULT_ORCHESTRATOR_TIMEOUT_SECONDS


def _timed_out_worker_result(timeout_seconds: float) -> WorkerResult:
    """Build a structured timeout result for the outer orchestrator envelope."""
    return WorkerResult(
        status="failure",
        summary=(
            "Worker execution exceeded the orchestrator timeout envelope "
            f"({timeout_seconds}s) and was cancelled."
        ),
        failure_kind="timeout",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        next_action_hint="inspect_workspace_artifacts",
    )


def _cancelled_worker_result() -> WorkerResult:
    """Build a structured result for an externally cancelled worker run."""
    return WorkerResult(
        status="failure",
        summary="Worker execution was cancelled before it returned a result.",
        failure_kind="timeout",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        next_action_hint="await_manual_follow_up",
    )


def _unexpected_worker_error_result(exc: Exception) -> WorkerResult:
    """Build a structured result for unexpected worker crashes."""
    detail = str(exc).strip()
    summary = (
        f"Worker execution crashed unexpectedly: {type(exc).__name__}: {detail}"
        if detail
        else f"Worker execution crashed unexpectedly: {type(exc).__name__}."
    )
    return WorkerResult(
        status="error",
        summary=summary,
        failure_kind="unknown",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        next_action_hint="inspect_worker_configuration",
    )


def _consume_worker_task_result(
    worker_task: asyncio.Task[WorkerResult],
    *,
    worker_type: str,
    session_id: str | None,
) -> None:
    """Drain a background worker task result so cleanup never leaks task exceptions."""
    try:
        worker_task.result()
    except asyncio.CancelledError:
        return
    except Exception:
        logger.exception(
            "Worker task raised while cancellation cleanup was settling",
            extra={
                "session_id": session_id,
                "worker_type": worker_type,
            },
        )


async def _settle_cancelled_worker_task(
    worker_task: asyncio.Task[WorkerResult],
    *,
    worker_type: str,
    session_id: str | None,
    grace_period_seconds: int = 3,
) -> WorkerResult | None:
    """Cancel the task and optionally wait for it to yield a graceful partial result."""
    worker_task.cancel()

    try:
        return await asyncio.wait_for(asyncio.shield(worker_task), timeout=grace_period_seconds)
    except (TimeoutError, asyncio.CancelledError):
        pass
    except Exception:
        logger.warning(
            "Unexpected exception while waiting for graceful worker cancellation",
            exc_info=True,
            extra={"session_id": session_id, "worker_type": worker_type},
        )
        pass

    if worker_task.done() and not worker_task.cancelled():
        try:
            return worker_task.result()
        except Exception:
            logger.warning(
                "Unexpected exception while extracting worker task result after cancellation",
                exc_info=True,
                extra={"session_id": session_id, "worker_type": worker_type},
            )
            pass

    if not worker_task.done():
        worker_task.add_done_callback(
            lambda task: _consume_worker_task_result(
                task,
                worker_type=worker_type,
                session_id=session_id,
            )
        )
    return None


def _resolve_request_model_execution_for_envelope(
    worker: Worker,
    request: WorkerRequest,
    worker_type: str,
) -> ModelExecutionMetadata | None:
    """Resolve authoritative ModelExecutionMetadata for the outer orchestrator envelope."""
    if (
        isinstance(request.model_execution, ModelExecutionMetadata)
        and request.model_execution.model_source in ("task_override", "worker_profile")
        and request.model_execution.reasoning_effort_source in ("task_override", "worker_profile")
    ):
        return request.model_execution
    worker_fn = getattr(worker, "_resolve_request_model_execution", None)
    if worker_fn is not None and callable(worker_fn):
        try:
            resolved = worker_fn(request)
            if isinstance(resolved, ModelExecutionMetadata):
                return resolved
            if isinstance(resolved, dict):
                return ModelExecutionMetadata.model_validate(resolved)
            return None
        except Exception:
            logger.debug("Worker model execution resolution failed in envelope", exc_info=True)
    if isinstance(request.model_execution, ModelExecutionMetadata):
        return request.model_execution
    manifest_worker = (
        (request.runtime_manifest or {}).get("worker")
        if isinstance(request.runtime_manifest, dict)
        else {}
    )
    model = manifest_worker.get("model") if isinstance(manifest_worker, dict) else None
    effort = manifest_worker.get("reasoning_effort") if isinstance(manifest_worker, dict) else None
    prof = {"model": model, "reasoning_effort": effort} if (model or effort) else None
    try:
        return resolve_worker_model_execution(
            worker_type,
            task_constraints=request.constraints,
            worker_profile=prof,
            default_model=model,
            default_reasoning_effort=effort,
        )
    except ValueError:
        return None


async def _handle_worker_envelope_timeout(
    worker_task: asyncio.Task[WorkerResult],
    *,
    worker_type: str,
    session_id: str | None,
    timeout_seconds: float,
    model_exec: ModelExecutionMetadata | None,
    runtime_mode: Any = None,
) -> tuple[WorkerResult, str]:
    logger.warning(
        "Worker execution exceeded the orchestrator timeout envelope",
        extra={
            "session_id": session_id,
            "worker_type": worker_type,
            "timeout_seconds": timeout_seconds,
        },
    )
    partial_result = await _settle_cancelled_worker_task(
        worker_task,
        worker_type=worker_type,
        session_id=session_id,
    )
    if partial_result is not None:
        return (
            stamp_native_agent_model_execution(
                partial_result, model_exec, runtime_mode=runtime_mode
            ),
            f"worker timed out but yielded partial state after {timeout_seconds}s",
        )

    timeout_result = _timed_out_worker_result(timeout_seconds)
    return (
        stamp_native_agent_model_execution(timeout_result, model_exec, runtime_mode=runtime_mode),
        f"worker timed out after {timeout_seconds}s",
    )


async def _handle_worker_envelope_cancellation(
    worker_task: asyncio.Task[WorkerResult],
    *,
    worker_type: str,
    session_id: str | None,
    model_exec: ModelExecutionMetadata | None,
    runtime_mode: Any = None,
) -> tuple[WorkerResult, str]:
    logger.warning(
        "Worker execution was cancelled at the orchestrator boundary",
        extra={
            "session_id": session_id,
            "worker_type": worker_type,
        },
    )
    partial_result = await _settle_cancelled_worker_task(
        worker_task,
        worker_type=worker_type,
        session_id=session_id,
    )
    if partial_result is not None:
        return (
            stamp_native_agent_model_execution(
                partial_result, model_exec, runtime_mode=runtime_mode
            ),
            "worker execution cancelled but yielded partial state",
        )

    cancelled_result = _cancelled_worker_result()
    return (
        stamp_native_agent_model_execution(cancelled_result, model_exec, runtime_mode=runtime_mode),
        "worker execution cancelled",
    )


async def _await_worker_with_timeout(
    worker: Worker,
    request: WorkerRequest,
    *,
    worker_type: str,
    session_id: str | None,
    timeout_seconds: float,
) -> tuple[WorkerResult, str]:
    """Run a worker behind the outer orchestrator timeout/cancel envelope."""

    async def run_worker() -> WorkerResult:
        return await worker.run(request)

    model_exec = _resolve_request_model_execution_for_envelope(worker, request, worker_type)
    runtime_mode = getattr(request, "runtime_mode", None) or getattr(
        worker, "default_runtime_mode", None
    )

    worker_task: asyncio.Task[WorkerResult] = asyncio.create_task(run_worker())
    try:
        result = await asyncio.wait_for(asyncio.shield(worker_task), timeout=timeout_seconds)
    except TimeoutError:
        return await _handle_worker_envelope_timeout(
            worker_task,
            worker_type=worker_type,
            session_id=session_id,
            timeout_seconds=timeout_seconds,
            model_exec=model_exec,
            runtime_mode=runtime_mode,
        )
    except asyncio.CancelledError:
        return await _handle_worker_envelope_cancellation(
            worker_task,
            worker_type=worker_type,
            session_id=session_id,
            model_exec=model_exec,
            runtime_mode=runtime_mode,
        )
    except Exception as exc:
        logger.exception(
            "Worker execution crashed unexpectedly at the orchestrator boundary",
            extra={
                "session_id": session_id,
                "worker_type": worker_type,
            },
        )
        error_result = _unexpected_worker_error_result(exc)
        return (
            stamp_native_agent_model_execution(error_result, model_exec, runtime_mode=runtime_mode),
            "worker crashed unexpectedly",
        )
    stamped_result = stamp_native_agent_model_execution(
        result, model_exec, runtime_mode=runtime_mode
    )
    return stamped_result, "worker result received"


async def _evaluate_preflight_with_timeout(
    service: ProviderDiagnosticsService,
    context: ProviderExecutionContext,
    *,
    session_id: str | None,
    task_id: str | None,
    worker_type: str,
    context_timeout_seconds: float,
) -> tuple[ProviderPreDispatchReport | None, float, bool]:
    """Evaluate preflight within its own deadline and report elapsed time."""
    loop = asyncio.get_running_loop()
    loop_start = loop.time()
    preflight_timeout = min(service.preflight_timeout, max(0.0, context_timeout_seconds))
    overall_budget_limited = context_timeout_seconds <= service.preflight_timeout
    try:
        report = await asyncio.wait_for(
            service.evaluate_pre_dispatch(context),
            timeout=preflight_timeout,
        )
    except TimeoutError:
        elapsed = loop.time() - loop_start
        logger.warning(
            "Provider pre-dispatch diagnostics timed out",
            extra={
                "session_id": session_id,
                "task_id": task_id,
                "worker_type": worker_type,
                "preflight_timeout_seconds": preflight_timeout,
                "overall_budget_limited": overall_budget_limited,
                "elapsed_seconds": elapsed,
            },
        )
        return None, elapsed, overall_budget_limited
    return report, loop.time() - loop_start, False


def _preflight_timeout_result(
    request: WorkerRequest,
    context: ProviderExecutionContext,
    timeout_seconds: float,
) -> tuple[WorkerResult, str]:
    """Build the terminal result when preflight does not finish in time."""
    report = _terminal_preflight_report(
        context,
        decision="preflight_timeout",
        failure_kind="timeout",
        next_action_hint="inspect_worker_configuration",
        reason_code="preflight_timeout",
        summary=(
            "Provider pre-dispatch diagnostics exceeded its timeout "
            f"({timeout_seconds}s); worker launch was skipped."
        ),
    )
    diagnostic_artifact = _preflight_diagnostic_artifact(report)
    return (
        WorkerResult(
            status="error",
            summary=report.summary,
            failure_kind="timeout",
            next_action_hint="inspect_worker_configuration",
            workspace_id=request.workspace_id,
            artifacts=[diagnostic_artifact],
            preflight_rejected=True,
            execution_not_started=True,
        ),
        "pre-dispatch diagnostics timed out before execution",
    )


def _preflight_budget_exhausted_result(
    request: WorkerRequest,
    context: ProviderExecutionContext,
    timeout_seconds: float,
) -> tuple[WorkerResult, str]:
    """Build the terminal result when the outer deadline wins over preflight."""
    report = _terminal_preflight_report(
        context,
        decision="preflight_budget_exhausted",
        failure_kind="timeout",
        next_action_hint="inspect_worker_configuration",
        reason_code="preflight_budget_exhausted",
        summary=(
            "Provider pre-dispatch diagnostics consumed the execution timeout "
            "envelope; worker launch was skipped."
        ),
    )
    diagnostic_artifact = _preflight_diagnostic_artifact(report)
    timeout_result = _timed_out_worker_result(timeout_seconds).model_copy(
        update={
            "summary": report.summary,
            "workspace_id": request.workspace_id,
            "artifacts": [diagnostic_artifact],
            "preflight_rejected": True,
            "execution_not_started": True,
        }
    )
    return (
        timeout_result,
        "pre-dispatch diagnostics consumed the execution timeout envelope",
    )


def _terminal_preflight_report(
    context: ProviderExecutionContext,
    *,
    decision: Literal["preflight_timeout", "preflight_budget_exhausted"],
    failure_kind: FailureKind,
    next_action_hint: str,
    reason_code: str,
    summary: str,
) -> ProviderPreDispatchReport:
    """Create audit evidence for a preflight terminal path without provider execution."""
    checked_at = utc_now()
    return ProviderPreDispatchReport(
        report_id=compute_report_id(context.logical_execution_key or "unknown"),
        checked_at=checked_at,
        execution_environment_id=os.environ.get("HOSTNAME", "local"),
        logical_execution_key=context.logical_execution_key or "unknown",
        provider=context.provider,
        worker_profile=context.worker_profile,
        runtime_mode=context.runtime_mode,
        model=context.model,
        decision=decision,
        ready=False,
        execution_started=False,
        checks=[],
        failure_kind=failure_kind,
        next_action_hint=next_action_hint,
        reason_code=reason_code,
        summary=summary,
    )


def _preflight_rejection_result(
    request: WorkerRequest,
    report: ProviderPreDispatchReport,
    diagnostic_artifact: ArtifactReference,
    *,
    session_id: str | None,
    task_id: str | None,
    worker_type: str,
) -> tuple[WorkerResult, str]:
    """Build the structured result and audit artifact for a rejected launch."""
    logger.warning(
        "Provider pre-dispatch diagnostics rejected worker launch",
        extra={
            "session_id": session_id,
            "task_id": task_id,
            "worker_type": worker_type,
            "report_id": report.report_id,
            "failure_kind": report.failure_kind,
            "decision": report.decision,
        },
    )
    return (
        WorkerResult(
            status="error",
            summary=report.summary or "Pre-dispatch diagnostics check failed.",
            failure_kind=report.failure_kind or "provider_error",
            next_action_hint=report.next_action_hint or "fix_provider_prerequisites",
            workspace_id=request.workspace_id,
            artifacts=[diagnostic_artifact],
            preflight_rejected=True,
            execution_not_started=True,
        ),
        "pre-dispatch diagnostics rejected execution",
    )


def _preflight_diagnostic_artifact(report: ProviderPreDispatchReport) -> ArtifactReference:
    """Convert a preflight report into its persisted worker-result artifact."""
    return ArtifactReference(
        name="pre-dispatch-diagnostics.json",
        uri=f"diagnostics://{report.report_id}",
        artifact_type=ArtifactType.PRE_DISPATCH_DIAGNOSTICS,
        artifact_metadata=report.model_dump(mode="json"),
    )


async def execute_with_preflight(
    worker: Worker,
    request: WorkerRequest,
    *,
    worker_type: str,
    session_id: str | None,
    timeout_seconds: float,
    diagnostics_service: ProviderDiagnosticsService | None = None,
    secret_registry: SecretRegistry | None = None,
    task_id: str | None = None,
    attempt_count: int = 1,
    logical_execution_key: str | None = None,
) -> tuple[WorkerResult, str]:
    """Execute worker behind pre-dispatch diagnostic gate and orchestrator timeout envelope."""
    diagnostics_enabled = os.environ.get(
        "CODE_AGENT_PRE_DISPATCH_DIAGNOSTICS_ENABLED", "1"
    ).strip().lower() not in ("0", "false", "no", "off")

    if not diagnostics_enabled:
        return await _await_worker_with_timeout(
            worker,
            request,
            worker_type=worker_type,
            session_id=session_id,
            timeout_seconds=timeout_seconds,
        )

    service = diagnostics_service or ProviderDiagnosticsService(
        secret_registry=secret_registry,
        secret_env=getattr(worker, "secret_env", None),
        worker=worker,
        worker_type=worker_type,
    )
    ctx = resolve_execution_context(
        worker,
        request,
        worker_type=worker_type,
        task_id=task_id,
        session_id=session_id,
        attempt_count=attempt_count,
        logical_execution_key=logical_execution_key,
        secret_registry=service.secret_registry,
    )
    report, preflight_elapsed, preflight_budget_exhausted = await _evaluate_preflight_with_timeout(
        service,
        ctx,
        session_id=session_id,
        task_id=task_id,
        worker_type=worker_type,
        context_timeout_seconds=timeout_seconds,
    )
    model_exec = _resolve_request_model_execution_for_envelope(worker, request, worker_type)
    runtime_mode = getattr(request, "runtime_mode", None) or getattr(
        worker, "default_runtime_mode", None
    )

    if report is None and preflight_budget_exhausted:
        res, msg = _preflight_budget_exhausted_result(request, ctx, timeout_seconds)
        return stamp_native_agent_model_execution(res, model_exec, runtime_mode=runtime_mode), msg
    if report is None:
        res, msg = _preflight_timeout_result(request, ctx, service.preflight_timeout)
        return stamp_native_agent_model_execution(res, model_exec, runtime_mode=runtime_mode), msg

    remaining = max(
        0.0,
        timeout_seconds - preflight_elapsed,
    )

    diagnostic_artifact = _preflight_diagnostic_artifact(report)

    if not report.ready:
        res, msg = _preflight_rejection_result(
            request,
            report,
            diagnostic_artifact,
            session_id=session_id,
            task_id=task_id,
            worker_type=worker_type,
        )
        return stamp_native_agent_model_execution(res, model_exec, runtime_mode=runtime_mode), msg

    if remaining <= 0:
        res, msg = _preflight_budget_exhausted_result(request, ctx, timeout_seconds)
        return stamp_native_agent_model_execution(res, model_exec, runtime_mode=runtime_mode), msg

    result, progress = await _await_worker_with_timeout(
        worker,
        request,
        worker_type=worker_type,
        session_id=session_id,
        timeout_seconds=remaining,
    )
    if result is not None:
        result = result.model_copy(update={"artifacts": [*result.artifacts, diagnostic_artifact]})
    return result, progress


# [Moved to orchestrator/nodes/utils.py]


# [Moved to orchestrator/nodes/utils.py]


def _is_already_approved(state: OrchestratorState) -> bool:
    """Return True if the task has already been approved via API or orchestrator."""
    approval_data = state.task.constraints.get("approval")
    if isinstance(approval_data, Mapping):
        status = str(approval_data.get("status") or "").strip().lower()
        source = str(approval_data.get("source") or "").strip().lower()
        if status == "approved" and source in {"api", "orchestrator"}:
            return True
    return False


def _task_requires_approval(state: OrchestratorState) -> bool:
    """Return True if the task involves destructive actions or requires permission."""
    if _is_already_approved(state):
        return False

    constraints = state.task.constraints
    task_text = state.normalized_task_text or state.task.task_text

    # Check TaskSpec override first (generated by the deterministic spec node)
    if state.task_spec is not None and state.task_spec.requires_permission:
        # T-166: If the permission was already granted via an interaction,
        # it satisfies the legacy approval gate as well.
        reason = state.task_spec.permission_reason or "high risk task"
        data = {
            "source": "task_spec",
            "resume_token": f"permission-{state.task.task_id or 'pending'}",
            "reason": reason,
            "risk_level": state.task_spec.risk_level,
        }
        if _is_interaction_requirement_resolved(
            state,
            interaction_type="permission",
            summary=reason,
            data=data,
        ):
            return False

        return True

    if constraints.get("requires_approval") is True:
        return True
    return is_destructive_task(task_text, constraints)


def _is_interaction_requirement_resolved(
    state: OrchestratorState,
    *,
    interaction_type: str,
    summary: str,
    data: Mapping[str, Any],
) -> bool:
    """Return True when an interaction requirement with matching content hash is resolved."""
    content_hash = compute_interaction_content_hash(interaction_type, summary, dict(data))
    interactions = state.task.constraints.get("interactions") or {}
    resolved = interactions.get(content_hash)
    if resolved and resolved.get("status") == "resolved":
        return True

    # Allow resolved interaction continuity by resume token so small wording/question
    # changes across retries do not repeatedly gate the same checkpoint.
    requested_resume_token = data.get("resume_token")
    if not isinstance(requested_resume_token, str) or not requested_resume_token.strip():
        return False
    for interaction in interactions.values():
        if not isinstance(interaction, Mapping):
            continue
        if interaction.get("status") != "resolved":
            continue
        if str(interaction.get("interaction_type") or "") != interaction_type:
            continue
        interaction_data = interaction.get("data")
        if not isinstance(interaction_data, Mapping):
            continue
        if interaction_data.get("resume_token") == requested_resume_token:
            return True
    return False


def _build_approval_checkpoint(state: OrchestratorState) -> ApprovalCheckpoint:
    """Build approval metadata for the current task, if required."""
    if not _task_requires_approval(state):
        return ApprovalCheckpoint()

    task_text = state.normalized_task_text or state.task.task_text
    is_destructive = is_destructive_task(task_text, state.task.constraints)

    # Priority: TaskSpec reason > explicit constraint reason > default reason
    reason = state.task.constraints.get("approval_reason")
    if state.task_spec is not None and state.task_spec.permission_reason:
        reason = state.task_spec.permission_reason

    if not isinstance(reason, str) or not reason.strip():
        reason = (
            "Task includes a potentially destructive action."
            if is_destructive
            else "Manual approval required for this task."
        )

    task_identifier = state.task.task_id or "pending"
    return ApprovalCheckpoint(
        required=True,
        status="pending",
        approval_type="destructive_action" if is_destructive else "manual_approval",
        reason=reason,
        resume_token=f"approval-{task_identifier}",
    )


def _normalize_repair_task_text(value: object) -> str | None:
    """Return a stripped repair task text when present and non-empty."""
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _is_scout_task(state: OrchestratorState) -> bool:
    if state.task_spec is not None and state.task_spec.task_type == "scout":
        return True
    constraints = state.task.constraints if isinstance(state.task.constraints, dict) else {}
    return constraints.get("task_type") == "scout"


def _resolve_state_model_execution(
    state: OrchestratorState,
    *,
    worker: Any | None = None,
    request: WorkerRequest | None = None,
) -> ModelExecutionMetadata | None:
    """Resolve authoritative ModelExecutionMetadata from request, state, or worker."""
    if request is not None and request.model_execution is not None:
        return request.model_execution

    dispatch = (
        WorkerDispatch.model_validate(state.dispatch)
        if isinstance(state.dispatch, dict)
        else state.dispatch
    )
    if dispatch and dispatch.model_execution is not None:
        return dispatch.model_execution

    if dispatch and dispatch.runtime_manifest is not None:
        rm = dispatch.runtime_manifest
        if isinstance(rm, dict):
            w_manifest = rm.get("worker")
            if isinstance(w_manifest, dict) and w_manifest.get("model_execution"):
                m_exec = w_manifest["model_execution"]
                return (
                    ModelExecutionMetadata.model_validate(m_exec)
                    if isinstance(m_exec, dict)
                    else m_exec
                )
        elif hasattr(rm, "worker") and getattr(rm.worker, "model_execution", None):
            return rm.worker.model_execution

    if (
        worker is not None
        and hasattr(worker, "_resolve_request_model_execution")
        and request is not None
    ):
        try:
            resolved = worker._resolve_request_model_execution(request)
            if isinstance(resolved, ModelExecutionMetadata):
                return resolved
            if isinstance(resolved, dict):
                return ModelExecutionMetadata.model_validate(resolved)
            return None
        except Exception:
            logger.debug("Worker-level model execution resolution failed", exc_info=True)

    worker_type = (dispatch.worker_type if dispatch else None) or (
        state.route.chosen_worker if state.route else None
    )
    if not worker_type:
        return None

    model = (dispatch.model if dispatch else None) or (state.route.model if state.route else None)
    reasoning_effort = (dispatch.reasoning_effort if dispatch else None) or (
        state.route.reasoning_effort if state.route else None
    )
    constraints = state.task.constraints if isinstance(state.task.constraints, dict) else {}
    worker_prof = (
        {"model": model, "reasoning_effort": reasoning_effort}
        if (model or reasoning_effort)
        else None
    )

    try:
        return resolve_worker_model_execution(
            str(worker_type),
            task_constraints=constraints,
            worker_profile=worker_prof,
            default_model=model,
            default_reasoning_effort=reasoning_effort,
            task_spec=(
                state.task_spec.model_dump(mode="json") if state.task_spec is not None else None
            ),
            read_only=is_task_read_only(state),
        )
    except ValueError:
        return None


def _build_worker_request_runtime_manifest(
    state: OrchestratorState,
    *,
    worker_profile: str | None,
    runtime_mode: Any,
    read_only: bool,
    task_spec: TaskSpec | None = None,
    model_execution: ModelExecutionMetadata | None = None,
    budget_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the frozen runtime manifest payload for a worker request."""
    route = state.route
    dispatch = (
        WorkerDispatch.model_validate(state.dispatch)
        if isinstance(state.dispatch, dict)
        else state.dispatch
    )
    model = (dispatch.model if dispatch else None) or (route.model if route else None)
    reasoning_effort = (dispatch.reasoning_effort if dispatch else None) or (
        route.reasoning_effort if route else None
    )
    effective_model_execution = model_execution or _resolve_state_model_execution(state)
    return build_runtime_manifest(
        worker_type=(dispatch.worker_type if dispatch else None)
        or (route.chosen_worker if route else None),
        worker_profile=worker_profile,
        runtime_mode=runtime_mode,
        workspace_id=dispatch.workspace_id if dispatch else None,
        model=model,
        reasoning_effort=reasoning_effort,
        model_execution=effective_model_execution,
        task_spec=task_spec or state.task_spec,
        read_only=read_only,
        network_enabled=False,
        budget=budget_override or state.task.budget,
        requested_tools=state.task.tools,
    ).model_dump(mode="json")


def _build_worker_request_task_text(state: OrchestratorState) -> str:
    """Select the task text sent to the worker, including repair overrides."""
    task_text = state.normalized_task_text or state.task.task_text
    constraints = state.task.constraints if isinstance(state.task.constraints, dict) else {}
    normalized_verifier_repair_task_text = _normalize_repair_task_text(
        constraints.get(VERIFIER_REPAIR_REQUEST_CONSTRAINT)
    )
    normalized_review_repair_task_text = _normalize_repair_task_text(
        constraints.get(REPAIR_REQUEST_CONSTRAINT)
    )

    if normalized_verifier_repair_task_text and normalized_review_repair_task_text:
        task_text = "\n".join(
            [
                "Apply the following repair instructions in one pass.",
                "Address verifier failures first, then independent review findings.",
                "",
                "Verifier repair instructions:",
                normalized_verifier_repair_task_text,
                "",
                "Independent review repair instructions:",
                normalized_review_repair_task_text,
                "",
                (
                    "After completing both, run the smallest relevant verification commands "
                    "and summarize."
                ),
            ]
        )
    elif normalized_verifier_repair_task_text:
        task_text = normalized_verifier_repair_task_text
    elif normalized_review_repair_task_text:
        task_text = normalized_review_repair_task_text

    return task_text


def _build_worker_request(
    state: OrchestratorState,
    *,
    task_spec_override: TaskSpec | None = None,
    task_text_override: str | None = None,
    prior_node_context: dict[str, Any] | None = None,
) -> WorkerRequest:
    """Build the typed worker request from orchestrator state."""
    task_text = task_text_override or _build_worker_request_task_text(state)
    route = state.route
    dispatch = (
        WorkerDispatch.model_validate(state.dispatch)
        if isinstance(state.dispatch, dict)
        else state.dispatch
    )
    worker_profile = (dispatch.worker_profile if dispatch else None) or (
        route.chosen_profile if route else None
    )

    task_constraints = state.task.constraints if isinstance(state.task.constraints, dict) else {}
    constraints = dict(task_constraints)
    if str(constraints.get("scout_mode") or "").strip() == "deep":
        constraints["scout_mode"] = state.scout_phase or "repo"

    memory_context = state.memory.model_dump()
    if prior_node_context:
        memory_context["decomposed_task"] = prior_node_context
    if state.scout_phase == "research" and state.scout_phase_results:
        repo_result = next((r.result for r in state.scout_phase_results if r.phase == "repo"), None)
        if repo_result is None:
            logger.warning("Repo phase result is None in scout_phase_results.")
            repo_summary = "Repo phase completed with no summary."
            artifact_list = []
        else:
            repo_summary = repo_result.summary or "Repo phase completed."
            artifact_list = [a.name for a in (repo_result.artifacts or [])]
        session_mem = memory_context.setdefault("session", {})
        session_mem["repo_phase_summary"] = repo_summary
        session_mem["repo_phase_artifacts"] = artifact_list

    is_scout = _is_scout_task(state)
    runtime_mode = (dispatch.runtime_mode if dispatch else None) or (
        route.runtime_mode if route else None
    )
    effective_task_spec = task_spec_override or state.task_spec
    read_only_constraint = (
        constraints.get("read_only") is True or constraints.get("task_type") == "scout"
    )
    if effective_task_spec is not None:
        if effective_task_spec.task_type == "scout":
            read_only = True
        elif effective_task_spec.allowed_actions:
            read_only = "modify_workspace_files" not in effective_task_spec.allowed_actions
        else:
            read_only = read_only_constraint
    else:
        read_only = read_only_constraint

    active_slice: Literal["primary", "node", "repair"] = (
        "repair"
        if state.completion_loop.phase == "repair_requested"
        else "node"
        if task_spec_override is not None
        else "primary"
    )
    slice_budget = effective_slice_budget(state, active_slice=active_slice)
    model_execution = _resolve_state_model_execution(state)
    runtime_manifest = _build_worker_request_runtime_manifest(
        state,
        worker_profile=worker_profile,
        runtime_mode=runtime_mode,
        read_only=bool(read_only),
        task_spec=effective_task_spec,
        model_execution=model_execution,
        budget_override=slice_budget,
    )

    return WorkerRequest(
        worker_type=dispatch.worker_type if dispatch else None,
        session_id=state.session.session_id if state.session is not None else None,
        task_id=state.task.task_id,
        repo_url=state.task.repo_url,
        branch=state.task.branch,
        task_text=task_text,
        memory_context=memory_context,
        task_plan=state.task_plan.model_dump(mode="json") if state.task_plan is not None else None,
        task_spec=effective_task_spec.model_dump(mode="json")
        if effective_task_spec is not None
        else None,
        constraints=constraints,
        budget=slice_budget,
        secrets=dict((state.task.secrets or {}) | {"POETRY_VIRTUALENVS_IN_PROJECT": "true"}),
        secret_refs=state.task.secret_refs,
        tools=state.task.tools,
        worker_profile=worker_profile,
        runtime_mode=runtime_mode,
        runtime_manifest=runtime_manifest,
        workspace_id=dispatch.workspace_id if dispatch else None,
        read_only=read_only,
        response_format="json" if is_scout else "text",
        response_schema=scout_response_schema_for_constraints(constraints) if is_scout else None,
        model_execution=model_execution,
    )


def _skipped_node_result(node: DecomposedTaskNode, reason: str) -> WorkerResult:
    """Build an explicit result for a node blocked by an upstream failure."""
    return WorkerResult(
        status="failure",
        summary=f"Node skipped because a dependency did not complete: {reason}",
        failure_kind="incomplete_delivery",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        execution_not_started=True,
    )


_SENSITIVE_INPUT_KEYS = frozenset({"secret", "token", "password", "authorization", "callback_url"})


def _redact_effective_input(value: Any, secret_values: set[str]) -> Any:
    if isinstance(value, dict):
        return {
            key: (
                "[REDACTED]"
                if isinstance(key, str)
                and any(sensitive_key in key.lower() for sensitive_key in _SENSITIVE_INPUT_KEYS)
                else _redact_effective_input(item, secret_values)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact_effective_input(item, secret_values) for item in value]
    if isinstance(value, str):
        redacted = value
        for secret in secret_values:
            if isinstance(secret, str) and secret.strip():
                redacted = redacted.replace(secret, "[REDACTED]")
        return redacted
    return value


def _effective_input_evidence(
    state: OrchestratorState, node: DecomposedTaskNode, prior_context: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    """Create the bounded operator-facing input evidence for a node attempt."""
    task_spec = node.task_spec
    payload = {
        "node_id": node.node_id,
        "node_kind": node.node_kind,
        "goal": getattr(task_spec, "goal", ""),
        "acceptance_criteria": getattr(task_spec, "acceptance_criteria", []),
        "parent_task_text": state.normalized_task_text or state.task.task_text,
        "dependencies": prior_context,
    }
    summary = _redact_effective_input(payload, set((state.task.secrets or {}).values()))
    canonical = json.dumps(summary, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return summary, hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _start_node_attempt(
    session_factory: Callable[[], Session] | None,
    state: OrchestratorState,
    node: DecomposedTaskNode,
    summary: dict[str, Any],
    digest: str,
) -> str | None:
    if session_factory is None or not state.task.task_id:
        return None
    with session_scope(cast(sessionmaker[Session], session_factory)) as session:
        plan = ExecutionPlanRepository(session).get_by_task_id(state.task.task_id)
        if plan is None:
            return None
        dispatch = state.dispatch
        route = state.route
        task = session.get(Task, state.task.task_id)
        trace_context = task.trace_context if task is not None else None
        traceparent = trace_context.get("traceparent") if isinstance(trace_context, dict) else None
        trace_parts = traceparent.split("-") if isinstance(traceparent, str) else []
        trace_id = trace_parts[1] if len(trace_parts) > 1 else None
        attempt = ExecutionPlanRepository(session).start_attempt(
            plan_id=plan.id,
            node_id=node.node_id,
            effective_input_summary=summary,
            effective_input_digest=digest,
            worker_type=(str(dispatch.worker_type) if dispatch and dispatch.worker_type else None)
            or (str(route.chosen_worker) if route and route.chosen_worker else None),
            worker_profile=(dispatch.worker_profile if dispatch else None)
            or (route.chosen_profile if route else None),
            runtime_mode=(
                str(dispatch.runtime_mode) if dispatch and dispatch.runtime_mode else None
            )
            or (str(route.runtime_mode) if route and route.runtime_mode else None),
            workspace_id=dispatch.workspace_id if dispatch else None,
            worker_run_id=dispatch.run_id if dispatch else None,
            task_trace_id=trace_id,
        )
        return attempt.id


def _finish_node_attempt(
    session_factory: Callable[[], Session] | None, attempt_id: str | None, result: WorkerResult
) -> None:
    if session_factory is None or attempt_id is None:
        return
    with session_scope(cast(sessionmaker[Session], session_factory)) as session:
        status = (
            "completed"
            if result.status == "success"
            else "blocked"
            if result.next_action_hint == "request_higher_permission"
            else "failed"
        )
        ExecutionPlanRepository(session).finish_attempt(
            attempt_id=attempt_id,
            status=status,
            failure_kind=result.failure_kind,
            workspace_id=result.workspace_id,
        )


async def _execute_decomposed_node(
    *,
    session_factory: Callable[[], Session] | None,
    state: OrchestratorState,
    worker: Worker,
    request: WorkerRequest,
    node: DecomposedTaskNode,
    logical_attempt: int,
    plan_id: str | None,
    effective_input_summary: dict[str, Any],
    effective_input_digest: str,
    task_trace_id: str | None,
    node_envelope_artifact: ArtifactReference | None = None,
    diagnostics_service: ProviderDiagnosticsService | None = None,
    secret_registry: SecretRegistry | None = None,
) -> tuple[WorkerResult | None, NodeOutcome | None]:
    """Dispatch one node through durable persistence or the legacy fallback."""
    if session_factory is not None and state.task.task_id and plan_id is not None:
        activity_request = NodeActivityRequest(
            task_id=state.task.task_id,
            plan_id=plan_id,
            node_id=node.node_id,
            logical_attempt=logical_attempt,
            logical_activity_key=logical_activity_key(plan_id, node.node_id, logical_attempt),
            effective_input_digest=effective_input_digest,
            task_trace_id=task_trace_id,
        )

        async def execute_worker() -> WorkerResult:
            result, _progress = await execute_with_preflight(
                worker,
                request,
                worker_type=state.dispatch.worker_type or state.route.chosen_worker or "unknown",
                session_id=request.session_id,
                timeout_seconds=_resolve_orchestrator_timeout_seconds(state),
                diagnostics_service=diagnostics_service,
                secret_registry=secret_registry,
                task_id=state.task.task_id,
                attempt_count=logical_attempt,
                logical_execution_key=activity_request.logical_activity_key,
            )
            if result is not None and node_envelope_artifact is not None:
                result = result.model_copy(
                    update={"artifacts": [*result.artifacts, node_envelope_artifact]}
                )
            return result

        while True:
            try:
                _result_ref, outcome = await NodeExecutionService(session_factory).execute(
                    activity=activity_request,
                    request=request,
                    effective_input_summary=effective_input_summary,
                    execute_worker=execute_worker,
                )
                return outcome.result if outcome is not None else None, outcome
            except NodeActivityInProgress:
                await asyncio.sleep(1)
    fallback_key = (
        logical_activity_key(plan_id, node.node_id, logical_attempt)
        if plan_id is not None
        else f"{state.task.task_id}:{node.node_id}:attempt:{logical_attempt}"
    )
    result, _progress = await execute_with_preflight(
        worker,
        request,
        worker_type=state.dispatch.worker_type or state.route.chosen_worker or "unknown",
        session_id=request.session_id,
        timeout_seconds=_resolve_orchestrator_timeout_seconds(state),
        diagnostics_service=diagnostics_service,
        secret_registry=secret_registry,
        task_id=state.task.task_id,
        attempt_count=logical_attempt,
        logical_execution_key=fallback_key,
    )
    if result is not None and node_envelope_artifact is not None:
        result = result.model_copy(
            update={"artifacts": [*result.artifacts, node_envelope_artifact]}
        )
    return result, None


def _aggregate_decomposed_results(
    outcomes: list[NodeOutcome], state: OrchestratorState | None = None
) -> WorkerResult:
    """Merge sequential node results into the existing parent worker contract."""
    failed = next(
        (outcome for outcome in outcomes if outcome.status in ("failed", "blocked")),
        None,
    )
    skipped = [outcome for outcome in outcomes if outcome.status == "skipped"]
    all_commands = [
        command for outcome in outcomes for command in (outcome.result.commands_run or [])
    ]
    all_tests = [test for outcome in outcomes for test in (outcome.result.test_results or [])]
    all_artifacts = [
        artifact for outcome in outcomes for artifact in (outcome.result.artifacts or [])
    ]
    changed_files = list(
        dict.fromkeys(
            file_path for outcome in outcomes for file_path in (outcome.result.files_changed or [])
        )
    )
    summaries = [
        f"{outcome.node_id}: {outcome.result.summary or outcome.status}" for outcome in outcomes
    ]
    successful_results = [
        outcome.result for outcome in outcomes if outcome.result.status == "success"
    ]
    failed_results = [outcome.result for outcome in outcomes if outcome.result.status != "success"]
    execution_not_started = bool(outcomes) and all(
        outcome.result.execution_not_started for outcome in outcomes
    )
    preflight_rejected = execution_not_started and any(
        outcome.result.preflight_rejected for outcome in outcomes
    )
    status: Literal["success", "failure"] = (
        "failure" if failed is not None or skipped else "success"
    )
    executed_outcomes = [
        outcome
        for outcome in outcomes
        if outcome.status != "skipped" and outcome.result is not None
    ]
    hierarchical_budget = (
        compute_hierarchical_budget_ledger(state, active_slice="node").model_dump(mode="json")
        if state is not None
        else None
    )
    return WorkerResult(
        status=status,
        summary="Sequential DAG results:\n" + "\n".join(f"- {summary}" for summary in summaries),
        failure_kind=failed.result.failure_kind if failed is not None else None,
        workspace_id=next(
            (outcome.result.workspace_id for outcome in outcomes if outcome.result.workspace_id),
            None,
        ),
        budget_usage={
            "node_count": len(outcomes),
            "nodes": {outcome.node_id: outcome.result.budget_usage or {} for outcome in outcomes},
            **({"hierarchical_budget": hierarchical_budget} if hierarchical_budget else {}),
        },
        commands_run=all_commands,
        files_changed=changed_files,
        test_results=all_tests,
        artifacts=all_artifacts,
        review_result=next(
            (
                result.review_result
                for result in reversed(successful_results)
                if result.review_result
            ),
            None,
        ),
        diff_text=next(
            (result.diff_text for result in reversed(successful_results) if result.diff_text),
            None,
        ),
        json_payload=next(
            (result.json_payload for result in reversed(successful_results) if result.json_payload),
            None,
        ),
        friction_reports=[
            report for result in outcomes for report in (result.result.friction_reports or [])
        ],
        maintenance_requests=[
            request for result in outcomes for request in (result.result.maintenance_requests or [])
        ],
        memory_to_persist=[
            entry for result in outcomes for entry in (result.result.memory_to_persist or [])
        ],
        delivery_metadata=next(
            (
                result.delivery_metadata
                for result in reversed(successful_results)
                if result.delivery_metadata
            ),
            None,
        ),
        requested_permission=next(
            (
                result.requested_permission
                for result in reversed(failed_results)
                if result.requested_permission
            ),
            None,
        ),
        next_action_hint=(
            failed.result.next_action_hint
            if failed is not None and failed.result.next_action_hint == "request_higher_permission"
            else "inspect_failed_node"
            if status == "failure"
            else "persist_memory"
        ),
        preflight_rejected=preflight_rejected,
        execution_not_started=execution_not_started,
        model_execution=(
            executed_outcomes[0].result.model_execution
            if (
                bool(executed_outcomes)
                and isinstance(executed_outcomes[0].result.model_execution, ModelExecutionMetadata)
                and all(
                    isinstance(outcome.result.model_execution, ModelExecutionMetadata)
                    and (
                        outcome.result.model_execution.provider
                        == executed_outcomes[0].result.model_execution.provider
                        and outcome.result.model_execution.model
                        == executed_outcomes[0].result.model_execution.model
                        and outcome.result.model_execution.reasoning_effort
                        == executed_outcomes[0].result.model_execution.reasoning_effort
                    )
                    for outcome in executed_outcomes
                )
            )
            else None
        ),
    )


def _fallback_decomposed_node_result(
    request: WorkerRequest,
    worker: Worker,
    state: OrchestratorState,
    node_envelope_artifact: ArtifactReference | None,
) -> WorkerResult:
    """Build a failure result stamping model_execution when node execution returns None."""
    node_model_exec = request.model_execution or _resolve_request_model_execution_for_envelope(
        worker, request, getattr(state.dispatch, "worker_type", "codex")
    )
    raw_fallback = WorkerResult(
        status="failure",
        summary="Node execution returned no result.",
        failure_kind="worker_failure",
        artifacts=[node_envelope_artifact] if node_envelope_artifact is not None else [],
        model_execution=node_model_exec,
    )
    node_runtime_mode = getattr(state.dispatch, "runtime_mode", None)
    return stamp_native_agent_model_execution(
        raw_fallback, node_model_exec, runtime_mode=node_runtime_mode
    )


async def _await_decomposed_nodes(
    state: OrchestratorState,
    worker: Worker,
    session_factory: Callable[[], Session] | None = None,
    *,
    workspace_path_resolver: Callable[[str], Path] | None = None,
    context_envelope_enabled: bool = True,
    diagnostics_service: ProviderDiagnosticsService | None = None,
    secret_registry: SecretRegistry | None = None,
) -> tuple[WorkerResult, list[NodeOutcome], dict[str, Any] | None]:
    """Run ready decomposed nodes one at a time in the shared workspace."""
    plan = state.decomposed_plan
    if plan is None or plan.status != "decomposed":
        raise ValueError("decomposed node execution requires a validated decomposition")

    outcomes: list[NodeOutcome] = list(state.node_outcomes)
    completed_node_ids = {outcome.node_id for outcome in outcomes if outcome.status == "completed"}
    pending = {node.node_id: node for node in plan.nodes if node.node_id not in completed_node_ids}
    last_manifest: dict[str, Any] | None = None
    plan_id: str | None = None
    task_trace_id: str | None = None
    if session_factory is not None and state.task.task_id:
        with session_scope(cast(sessionmaker[Session], session_factory)) as session:
            task = session.scalar(
                select(Task)
                .where(Task.id == state.task.task_id)
                .options(selectinload(Task.execution_plan))
            )
            plan_id = task.execution_plan.id if task and task.execution_plan else None
            trace_context = task.trace_context if task else None
            traceparent = (
                trace_context.get("traceparent") if isinstance(trace_context, dict) else None
            )
            trace_parts = traceparent.split("-") if isinstance(traceparent, str) else []
            task_trace_id = trace_parts[1] if len(trace_parts) > 1 else None
    while pending:
        outcome_by_id = {outcome.node_id: outcome for outcome in outcomes}
        ready_node = next(
            (
                node
                for node in pending.values()
                if all(dependency in outcome_by_id for dependency in node.depends_on)
            ),
            None,
        )
        if ready_node is None:
            raise ValueError("validated decomposition contains an unresolvable dependency")

        dependencies = [outcome_by_id[dependency] for dependency in ready_node.depends_on]
        failed_dependency = next(
            (dependency for dependency in dependencies if dependency.status != "completed"),
            None,
        )
        if failed_dependency is not None:
            skipped_result = _skipped_node_result(ready_node, failed_dependency.node_id)
            outcomes = [outcome for outcome in outcomes if outcome.node_id != ready_node.node_id]
            outcomes.append(
                NodeOutcome(
                    node_id=ready_node.node_id,
                    status="skipped",
                    result=skipped_result,
                    dependencies=ready_node.depends_on,
                )
            )
            pending.pop(ready_node.node_id)
            continue

        prior_context = {
            dependency.node_id: {
                "summary": dependency.result.summary,
                "files_changed": dependency.result.files_changed or [],
                "artifacts": [
                    artifact.model_dump(mode="json")
                    for artifact in (dependency.result.artifacts or [])
                ],
            }
            for dependency in dependencies
        }
        budget_spec = resolve_budget_spec(state.task.budget, constraints=state.task.constraints)
        allowed_attempts = min(ready_node.max_attempts, budget_spec.node.max_node_attempts)
        attempts = 0
        result: WorkerResult | None = None
        attempt_outcomes = list(outcomes)
        while attempts < allowed_attempts:
            node_state = state.model_copy(
                update={
                    "task_plan": None,
                    "task_spec": ready_node.task_spec,
                    "node_outcomes": attempt_outcomes,
                }
            )
            gate_eligible, gate_reason, gate_ledger = check_pre_dispatch_budget_gate(
                node_state, active_slice="node"
            )
            if not gate_eligible:
                model_exec = _resolve_state_model_execution(node_state)
                result = WorkerResult(
                    status="failure",
                    failure_kind="budget_exceeded",
                    execution_not_started=True,
                    next_action_hint="await_manual_follow_up",
                    summary=(
                        f"Node execution halted: hierarchical budget exhausted ({gate_reason})."
                    ),
                    budget_usage={
                        "hierarchical_budget": gate_ledger.model_dump(mode="json"),
                        **(
                            {
                                "native_agent": {
                                    "model_execution": model_exec.model_dump(mode="json")
                                }
                            }
                            if model_exec
                            else {}
                        ),
                    },
                )
                break
            attempts += 1
            parent_task_text = state.normalized_task_text or state.task.task_text
            node_task_text = (
                f"Parent task:\n{parent_task_text}\n\n"
                f"Current DAG node ({ready_node.node_id}): {ready_node.task_spec.goal}\n"
                f"Node acceptance criteria: {'; '.join(ready_node.task_spec.acceptance_criteria)}"
            )
            request = _build_worker_request(
                node_state,
                task_spec_override=ready_node.task_spec,
                task_text_override=node_task_text,
                prior_node_context=prior_context,
            )
            node_envelope_artifact = None
            envelope_status = "disabled"
            if context_envelope_enabled:
                ws_path = (
                    workspace_path_resolver(request.workspace_id)
                    if workspace_path_resolver and request.workspace_id
                    else None
                )
                trusted_git = (
                    ws_path.parent / ".code-agent-git" / request.workspace_id
                    if ws_path and request.workspace_id
                    else None
                )
                trusted_dir = trusted_git if trusted_git and trusted_git.is_dir() else None
                envelope, envelope_status = assemble_context_envelope(
                    task_id=state.task.task_id or "",
                    session_id=state.session.session_id if state.session else None,
                    node_id=ready_node.node_id,
                    dispatch_role="decomposed_node",
                    logical_attempt=attempts,
                    task_spec=ready_node.task_spec,
                    task_text=node_task_text,
                    memory_context=state.memory,
                    worker_request=request,
                    prior_node_context=prior_context,
                    workspace_path=ws_path,
                    trusted_git_dir=trusted_dir,
                )
                if envelope is not None:
                    envelope_dump = envelope.model_dump(mode="json")
                    request = request.model_copy(
                        update={"context_envelope": copy.deepcopy(envelope_dump)}
                    )
                    node_envelope_artifact = ArtifactReference(
                        name=f"context_envelope_{ready_node.node_id}",
                        uri=f"envelope://{envelope.envelope_id}",
                        artifact_type="context_envelope",
                        artifact_metadata=copy.deepcopy(envelope_dump),
                    )
            current_manifest = dict(request.runtime_manifest or {})
            current_manifest["context_envelope_status"] = envelope_status
            request = request.model_copy(update={"runtime_manifest": current_manifest})

            evidence, digest = _effective_input_evidence(state, ready_node, prior_context)
            last_manifest = request.runtime_manifest
            result, persisted_outcome = await _execute_decomposed_node(
                session_factory=session_factory,
                state=node_state,
                worker=worker,
                request=request,
                node=ready_node,
                logical_attempt=attempts,
                plan_id=plan_id,
                effective_input_summary=evidence,
                effective_input_digest=digest,
                task_trace_id=task_trace_id,
                node_envelope_artifact=node_envelope_artifact,
                diagnostics_service=diagnostics_service,
                secret_registry=secret_registry,
            )
            if result is None:
                logger.warning("Node execution result is None, falling back to failure default.")
                result = _fallback_decomposed_node_result(
                    request, worker, state, node_envelope_artifact
                )
                break
            result = attach_hierarchical_budget_usage(result, node_state, active_slice="node")
            if result.status == "success" or result.next_action_hint == "request_higher_permission":
                break
            attempt_outcomes = [o for o in attempt_outcomes if o.node_id != ready_node.node_id]
            attempt_outcomes.append(
                NodeOutcome(
                    node_id=ready_node.node_id,
                    status="failed",
                    result=result,
                    dependencies=ready_node.depends_on,
                    attempts=attempts,
                )
            )
        if result is None:
            logger.warning(
                "Node execution completed without a result, falling back to failure default."
            )
            result = _fallback_decomposed_node_result(
                request, worker, state, node_envelope_artifact
            )
        if result.workspace_id is None and state.dispatch.workspace_id:
            result = result.model_copy(update={"workspace_id": state.dispatch.workspace_id})
        outcomes = [outcome for outcome in outcomes if outcome.node_id != ready_node.node_id]
        node_outcome = (
            persisted_outcome.model_copy(update={"dependencies": ready_node.depends_on})
            if persisted_outcome
            else NodeOutcome(
                node_id=ready_node.node_id,
                status=(
                    "completed"
                    if result.status == "success"
                    else "blocked"
                    if result.next_action_hint == "request_higher_permission"
                    else "failed"
                ),
                result=result,
                dependencies=ready_node.depends_on,
                attempts=attempts,
            )
        )
        outcomes.append(node_outcome)
        pending.pop(ready_node.node_id)
        if result.next_action_hint == "request_higher_permission":
            break

    terminal_state = state.model_copy(update={"node_outcomes": outcomes})
    return _aggregate_decomposed_results(outcomes, state=terminal_state), outcomes, last_manifest


def _default_worker_result_provider(request: WorkerRequest) -> WorkerResult:
    """Return a fake successful worker result for the skeleton happy path."""
    return WorkerResult(
        status="success",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        next_action_hint="persist_memory",
        summary=f"Fake worker completed: {request.task_text}",
    )


# [Moved to orchestrator/nodes/utils.py]


def _execution_profile_sort_key(profile: WorkerProfile) -> tuple[int, int, str]:
    """Rank profiles deterministically for execution routing defaults."""
    runtime_rank = (
        0
        if profile.runtime_mode == "native_agent"
        else 1
        if profile.runtime_mode == "tool_loop"
        else 2
    )
    mutation_rank = 0 if profile.mutation_policy == "patch_allowed" else 1
    return (runtime_rank, mutation_rank, profile.name)


def _select_default_profile_for_worker(
    profiles: Mapping[str, WorkerProfile],
    worker_type: WorkerType,
) -> str | None:
    """Pick one execution-capable profile for a worker type."""
    candidates = [
        profile
        for profile in profiles.values()
        if profile.worker_type == worker_type
        and profile.runtime_mode in {"native_agent", "tool_loop"}
        and (not profile.capability_tags or "execution" in profile.capability_tags)
    ]
    if not candidates:
        return None
    candidates.sort(key=_execution_profile_sort_key)
    return candidates[0].name


def _routable_execution_profiles(
    state: OrchestratorState,
    profiles: Mapping[str, WorkerProfile],
    available_workers: frozenset[str],
) -> dict[str, WorkerProfile]:
    """Filter available profiles to those compatible with the task request."""
    SUPPORTED_RUNTIME_MODES: Final = {"native_agent", "tool_loop", "reviewer_only", "planner_only"}
    delivery_mode = state.task_spec.delivery_mode if state.task_spec is not None else None
    requires_read_only = bool(state.task.constraints.get("read_only")) or _is_scout_task(state)

    selected: dict[str, WorkerProfile] = {}
    for name, profile in profiles.items():
        if profile.worker_type not in available_workers:
            continue
        if profile.runtime_mode not in SUPPORTED_RUNTIME_MODES:
            continue
        if profile.capability_tags and not any(
            tag in profile.capability_tags for tag in ["execution", "review", "planning"]
        ):
            continue

        # Mutation policy matching:
        # 1. If task is explicitly read-only, only read-only profiles are allowed.
        # 2. If task allows mutations, both patch-allowed and read-only execution profiles
        #    remain routable (read-only execution is a safe subset).
        if requires_read_only and profile.mutation_policy != "read_only":
            continue

        if delivery_mode and delivery_mode != "summary" and profile.supported_delivery_modes:
            if delivery_mode not in profile.supported_delivery_modes:
                continue
        selected[name] = profile
    return selected


def _route_for_profile(
    profile: WorkerProfile,
    *,
    reason: str,
    override_applied: bool,
) -> RouteDecision:
    """Build a route decision pinned to a concrete worker profile."""
    return RouteDecision(
        chosen_worker=profile.worker_type,
        chosen_profile=profile.name,
        runtime_mode=profile.runtime_mode,
        route_reason=reason,
        override_applied=override_applied,
        model=profile.model,
        reasoning_effort=profile.reasoning_effort,
    )


def _route_from_worker_choice(
    worker_route: RouteDecision,
    profiles: Mapping[str, WorkerProfile],
) -> RouteDecision:
    """Convert a worker-only routing decision into a profile-aware decision."""
    chosen_worker = worker_route.chosen_worker
    if chosen_worker is None:
        return worker_route

    profile_name = _select_default_profile_for_worker(profiles, chosen_worker)
    if profile_name is None:
        return worker_route

    profile = profiles[profile_name]
    return RouteDecision(
        chosen_worker=chosen_worker,
        chosen_profile=profile_name,
        runtime_mode=profile.runtime_mode,
        route_reason=worker_route.route_reason,
        override_applied=worker_route.override_applied,
        model=profile.model,
        reasoning_effort=profile.reasoning_effort,
    )


def _worker_unavailable_result(
    worker_type: str | None,
    *,
    available_workers: frozenset[str],
) -> WorkerResult:
    """Return a structured error when routing selects an unavailable worker."""
    available_workers_text = ", ".join(sorted(available_workers))
    selected_worker = worker_type or "unknown"
    return WorkerResult(
        status="failure",
        summary=(
            f"No worker is available for route '{selected_worker}'. "
            f"Available workers: {available_workers_text}."
        ),
        failure_kind="provider_error",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        next_action_hint="configure_requested_worker",
    )


def _profile_unavailable_result(
    profile_name: str,
    *,
    available_profiles: frozenset[str],
) -> WorkerResult:
    """Return a structured error when routing selects an unavailable worker profile."""
    available_profiles_text = ", ".join(sorted(available_profiles)) or "none"
    return WorkerResult(
        status="failure",
        summary=(
            f"No routable worker profile is available for route '{profile_name}'. "
            f"Available profiles: {available_profiles_text}."
        ),
        failure_kind="provider_error",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        next_action_hint="configure_requested_worker_profile",
    )


def _worker_missing_routable_profile_result(
    worker_type: str | None,
    *,
    available_profiles: frozenset[str],
) -> WorkerResult:
    """Return a structured error when worker selection has no routable execution profile."""
    available_profiles_text = ", ".join(sorted(available_profiles)) or "none"
    selected_worker = worker_type or "unknown"
    return WorkerResult(
        status="failure",
        summary=(
            f"No routable worker profile is available for worker route '{selected_worker}'. "
            f"Available profiles: {available_profiles_text}."
        ),
        failure_kind="provider_error",
        commands_run=[],
        files_changed=[],
        test_results=[],
        artifacts=[],
        next_action_hint="configure_requested_worker_profile",
    )


async def generate_task_spec(
    state_input: OrchestratorState,
    *,
    orchestrator_brain: OrchestratorBrain | None = None,
) -> dict[str, Any]:
    """Generate the structured task contract before memory loading and worker routing."""
    state = _ensure_state(state_input)
    with start_optional_span(
        tracer_name="orchestrator.graph",
        span_name="orchestrator.node.generate_task_spec",
        attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
        task_id=state.task.task_id,
        session_id=state.session.session_id if state.session else None,
        attempt=state.attempt_count,
        task_kind=state.task_kind,
        route_reason=state.route.route_reason if state.route else None,
        verification_summary=state.verification.summary if state.verification else None,
    ):
        task_spec = state.task_spec or build_task_spec_for_request(
            state.task,
            task_kind=state.task_kind,
            task_plan=state.task_plan,
        )
        brain_report: TaskSpecBrainMergeReport | None = None
        set_current_span_attribute(
            "code_agent.brain.task_spec.enabled",
            orchestrator_brain is not None,
        )
        if orchestrator_brain is not None:
            task_spec, brain_report = await _execute_task_spec_brain_method(
                state, task_spec, orchestrator_brain
            )
            if brain_report is not None:
                _record_task_spec_brain_telemetry(brain_report)
        task_spec = _apply_loaded_repo_profile_to_task_spec(state, task_spec)

        return _build_task_spec_response(state, task_spec, brain_report)


def build_generate_task_spec_and_route_node(
    available_workers: frozenset[str],
    *,
    available_profiles: Mapping[str, WorkerProfile] | None = None,
    orchestrator_brain: OrchestratorBrain | None = None,
    primary_worker: WorkerType | None = None,
) -> Callable[[OrchestratorState], Awaitable[dict[str, Any]]]:
    """Build one node that derives TaskSpec and route in a single brain call."""

    async def generate_task_spec_and_route_node(state_input: OrchestratorState) -> dict[str, Any]:
        state = _ensure_state(state_input)
        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.generate_task_spec_and_route",
            attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
            task_id=state.task.task_id,
            session_id=state.session.session_id if state.session else None,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            task_spec = state.task_spec or build_task_spec_for_request(
                state.task,
                task_kind=state.task_kind,
                task_plan=state.task_plan,
            )
            task_spec = _apply_loaded_repo_profile_to_task_spec(state, task_spec)
            state_for_route = state.model_copy(update={"task_spec": task_spec})
            route = _compute_route_decision(
                state_for_route,
                available_workers,
                available_profiles=available_profiles,
                primary_worker=primary_worker,
            )

            task_spec_brain_report: TaskSpecBrainMergeReport | None = None
            route_brain_report: RouteBrainMergeReport | None = None
            unified_attempted = False
            if orchestrator_brain is not None and _should_attempt_brain_route(state):
                unified_attempted = True
                provider_name = type(orchestrator_brain).__name__
                unified_method = getattr(orchestrator_brain, "suggest_task_spec_and_route", None)
                if not callable(unified_method):
                    return _handle_missing_unified_method(state, task_spec, route, provider_name)
                (
                    task_spec,
                    route,
                    task_spec_brain_report,
                    route_brain_report,
                ) = await _execute_unified_brain_method(
                    state=state,
                    task_spec=task_spec,
                    route=route,
                    available_workers=available_workers,
                    available_profiles=available_profiles,
                    unified_method=unified_method,
                    provider_name=provider_name,
                    primary_worker=primary_worker,
                )
                task_spec = _apply_loaded_repo_profile_to_task_spec(state, task_spec)

            return _build_task_spec_and_route_response(
                state=state,
                task_spec=task_spec,
                route=route,
                task_spec_brain_report=task_spec_brain_report,
                route_brain_report=route_brain_report,
                unified_attempted=unified_attempted,
            )

    return generate_task_spec_and_route_node


def _apply_loaded_repo_profile_to_task_spec(
    state: OrchestratorState,
    task_spec: TaskSpec,
) -> TaskSpec:
    """Overlay the loaded repo profile onto newly generated TaskSpecs."""
    if state.repo_profile is None:
        return task_spec
    return apply_repo_profile_to_task_spec(
        task_spec,
        state.repo_profile,
        task_plan=state.task_plan,
    )


def _build_task_spec_response(
    state: OrchestratorState, task_spec: TaskSpec, brain_report: TaskSpecBrainMergeReport | None
) -> dict[str, Any]:
    policy_violations = validate_task_spec_policy(task_spec)
    progress_message = "task spec generated"
    if policy_violations:
        progress_message = "task spec generated with policy warnings"
    elif brain_report is not None and brain_report.applied:
        progress_message = "task spec generated with brain enrichment"
    elif task_spec.requires_clarification:
        progress_message = "clarification required before execution"

    event_payload: dict[str, Any] = {
        "task_spec": task_spec.model_dump(mode="json"),
        "policy_violations": policy_violations,
    }
    if brain_report is not None:
        event_payload["brain"] = brain_report.model_dump(mode="json")

    set_span_input_output(input_data=state.task_kind, output_data=event_payload)
    set_span_status_from_outcome("success")

    response: dict[str, Any] = {
        "current_step": "generate_task_spec",
        "task_spec": task_spec.model_dump(),
        "progress_updates": _progress_update(state, progress_message),
        **_timeline_event(
            state,
            TimelineEventType.TASK_SPEC_GENERATED,
            message="TaskSpec generated for worker routing.",
            payload=event_payload,
        ),
    }
    _apply_response_policy_and_clarification(state, response, task_spec, policy_violations)
    return response


async def _execute_task_spec_brain_method(
    state: OrchestratorState,
    task_spec: TaskSpec,
    orchestrator_brain: OrchestratorBrain,
) -> tuple[TaskSpec, TaskSpecBrainMergeReport | None]:
    provider_name = type(orchestrator_brain).__name__
    set_current_span_attribute("code_agent.brain.task_spec.provider", provider_name)
    brain_report: TaskSpecBrainMergeReport | None = None
    try:
        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.generate_task_spec.brain",
            attributes={"openinference.span.kind": SPAN_KIND_TOOL},
            task_id=state.task.task_id,
            session_id=state.session.session_id if state.session else None,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            suggestion = await orchestrator_brain.suggest_task_spec(
                task=state.task,
                task_kind=state.task_kind,
                task_plan=state.task_plan,
                task_spec=task_spec,
            )
            set_span_input_output(
                input_data=task_spec.model_dump(),
                output_data=suggestion.model_dump() if suggestion else None,
            )
    except Exception as exc:
        logger.warning(
            "Orchestrator brain suggestion failed; falling back to deterministic TaskSpec.",
            exc_info=True,
            extra={
                "session_id": (state.session.session_id if state.session is not None else None),
                "task_id": state.task.task_id,
                "brain_provider": provider_name,
            },
        )
        detail = str(exc).strip()
        brain_report = TaskSpecBrainMergeReport(
            enabled=True,
            provider=provider_name,
            error=(f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__),
        )
    else:
        if suggestion is None:
            brain_report = TaskSpecBrainMergeReport(
                enabled=True,
                provider=provider_name,
            )
        else:
            task_spec, brain_report = apply_task_spec_brain_suggestion(
                task_spec=task_spec,
                suggestion=suggestion,
                provider=provider_name,
            )
    return task_spec, brain_report


def _record_task_spec_brain_telemetry(brain_report: TaskSpecBrainMergeReport) -> None:
    fallback_reason_code = (
        "brain_error"
        if brain_report.error
        else ("brain_not_applied" if not brain_report.applied else "brain_applied")
    )
    fallback_reason_detail = (
        brain_report.error
        if brain_report.error
        else ("no_suggestion_or_clamped" if not brain_report.applied else "applied")
    )
    set_current_span_attribute("code_agent.brain.task_spec.attempted", True)
    set_current_span_attribute("code_agent.brain.task_spec.applied", brain_report.applied)
    set_current_span_attribute("code_agent.brain.task_spec.error", bool(brain_report.error))
    set_current_span_attribute("code_agent.brain.task_spec.fallback_reason", fallback_reason_code)
    set_current_span_attribute(
        "code_agent.brain.task_spec.fallback_reason_detail", fallback_reason_detail
    )
    set_current_span_attribute("code_agent.fallback.used", True)
    set_current_span_attribute("code_agent.fallback.from", brain_report.provider or "brain")
    set_current_span_attribute("code_agent.fallback.to", "deterministic_task_spec")
    set_current_span_attribute("code_agent.fallback.reason_code", fallback_reason_code)
    if brain_report.error:
        set_current_span_attribute("code_agent.brain.task_spec.error_message", brain_report.error)
    add_current_span_event(
        "code_agent.brain.task_spec.outcome",
        {
            "provider": brain_report.provider or "unknown",
            "applied": brain_report.applied,
            "error": bool(brain_report.error),
            "fallback_reason": fallback_reason_code,
            "fallback_reason_detail": fallback_reason_detail,
            "ignored_fields_count": len(brain_report.ignored_fields),
        },
    )


def _build_task_spec_and_route_response(
    state: OrchestratorState,
    task_spec: TaskSpec,
    route: RouteDecision,
    task_spec_brain_report: TaskSpecBrainMergeReport | None,
    route_brain_report: RouteBrainMergeReport | None,
    unified_attempted: bool,
) -> dict[str, Any]:
    if unified_attempted:
        _record_unified_attempted_telemetry(task_spec_brain_report, route_brain_report)

    proposal = task_spec_brain_report.execution_plan if task_spec_brain_report else None
    fallback_reason = (
        task_spec_brain_report.execution_plan_error if task_spec_brain_report else None
    ) or ("missing_plan" if unified_attempted else "planner_not_used")
    task_spec, task_plan, planning = resolve_execution_plan(
        state, task_spec, proposal, fallback_reason
    )
    if task_plan is not None and state.task_plan is None:
        task_spec = apply_repo_profile_to_task_spec(task_spec, state.repo_profile, task_plan)
    policy_violations = validate_task_spec_policy(task_spec)
    progress_message = "task spec and route generated"
    if policy_violations:
        progress_message = "task spec generated with policy warnings"
    elif task_spec.requires_clarification:
        progress_message = "clarification required before execution"

    event_payload: dict[str, Any] = {
        "task_spec": task_spec.model_dump(mode="json"),
        "route": route.model_dump(mode="json"),
        "policy_violations": policy_violations,
        "execution_planning": planning,
    }
    if task_spec_brain_report is not None or route_brain_report is not None:
        event_payload["brain"] = {
            "task_spec": (
                task_spec_brain_report.model_dump(mode="json")
                if task_spec_brain_report is not None
                else None
            ),
            "route": (
                route_brain_report.model_dump(mode="json")
                if route_brain_report is not None
                else None
            ),
            "applied": bool(
                (task_spec_brain_report and task_spec_brain_report.applied)
                or (route_brain_report and route_brain_report.applied)
            ),
            "error": bool(
                (task_spec_brain_report and task_spec_brain_report.error)
                or (route_brain_report and route_brain_report.error)
            ),
        }

    set_span_input_output(input_data=state.task_kind, output_data=event_payload)
    set_span_status_from_outcome("success")

    response: dict[str, Any] = {
        "current_step": "generate_task_spec_and_route",
        "task_spec": task_spec.model_dump(),
        "route": route.model_dump(),
        "task_plan": task_plan.model_dump() if task_plan is not None else None,
        "progress_updates": _progress_update(state, progress_message),
        **_task_spec_and_route_timeline(state, event_payload, task_plan),
    }

    _apply_response_policy_and_clarification(state, response, task_spec, policy_violations)
    return response


def _task_spec_and_route_timeline(
    state: OrchestratorState,
    event_payload: dict[str, Any],
    task_plan: TaskPlan | None,
) -> dict[str, Any]:
    timeline = [
        (
            TimelineEventType.TASK_SPEC_AND_ROUTE_GENERATED,
            "TaskSpec and route generated for worker dispatch.",
            event_payload,
        )
    ]
    if task_plan is not None and state.task_plan is None:
        timeline.append(
            (
                TimelineEventType.TASK_PLANNED,
                "Model proposed a validated execution plan.",
                {"planning": "generated", **task_plan.model_dump(mode="json")},
            )
        )
    return _timeline_events(state, *timeline)


def _record_unified_attempted_telemetry(
    task_spec_brain_report: TaskSpecBrainMergeReport | None,
    route_brain_report: RouteBrainMergeReport | None,
) -> None:
    task_applied = bool(task_spec_brain_report and task_spec_brain_report.applied)
    route_applied = bool(route_brain_report and route_brain_report.applied)
    has_error = bool(
        (task_spec_brain_report and task_spec_brain_report.error)
        or (route_brain_report and route_brain_report.error)
    )
    if has_error:
        fallback_reason = "full_fallback_error"
    elif task_applied and route_applied:
        fallback_reason = "brain_applied"
    elif task_applied and not route_applied:
        fallback_reason = "route_only_clamped"
    elif not task_applied and route_applied:
        fallback_reason = "task_spec_only_clamped"
    else:
        fallback_reason = "full_fallback_clamped"
    set_current_span_attribute("code_agent.fallback.used", fallback_reason != "brain_applied")
    set_current_span_attribute("code_agent.fallback.from", "unified_brain")
    set_current_span_attribute("code_agent.fallback.to", "deterministic_clamps")
    set_current_span_attribute("code_agent.fallback.reason_code", fallback_reason)


def _apply_response_policy_and_clarification(
    state: OrchestratorState,
    response: dict[str, Any],
    task_spec: TaskSpec,
    policy_violations: list[str],
) -> None:
    if policy_violations:
        response["errors"] = [
            *state.errors,
            *(f"task_spec_policy:{violation}" for violation in policy_violations),
        ]
        response["result"] = WorkerResult(
            status="error",
            summary=(
                "Task generation halted due to safety policy violations: "
                f"{', '.join(policy_violations)}"
            ),
            failure_kind="unknown",
            commands_run=[],
            files_changed=[],
            test_results=[],
            artifacts=[],
            next_action_hint="halt_policy_violation",
        )
    elif task_spec.requires_clarification:
        clarification_questions = [
            question.strip()
            for question in task_spec.clarification_questions
            if isinstance(question, str) and question.strip()
        ]
        clarification_summary = "Task paused pending clarification before worker dispatch."
        if clarification_questions:
            clarification_summary = (
                f"{clarification_summary} Clarification needed: {' '.join(clarification_questions)}"
            )
        response["errors"] = [*state.errors, "blocked_on_clarification"]
        response["result"] = WorkerResult(
            status="failure",
            summary=clarification_summary,
            failure_kind="unknown",
            commands_run=[],
            files_changed=[],
            test_results=[],
            artifacts=[],
            next_action_hint="await_manual_follow_up",
        )


def _handle_missing_unified_method(
    state: OrchestratorState, task_spec: TaskSpec, route: RouteDecision, provider_name: str
) -> dict[str, Any]:
    task_spec_brain_report = TaskSpecBrainMergeReport(
        enabled=True,
        provider=provider_name,
        error=(
            "RuntimeError: orchestrator_brain_missing_unified_method: suggest_task_spec_and_route"
        ),
    )
    route_brain_report = RouteBrainMergeReport(
        enabled=True,
        provider=provider_name,
        error=(
            "RuntimeError: orchestrator_brain_missing_unified_method: suggest_task_spec_and_route"
        ),
    )
    failure_event_payload = {
        "task_spec": task_spec.model_dump(mode="json"),
        "route": route.model_dump(mode="json"),
        "policy_violations": [],
        "brain": {
            "task_spec": task_spec_brain_report.model_dump(mode="json"),
            "route": route_brain_report.model_dump(mode="json"),
            "applied": False,
            "error": True,
        },
        "error_reason_code": "brain_unified_method_missing",
    }
    set_span_input_output(
        input_data=state.task_kind,
        output_data=failure_event_payload,
    )
    set_span_status_from_outcome("failure")
    return {
        "current_step": "generate_task_spec_and_route",
        "task_spec": task_spec.model_dump(),
        "route": route.model_dump(),
        "errors": [*state.errors, "brain_unified_method_missing"],
        "result": WorkerResult(
            status="error",
            summary=(
                "Orchestrator brain is enabled but does not implement suggest_task_spec_and_route."
            ),
            failure_kind="unknown",
            commands_run=[],
            files_changed=[],
            test_results=[],
            artifacts=[],
            next_action_hint="update_orchestrator_brain_provider",
        ),
        "progress_updates": _progress_update(
            state, "task generation failed: unified brain method missing"
        ),
        **_timeline_event(
            state,
            TimelineEventType.TASK_SPEC_AND_ROUTE_GENERATED,
            message=("TaskSpec and route generation failed: unified brain method missing."),
            payload=failure_event_payload,
        ),
    }


async def _execute_unified_brain_method(
    state: OrchestratorState,
    task_spec: TaskSpec,
    route: RouteDecision,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
    unified_method: Callable[..., Awaitable[Any]],
    provider_name: str,
    primary_worker: WorkerType | None = None,
) -> tuple[TaskSpec, RouteDecision, TaskSpecBrainMergeReport | None, RouteBrainMergeReport | None]:
    task_spec_brain_report: TaskSpecBrainMergeReport | None = None
    route_brain_report: RouteBrainMergeReport | None = None
    try:
        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.generate_task_spec_and_route.brain",
            attributes={"openinference.span.kind": SPAN_KIND_TOOL},
            task_id=state.task.task_id,
            session_id=state.session.session_id if state.session else None,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            suggestion = await unified_method(
                state=state,
                task_spec=task_spec,
                available_workers=available_workers,
                available_profiles=available_profiles,
            )
            set_span_input_output(
                input_data=task_spec.model_dump(),
                output_data=suggestion.model_dump() if suggestion else None,
            )
    except (RuntimeError, AttributeError, TypeError, TimeoutError) as exc:
        logger.warning("Failed to execute unified brain method: %s", exc, exc_info=True)
        detail = str(exc).strip()
        task_spec_brain_report = TaskSpecBrainMergeReport(
            enabled=True,
            provider=provider_name,
            error=(f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__),
            execution_plan_error="timeout" if isinstance(exc, TimeoutError) else "planner_error",
        )
        route_brain_report = RouteBrainMergeReport(
            enabled=True,
            provider=provider_name,
            error=(f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__),
        )
    else:
        task_spec, route, task_spec_brain_report, route_brain_report = (
            _apply_unified_brain_suggestion(
                state=state,
                suggestion=suggestion,
                task_spec=task_spec,
                route=route,
                available_workers=available_workers,
                available_profiles=available_profiles,
                provider_name=provider_name,
                primary_worker=primary_worker,
            )
        )

    if route_brain_report is not None:
        route_brain_report = _record_route_brain_final_choice(route_brain_report, route)
    return task_spec, route, task_spec_brain_report, route_brain_report


def _apply_unified_brain_suggestion(
    state: OrchestratorState,
    suggestion: Any,
    task_spec: TaskSpec,
    route: RouteDecision,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
    provider_name: str,
    primary_worker: WorkerType | None = None,
) -> tuple[TaskSpec, RouteDecision, TaskSpecBrainMergeReport, RouteBrainMergeReport]:
    if suggestion is None:
        task_spec_brain_report = TaskSpecBrainMergeReport(
            enabled=True,
            provider=provider_name,
        )
        route_brain_report = RouteBrainMergeReport(
            enabled=True,
            provider=provider_name,
        )
        return task_spec, route, task_spec_brain_report, route_brain_report

    task_spec_suggestion = TaskSpecBrainSuggestion(
        assumptions=suggestion.assumptions,
        acceptance_criteria=suggestion.acceptance_criteria,
        non_goals=suggestion.non_goals,
        clarification_questions=suggestion.clarification_questions,
        verification_commands=suggestion.verification_commands,
        suggested_risk_level=suggestion.suggested_risk_level,
        suggested_task_type=suggestion.suggested_task_type,
        suggested_delivery_mode=suggestion.suggested_delivery_mode,
        suggested_delivery_branch=getattr(suggestion, "suggested_delivery_branch", None),
        suggested_pr_title=getattr(suggestion, "suggested_pr_title", None),
        suggested_pr_body=getattr(suggestion, "suggested_pr_body", None),
        rationale=suggestion.rationale,
    )
    task_spec, task_spec_brain_report = apply_task_spec_brain_suggestion(
        task_spec=task_spec,
        suggestion=task_spec_suggestion,
        provider=provider_name,
    )
    task_spec_brain_report.execution_plan = getattr(suggestion, "execution_plan", None)
    task_spec_brain_report.execution_plan_error = getattr(suggestion, "plan_fallback_reason", None)
    state_for_route = state.model_copy(update={"task_spec": task_spec})
    if primary_worker is not None:
        route = _compute_primary_worker_route(
            state_for_route, primary_worker, available_workers, available_profiles
        )
        route_brain_report = RouteBrainMergeReport(
            provider=provider_name,
            suggested_worker=suggestion.suggested_worker,
            suggested_profile=suggestion.suggested_profile,
        )
        return task_spec, route, task_spec_brain_report, route_brain_report

    routable_profiles = (
        _routable_execution_profiles(state_for_route, available_profiles, available_workers)
        if available_profiles
        else {}
    )
    route_suggestion = RouteBrainSuggestion(
        suggested_worker=suggestion.suggested_worker,
        suggested_profile=suggestion.suggested_profile,
        suggested_retry_strategy=suggestion.suggested_retry_strategy,
        rationale=suggestion.rationale,
    )
    brain_route, route_brain_report = _apply_brain_route_suggestion(
        state=state_for_route,
        suggestion=route_suggestion,
        provider=provider_name,
        available_workers=available_workers,
        available_profiles=available_profiles,
        routable_profiles=routable_profiles,
    )
    if brain_route is not None:
        route = brain_route

    return task_spec, route, task_spec_brain_report, route_brain_report


def decompose_task(state_input: OrchestratorState) -> dict[str, Any]:
    """Build a validated node DAG while preserving monolithic fallback behavior."""
    state = _ensure_state(state_input)
    if state.decomposed_plan is not None and state.decomposed_plan.status == "decomposed":
        return {
            "current_step": "decompose_task",
            "decomposed_plan": state.decomposed_plan.model_dump(mode="json"),
        }
    budget_spec = resolve_budget_spec(state.task.budget, constraints=state.task.constraints)
    decomposition = decompose_task_plan(
        state.task_plan, state.task_spec, max_node_attempts=budget_spec.node.max_node_attempts
    )
    if decomposition.status == "decomposed":
        message = f"task decomposed into {len(decomposition.nodes)} sequential nodes"
    elif decomposition.status == "fallback":
        message = f"task decomposition fell back to monolithic execution: {decomposition.reason}"
        logger.warning(
            "Task decomposition fell back",
            extra={"task_id": state.task.task_id, "reason": decomposition.reason},
        )
    else:
        message = "task decomposition not required"
    response: dict[str, Any] = {
        "current_step": "decompose_task",
        "decomposed_plan": decomposition.model_dump(),
    }
    if decomposition.status != "not_required":
        response["progress_updates"] = _progress_update(state, message)
        response.update(
            _timeline_event(
                state,
                TimelineEventType.TASK_PLANNED,
                message=message,
                payload={"decomposition": decomposition.model_dump(mode="json")},
            )
        )
    return response


def build_decompose_task_node(
    session_factory: Callable[[], Session] | None,
) -> Callable[[OrchestratorState], dict[str, Any]]:
    """Persist a newly-generated DAG before its first node can execute."""

    def node(state_input: OrchestratorState) -> dict[str, Any]:
        response = decompose_task(state_input)
        state = _ensure_state(state_input)
        decomposition = response.get("decomposed_plan")
        if (
            session_factory
            and state.task.task_id
            and isinstance(decomposition, dict)
            and decomposition.get("status") == "decomposed"
        ):
            with session_scope(cast(sessionmaker[Session], session_factory)) as session:
                plan_repo = ExecutionPlanRepository(session)
                plan = plan_repo.get_by_task_id(state.task.task_id)
                if plan is None:
                    plan = plan_repo.create(task_id=state.task.task_id)
                existing = {plan_node.node_id for plan_node in plan.nodes}
                for sequence_number, item in enumerate(decomposition.get("nodes") or []):
                    if not isinstance(item, dict) or not item.get("node_id"):
                        continue
                    node_id = item["node_id"]
                    if node_id in existing:
                        continue
                    existing.add(node_id)
                    task_spec = item.get("task_spec")
                    task_spec = task_spec if isinstance(task_spec, dict) else {}
                    acceptance_criteria = task_spec.get("acceptance_criteria")
                    plan_repo.add_node(
                        plan_id=plan.id,
                        node_id=item["node_id"],
                        goal=item.get("title") or item["node_id"],
                        sequence_number=sequence_number,
                        depends_on=item.get("depends_on") or [],
                        task_spec=task_spec,
                        node_kind=item.get("node_kind"),
                        aggregation_role=item.get("aggregation_role") or "mutation",
                        execution_mode=item.get("execution_mode") or "mutable",
                        parallel_safe=bool(item.get("parallel_safe")),
                        acceptance_criteria="; ".join(
                            str(criterion)
                            for criterion in (
                                acceptance_criteria if isinstance(acceptance_criteria, list) else []
                            )
                        ),
                    )
        return response

    return node


def load_memory(state_input: OrchestratorState) -> dict[str, Any]:
    """Preserve the current memory context for the skeleton graph."""
    state = _ensure_state(state_input)
    search_query = _memory_search_query(state)
    payload = _memory_loaded_payload(
        memory=state.memory,
        search_query=search_query,
        search_limit=0,
    )
    with start_optional_span(
        tracer_name="orchestrator.graph",
        span_name="orchestrator.node.load_memory",
        attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
        task_id=state.task.task_id,
        session_id=state.session.session_id if state.session else None,
        attempt=state.attempt_count,
        task_kind=state.task_kind,
        route_reason=state.route.route_reason if state.route else None,
        verification_summary=state.verification.summary if state.verification else None,
    ):
        set_span_input_output(
            input_data={
                "source": "state",
                "search_query": search_query,
                "search_limit": 0,
                "repo_url": state.task.repo_url,
                "session_id": state.session.session_id if state.session else None,
            },
            output_data=payload,
        )
        set_span_status_from_outcome("success")
    return {
        "current_step": "load_memory",
        "memory": state.memory.model_dump(mode="json"),
        "progress_updates": _progress_update(state, "memory context loaded"),
        **_timeline_event(
            state,
            TimelineEventType.MEMORY_LOADED,
            message=(
                f"Loaded {len(state.memory.personal)} personal and "
                f"{len(state.memory.project)} project memory entries."
            ),
            payload=payload,
        ),
    }


def _memory_entry_from_row(row: Any) -> MemoryEntry:
    """Map a persisted memory row into the orchestrator memory context."""
    return MemoryEntry(
        memory_key=row.memory_key,
        value=dict(row.value or {}),
        source=row.source,
        confidence=row.confidence,
        scope=row.scope,
        last_verified_at=row.last_verified_at,
        requires_verification=row.requires_verification,
    )


def _session_state_payload(row: Any | None) -> dict[str, Any]:
    """Map compact session state to the worker-visible memory context."""
    if row is None:
        return {}
    return {
        "active_goal": row.active_goal,
        "decisions_made": dict(row.decisions_made or {}),
        "identified_risks": dict(row.identified_risks or {}),
        "files_touched": list(row.files_touched or []),
    }


def _memory_search_query(state: OrchestratorState) -> str:
    goal = state.task_spec.goal if state.task_spec is not None else None
    return (goal or state.task.task_text or "").strip()


def _search_memory_entries(
    *,
    repo: PersonalMemoryRepository | ProjectMemoryRepository,
    query_kwargs: dict[str, Any],
) -> list[MemoryEntry]:
    return [_memory_entry_from_row(result.memory) for result in repo.search(**query_kwargs)]


def _memory_loaded_payload(
    *,
    memory: MemoryContext,
    search_query: str,
    search_limit: int,
) -> dict[str, Any]:
    payload = {
        "retrieval_mode": "full_text",
        "search_query": search_query[:200],
        "search_limit": search_limit,
        "personal_count": len(memory.personal),
        "project_count": len(memory.project),
        "observations_count": len(memory.observations),
        "session_loaded": bool(memory.session),
        "personal_keys": [entry.memory_key for entry in memory.personal],
        "project_keys": [entry.memory_key for entry in memory.project],
        "observation_ids": [entry.id for entry in memory.observations],
    }
    try:
        from memory.repository_profile import profile_counts, profile_source_keys

        payload.update(
            {
                "repository_profile_counts": profile_counts(memory.repository_profile),
                "repository_profile_source_keys": profile_source_keys(memory.repository_profile),
            }
        )
    except Exception:
        logger.warning("Failed to serialize repository memory profile diagnostics.", exc_info=True)
    if memory.gate_diagnostics:
        diag = memory.gate_diagnostics
        accepted_p = diag.get("accepted_personal", [])
        accepted_proj = diag.get("accepted_project", [])
        suppressed_p = diag.get("suppressed_personal", [])
        suppressed_proj = diag.get("suppressed_project", [])

        accepted_keys = [e.get("memory_key") for e in accepted_p] + [
            e.get("memory_key") for e in accepted_proj
        ]
        suppressed_keys = [e.get("memory_key") for e in suppressed_p] + [
            e.get("memory_key") for e in suppressed_proj
        ]

        payload.update(
            {
                "loaded_count": len(accepted_keys) + len(suppressed_keys),
                "accepted_count": len(accepted_keys),
                "suppressed_count": len(suppressed_keys),
                "reason_counts": diag.get("reason_counts", {}),
                "accepted_keys": accepted_keys,
                "suppressed_keys": suppressed_keys,
                "suppressed_details": suppressed_p + suppressed_proj,
                "accepted_details": [
                    {
                        "category": category,
                        "memory_key": entry.get("memory_key"),
                        "source": entry.get("source"),
                        "confidence": entry.get("confidence"),
                        "scope": entry.get("scope"),
                        "last_verified_at": entry.get("last_verified_at"),
                        "requires_verification": entry.get("requires_verification"),
                        "gate_status": entry.get("gate_status"),
                        "reason_codes": entry.get("gate_reason_codes", []),
                    }
                    for category, entries in (
                        ("personal", accepted_p),
                        ("project", accepted_proj),
                    )
                    for entry in entries
                ],
            }
        )
    return payload


def _apply_read_side_gate(memory: MemoryContext) -> MemoryContext:
    """Apply read-side memory gate (cross-scope deduplication and conflict resolution)."""
    try:
        from memory.read_side_gate import ReadSideMemoryGateService

        result = ReadSideMemoryGateService.process(
            personal=memory.personal,
            project=memory.project,
        )
        memory.personal = result.accepted_personal
        memory.project = result.accepted_project
        memory.gate_diagnostics = result.model_dump(mode="json")
        try:
            from memory.repository_profile import shape_repository_memory_profile

            memory.repository_profile = shape_repository_memory_profile(memory.project)
        except Exception:
            logger.warning(
                "Failed to shape repository memory profile; retaining raw project memories.",
                exc_info=True,
                extra={"project_memory_keys": [entry.memory_key for entry in memory.project]},
            )
            memory.repository_profile = None
    except Exception:
        logger.warning(
            "Failed to run read-side memory gate; using input memories as-is.",
            exc_info=True,
        )
    return memory


def _fetch_memory_context(
    session_factory: Callable[[], Session],
    user_id: str | None,
    session_id: str | None,
    repo_url: str | None,
    search_query: str,
    search_limit: int,
) -> MemoryContext:
    db_session: Session | None = None
    try:
        db_session = session_factory()
        memory = MemoryContext()
        memory.personal = _search_memory_entries(
            repo=PersonalMemoryRepository(db_session),
            query_kwargs={
                "query": search_query,
                "limit": search_limit,
            },
        )
        if repo_url:
            memory.project = _search_memory_entries(
                repo=ProjectMemoryRepository(db_session),
                query_kwargs={
                    "repo_url": repo_url,
                    "query": search_query,
                    "limit": search_limit,
                },
            )
        if session_id:
            session_state = SessionStateRepository(db_session).get(session_id)
            memory.session = _session_state_payload(session_state)

        try:
            from memory.observation import ObservationContextService

            memory.observations = ObservationContextService.load_recent_context_entries(
                session=db_session,
                repo_url=repo_url,
                session_id=session_id,
                task_id=None,
            )
        except Exception:
            logger.warning(
                "Failed to load recent observations context; continuing without observations.",
                exc_info=True,
                extra={
                    "session_id": session_id,
                    "repo_url": repo_url,
                },
            )

        return _apply_read_side_gate(memory)
    except Exception:
        logger.warning(
            "Failed to load memory context; continuing with empty memory.",
            exc_info=True,
            extra={
                "session_id": session_id,
                "user_id": user_id,
                "repo_url": repo_url,
            },
        )
        return MemoryContext()
    finally:
        if db_session is not None:
            db_session.close()


def build_load_memory_node(
    session_factory: Callable[[], Session],
    *,
    search_limit: int = 20,
) -> Callable[[OrchestratorState], dict[str, Any]]:
    """Build a DB-backed memory-loading node."""

    def load_memory_node(state_input: OrchestratorState) -> dict[str, Any]:
        state = _ensure_state(state_input)
        user_id = state.session.user_id if state.session is not None else None
        session_id = state.session.session_id if state.session is not None else None
        repo_url = state.task.repo_url
        search_query = _memory_search_query(state)
        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.load_memory",
            attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
            task_id=state.task.task_id,
            session_id=session_id,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            memory = _fetch_memory_context(
                session_factory=session_factory,
                user_id=user_id,
                session_id=session_id,
                repo_url=repo_url,
                search_query=search_query,
                search_limit=search_limit,
            )
            payload = _memory_loaded_payload(
                memory=memory,
                search_query=search_query,
                search_limit=search_limit,
            )
            set_span_input_output(
                input_data={
                    "source": "database",
                    "search_query": search_query,
                    "search_limit": search_limit,
                    "repo_url": repo_url,
                    "session_id": session_id,
                    "user_id": user_id,
                },
                output_data=payload,
            )
            set_span_status_from_outcome("success")

        return {
            "current_step": "load_memory",
            "memory": memory.model_dump(mode="json"),
            "progress_updates": _progress_update(state, "memory context loaded"),
            **_timeline_event(
                state,
                TimelineEventType.MEMORY_LOADED,
                message=(
                    f"Loaded {len(memory.personal)} personal and "
                    f"{len(memory.project)} project memory entries."
                ),
                payload=payload,
            ),
        }

    return load_memory_node


def _route_by_preference(
    preferred: WorkerType,
    fallbacks: tuple[WorkerType, ...],
    reason: str,
    available_workers: frozenset[str],
) -> RouteDecision:
    """Pick the preferred worker when available, or the first available fallback.

    - preferred available  → reason (e.g. 'high_stakes_refactor')
    - fallback available   → 'preferred_unavailable'  (task runs on the fallback)
    - neither available    → 'runtime_unavailable'    (dispatch will fail explicitly)
    """
    if preferred in available_workers:
        return RouteDecision(
            chosen_worker=preferred,
            route_reason=reason,
            override_applied=False,
        )
    for fallback in fallbacks:
        if fallback in available_workers:
            return RouteDecision(
                chosen_worker=fallback,
                route_reason="preferred_unavailable",
                override_applied=False,
            )
    # Neither available - keep the preferred intent; dispatch will fail explicitly.
    return RouteDecision(
        chosen_worker=preferred,
        route_reason="runtime_unavailable",
        override_applied=False,
    )


def _get_previously_failed_workers(state: OrchestratorState) -> set[WorkerType]:
    """Scan timeline history to find workers that have already failed in this task (T-071)."""
    failed_workers: set[WorkerType] = set()
    attempts_dispatched: dict[int, WorkerType] = {}

    for event in state.timeline_events:
        if event.attempt_number is None:
            continue
        evt_type = (
            event.event_type.value if hasattr(event.event_type, "value") else event.event_type
        )
        if evt_type == "worker_dispatched":
            worker_type = (event.payload or {}).get("worker_type")
            if worker_type:
                attempts_dispatched[event.attempt_number] = cast(WorkerType, worker_type)
        elif evt_type in {
            "worker_failed",
            "worker_error",
        }:
            failed_worker = attempts_dispatched.get(event.attempt_number)
            if failed_worker:
                failed_workers.add(failed_worker)
        elif evt_type == "worker_completed":
            status = (event.payload or {}).get("status")
            if status != "success":
                failed_worker = attempts_dispatched.get(event.attempt_number)
                if failed_worker:
                    failed_workers.add(failed_worker)
        elif evt_type == "verification_completed":
            status = (event.payload or {}).get("status")
            if status == "failed":
                failed_worker = attempts_dispatched.get(event.attempt_number)
                if failed_worker:
                    failed_workers.add(failed_worker)

    return failed_workers


def _try_escalation_alternates(
    alternates: tuple[WorkerType, ...],
    available_workers: frozenset[str],
    previously_failed: frozenset[str],
    prior_worker: WorkerType,
    escalation_reason: str,
) -> RouteDecision:
    for alternate in alternates:
        if alternate not in available_workers or alternate in previously_failed:
            continue
        logger.info(
            "Routing to untried alternate worker due to prior failure",
            extra={
                "prior_worker": prior_worker,
                "alternate_worker": alternate,
                "reason": escalation_reason,
                "previously_failed": sorted(list(previously_failed)),
            },
        )
        return RouteDecision(
            chosen_worker=alternate,
            route_reason=escalation_reason,
            override_applied=False,
        )

    for alternate in alternates:
        if alternate not in available_workers:
            continue
        logger.info(
            "Routing to previously-tried alternate worker as all candidates have failed",
            extra={
                "prior_worker": prior_worker,
                "alternate_worker": alternate,
                "reason": escalation_reason,
            },
        )
        return RouteDecision(
            chosen_worker=alternate,
            route_reason=escalation_reason,
            override_applied=False,
        )

    desired_alternate = alternates[0]
    logger.warning(
        "Escalation requires alternate worker but it is unavailable; failing explicitly",
        extra={"prior_worker": prior_worker, "alternate_worker": desired_alternate},
    )
    return RouteDecision(
        chosen_worker=desired_alternate,
        route_reason="runtime_unavailable",
        override_applied=False,
    )


def _compute_route_escalation(
    state: OrchestratorState,
    available_workers: frozenset[str],
) -> RouteDecision | None:
    if state.attempt_count == 0 or state.dispatch.worker_type is None:
        return None
    if state.result is not None and getattr(state.result, "execution_not_started", False):
        return None

    prior_worker: WorkerType = state.dispatch.worker_type
    escalation_reason: str | None = None
    if state.verification is not None and state.verification.status == "failed":
        verification_failure_kind = state.verification.failure_kind or "unknown"
        escalation_reason = (
            "verifier_failed_previous_run"
            if verification_failure_kind in _VERIFICATION_FAILURE_REROUTE_KINDS
            else None
        )
    if escalation_reason is None and state.result is not None and state.result.status != "success":
        failure_kind = state.result.failure_kind or "unknown"
        escalation_reason = (
            "previous_worker_failed" if failure_kind in _WORKER_FAILURE_REROUTE_KINDS else None
        )

    if escalation_reason is not None:
        previously_failed = _get_previously_failed_workers(state)
        alternates = tuple(worker for worker in SUPPORTED_WORKER_TYPES if worker != prior_worker)
        return _try_escalation_alternates(
            alternates,
            available_workers,
            frozenset(previously_failed),
            prior_worker,
            escalation_reason,
        )

    if state.result is not None and state.result.status != "success":
        failure_kind = state.result.failure_kind or "unknown"
        if failure_kind in _WORKER_FAILURE_RETRY_SAME_WORKER_KINDS:
            if prior_worker in available_workers:
                return RouteDecision(
                    chosen_worker=prior_worker,
                    route_reason="environment_retry_same_worker",
                    override_applied=False,
                )
            logger.warning(
                "Environment retry requires same worker but it is unavailable",
                extra={"prior_worker": prior_worker},
            )
            return RouteDecision(
                chosen_worker=prior_worker,
                route_reason="runtime_unavailable",
                override_applied=False,
            )

    return None


def _compute_route_budget_and_shape(
    state: OrchestratorState,
    available_workers: frozenset[str],
) -> RouteDecision:
    # T-071: heuristic 2 — explicit budget preference.
    budget = state.task.budget
    task_text = state.normalized_task_text or state.task.task_text
    constraints = state.task.constraints
    if (
        budget.get("prefer_high_quality")
        or constraints.get("prefer_high_quality")
        or contains_marker(task_text, HIGH_QUALITY_REQUEST_MARKERS)
    ):
        return _route_by_preference(
            GEMINI_WORKER,
            (OPENROUTER_WORKER, CODEX_WORKER),
            "budget_preference",
            available_workers,
        )
    if (
        budget.get("prefer_low_cost")
        or constraints.get("prefer_low_cost")
        or contains_marker(task_text, LOW_COST_REQUEST_MARKERS)
    ):
        return _route_by_preference(
            CODEX_WORKER,
            (OPENROUTER_WORKER, GEMINI_WORKER),
            "budget_preference",
            available_workers,
        )

    # T-071: heuristic 3 — task shape.
    task_kind = state.task_kind
    if task_kind == "architecture":
        return _route_by_preference(
            GEMINI_WORKER,
            (OPENROUTER_WORKER, CODEX_WORKER),
            "high_stakes_refactor",
            available_workers,
        )
    if task_kind == "ambiguous":
        return _route_by_preference(
            GEMINI_WORKER,
            (OPENROUTER_WORKER, CODEX_WORKER),
            "ambiguous_task",
            available_workers,
        )
    if _task_complexity_reason(state) == "multi_file_task":
        return _route_by_preference(
            GEMINI_WORKER,
            (OPENROUTER_WORKER, CODEX_WORKER),
            "high_stakes_refactor",
            available_workers,
        )
    return _route_by_preference(
        CODEX_WORKER,
        (OPENROUTER_WORKER, GEMINI_WORKER),
        "cheap_mechanical_change",
        available_workers,
    )


def _compute_legacy_route_decision(
    state: OrchestratorState,
    available_workers: frozenset[str],
) -> RouteDecision:
    """Apply T-071 routing heuristics and T-072 manual override in priority order."""

    # T-072: manual override — honor when the requested runtime is available;
    # fail explicitly otherwise so state never silently claims a worker that isn't present.
    if state.task.worker_override is not None:
        worker_override = state.task.worker_override
        if worker_override in available_workers:
            return RouteDecision(
                chosen_worker=worker_override,
                route_reason="manual_override",
                override_applied=True,
            )
        logger.warning(
            "Manual override requested unavailable worker; routing will fail at dispatch",
            extra={"worker": worker_override, "available": sorted(available_workers)},
        )
        return RouteDecision(
            chosen_worker=worker_override,
            route_reason="runtime_unavailable",
            override_applied=True,
        )

    # T-071: heuristic 1 — escalate to an alternate worker after prior failure.
    escalation_route = _compute_route_escalation(state, available_workers)
    if escalation_route is not None:
        return escalation_route

    return _compute_route_budget_and_shape(state, available_workers)


def _compute_profile_overrides(
    state: OrchestratorState,
    routable_profiles: Mapping[str, WorkerProfile],
    available_profiles: Mapping[str, WorkerProfile],
) -> RouteDecision | None:
    """Compute overrides for manual profiles or workers."""
    profile_override = state.task.worker_profile_override
    if isinstance(profile_override, str) and profile_override.strip():
        requested_profile = profile_override.strip()
        profile = routable_profiles.get(requested_profile)
        if profile is not None:
            return _route_for_profile(
                profile,
                reason="manual_profile_override",
                override_applied=True,
            )

        # Intent was a specific profile, but it is not routable.
        # Capture the worker type from available profiles if possible for better error reporting.
        chosen_worker: WorkerType | None = None
        known_profile = available_profiles.get(requested_profile)
        if known_profile is not None:
            # If the profile exists but is not in routable_profiles, it means it
            # was filtered out by constraints (e.g. read_only mismatch).
            if requested_profile not in routable_profiles:
                return RouteDecision(
                    chosen_worker=known_profile.worker_type,
                    chosen_profile=requested_profile,
                    runtime_mode=None,
                    route_reason="incompatible_profile",
                    override_applied=True,
                )
            chosen_worker = known_profile.worker_type
        else:
            # The requested profile is completely unknown, so we can't infer a worker type.
            chosen_worker = None

        return RouteDecision(
            chosen_worker=chosen_worker,
            chosen_profile=requested_profile,
            runtime_mode=None,
            route_reason="runtime_unavailable",
            override_applied=True,
        )

    worker_override = state.task.worker_override
    if worker_override is not None:
        profile_name = _select_default_profile_for_worker(routable_profiles, worker_override)
        if profile_name is not None:
            return _route_for_profile(
                routable_profiles[profile_name],
                reason="manual_override",
                override_applied=True,
            )
        return RouteDecision(
            chosen_worker=worker_override,
            route_reason="runtime_unavailable",
            override_applied=True,
        )
    return None


def _compute_profile_route_decision(
    state: OrchestratorState,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile],
) -> RouteDecision:
    """Compute routing through configured worker profiles."""
    routable_profiles = _routable_execution_profiles(state, available_profiles, available_workers)

    override_decision = _compute_profile_overrides(state, routable_profiles, available_profiles)
    if override_decision is not None:
        return override_decision

    profiled_workers = frozenset({p.worker_type for p in routable_profiles.values()})

    # Prior failure escalation takes precedence over metrics and heuristics.
    escalation_route = _compute_route_escalation(state, profiled_workers)
    if escalation_route is not None:
        return _route_from_worker_choice(escalation_route, routable_profiles)

    # Explicit budget/cost preferences supersede dynamic performance routing.
    budget = state.task.budget
    constraints = state.task.constraints
    task_text = state.normalized_task_text or state.task.task_text
    has_budget_preference = (
        budget.get("prefer_high_quality")
        or constraints.get("prefer_high_quality")
        or contains_marker(task_text, HIGH_QUALITY_REQUEST_MARKERS)
        or budget.get("prefer_low_cost")
        or constraints.get("prefer_low_cost")
        or contains_marker(task_text, LOW_COST_REQUEST_MARKERS)
    )

    if not has_budget_preference:
        policy = PerformanceRoutingPolicy()
        task_type = state.task_spec.task_type if state.task_spec is not None else None
        route_choice = policy.choose_profile(task_type, routable_profiles)
        if route_choice is not None:
            return route_choice

    worker_route = _compute_legacy_route_decision(state, profiled_workers)
    return _route_from_worker_choice(worker_route, routable_profiles)


def _compute_route_decision(
    state: OrchestratorState,
    available_workers: frozenset[str],
    *,
    available_profiles: Mapping[str, WorkerProfile] | None = None,
    primary_worker: WorkerType | None = None,
) -> RouteDecision:
    """Compute routing with profile-aware selection when profiles are configured."""
    if primary_worker is not None and _should_attempt_brain_route(state):
        return _compute_primary_worker_route(
            state, primary_worker, available_workers, available_profiles
        )
    if not available_profiles:
        return _compute_legacy_route_decision(state, available_workers)
    return _compute_profile_route_decision(state, available_workers, available_profiles)


def _compute_primary_worker_route(
    state: OrchestratorState,
    primary_worker: WorkerType,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
) -> RouteDecision:
    if primary_worker in available_workers:
        routable_profiles = (
            _routable_execution_profiles(state, available_profiles, available_workers)
            if available_profiles
            else {}
        )
        route = _route_for_worker(
            worker_type=primary_worker,
            reason="configured_primary_worker",
            available_profiles=available_profiles,
            routable_profiles=routable_profiles,
        )
        if route is not None:
            return route
    return RouteDecision(chosen_worker=primary_worker, route_reason="runtime_unavailable")


def _should_attempt_brain_route(state: OrchestratorState) -> bool:
    """Return whether the brain route path can run for this state."""
    if state.task.worker_override is not None:
        return False
    if (
        isinstance(state.task.worker_profile_override, str)
        and state.task.worker_profile_override.strip()
    ):
        return False
    return True


def _record_route_brain_final_choice(
    report: RouteBrainMergeReport,
    route: RouteDecision,
) -> RouteBrainMergeReport:
    """Attach final route metadata to a brain merge report."""
    return report.model_copy(
        update={
            "final_chosen_worker": route.chosen_worker,
            "final_chosen_profile": route.chosen_profile,
            "final_runtime_mode": route.runtime_mode,
            "final_route_reason": route.route_reason,
        }
    )


def _route_for_worker(
    *,
    worker_type: WorkerType,
    reason: str,
    available_profiles: Mapping[str, WorkerProfile] | None,
    routable_profiles: Mapping[str, WorkerProfile],
) -> RouteDecision | None:
    """Build a route decision for a worker, attaching default profile metadata when available."""
    if available_profiles:
        profile_name = _select_default_profile_for_worker(routable_profiles, worker_type)
        if profile_name is None:
            return None
        return _route_for_profile(
            routable_profiles[profile_name],
            reason=reason,
            override_applied=False,
        )
    return RouteDecision(
        chosen_worker=worker_type,
        route_reason=reason,
        override_applied=False,
    )


def _resolve_brain_retry_context(state: OrchestratorState) -> tuple[WorkerType | None, str | None]:
    """Resolve deterministic retry context from prior verification or worker failures."""
    # T-090: Use timeline events as the high-fidelity source of truth for history
    prior_worker = state.dispatch.worker_type

    # Check timeline for the absolute last worker dispatched
    recent_dispatches = [
        e.payload.get("worker_type")
        for e in state.timeline_events
        if (e.event_type.value if hasattr(e.event_type, "value") else e.event_type)
        == "worker_dispatched"
        and e.payload
        and "worker_type" in e.payload
    ]
    if recent_dispatches:
        # The last event in the list is the most recent dispatch
        prior_worker = cast(WorkerType, recent_dispatches[-1])

    if state.attempt_count <= 0 or prior_worker is None:
        return None, None
    if state.result is not None and getattr(state.result, "execution_not_started", False):
        return prior_worker, None
    if state.verification is not None and state.verification.status == "failed":
        verification_failure_kind = state.verification.failure_kind or "unknown"
        if verification_failure_kind in _VERIFICATION_FAILURE_REROUTE_KINDS:
            logger.info(
                "Orchestrator resolved retry context: escalate_to_alternate (verification failure)",
                extra={"failure_kind": verification_failure_kind, "prior_worker": prior_worker},
            )
            return prior_worker, "escalate_to_alternate"
    if state.result is not None and state.result.status != "success":
        failure_kind = state.result.failure_kind or "unknown"
        if failure_kind in _WORKER_FAILURE_REROUTE_KINDS:
            logger.info(
                "Orchestrator resolved retry context: escalate_to_alternate (worker failure)",
                extra={"failure_kind": failure_kind, "prior_worker": prior_worker},
            )
            return prior_worker, "escalate_to_alternate"
        if failure_kind in _WORKER_FAILURE_RETRY_SAME_WORKER_KINDS:
            logger.info(
                "Orchestrator resolved retry context: retry_same_worker",
                extra={"failure_kind": failure_kind, "prior_worker": prior_worker},
            )
            return prior_worker, "retry_same_worker"
    return prior_worker, None


def _apply_brain_retry_strategy(
    *,
    suggestion: RouteBrainSuggestion,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
    routable_profiles: Mapping[str, WorkerProfile],
    prior_worker: WorkerType | None,
    allowed_strategy: str | None,
) -> tuple[RouteDecision | None, list[str]]:
    """Apply advisory brain retry strategy while preserving deterministic retry policy clamps."""
    ignored_fields: list[str] = []
    retry_strategy = suggestion.suggested_retry_strategy
    if retry_strategy is None:
        return None, ignored_fields

    if prior_worker is None or allowed_strategy is None or retry_strategy != allowed_strategy:
        ignored_fields.append("suggested_retry_strategy")
        return None, ignored_fields

    if retry_strategy == "retry_same_worker":
        if prior_worker not in available_workers:
            ignored_fields.append("suggested_retry_strategy")
            return None, ignored_fields
        route = _route_for_worker(
            worker_type=prior_worker,
            reason="brain_retry_same_worker",
            available_profiles=available_profiles,
            routable_profiles=routable_profiles,
        )
        if route is None:
            ignored_fields.append("suggested_retry_strategy")
        else:
            if suggestion.suggested_worker and suggestion.suggested_worker != prior_worker:
                ignored_fields.append("suggested_worker")
        return route, ignored_fields

    # escalate_to_alternate path with deterministic alternate fallback ordering.
    if retry_strategy != "escalate_to_alternate":
        logger.warning(
            "Brain suggested an unhandled retry strategy; ignoring and falling back to policy",
            extra={"retry_strategy": retry_strategy},
        )
        ignored_fields.append("suggested_retry_strategy")
        return None, ignored_fields
    candidate_workers: list[WorkerType] = []
    if suggestion.suggested_worker is not None:
        if suggestion.suggested_worker != prior_worker:
            candidate_workers.append(suggestion.suggested_worker)
        else:
            ignored_fields.append("suggested_worker")
    candidate_workers.extend(worker for worker in SUPPORTED_WORKER_TYPES if worker != prior_worker)

    for candidate in dict.fromkeys(candidate_workers):
        if candidate not in available_workers:
            continue
        route = _route_for_worker(
            worker_type=candidate,
            reason="brain_retry_escalation",
            available_profiles=available_profiles,
            routable_profiles=routable_profiles,
        )
        if route is not None:
            if suggestion.suggested_worker and candidate != suggestion.suggested_worker:
                ignored_fields.append("suggested_worker")
            return route, ignored_fields

    ignored_fields.append("suggested_retry_strategy")
    return None, ignored_fields


def _apply_brain_route_suggestion(
    *,
    state: OrchestratorState,
    suggestion: RouteBrainSuggestion,
    provider: str | None,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
    routable_profiles: Mapping[str, WorkerProfile],
) -> tuple[RouteDecision | None, RouteBrainMergeReport]:
    """Clamp a brain route suggestion to deterministic availability and policy boundaries."""
    report = RouteBrainMergeReport(
        enabled=True,
        provider=provider,
        suggested_worker=suggestion.suggested_worker,
        suggested_profile=suggestion.suggested_profile,
        suggested_retry_strategy=suggestion.suggested_retry_strategy,
        rationale=suggestion.rationale,
    )
    ignored_fields: list[str] = []

    prior_worker, allowed_strategy = _resolve_brain_retry_context(state)
    retry_route, retry_ignored_fields = _apply_brain_retry_strategy(
        suggestion=suggestion,
        available_workers=available_workers,
        available_profiles=available_profiles,
        routable_profiles=routable_profiles,
        prior_worker=prior_worker,
        allowed_strategy=allowed_strategy,
    )
    ignored_fields.extend(retry_ignored_fields)
    if retry_route is not None:
        if suggestion.suggested_profile is not None:
            ignored_fields.append("suggested_profile")
        return retry_route, report.model_copy(
            update={
                "applied": True,
                "ignored_fields": _dedupe_preserving_order(ignored_fields),
            }
        )

    if suggestion.suggested_retry_strategy is not None and retry_route is None:
        if suggestion.suggested_worker is not None:
            ignored_fields.append("suggested_worker")
        if suggestion.suggested_profile is not None:
            ignored_fields.append("suggested_profile")
        return None, report.model_copy(
            update={
                "applied": False,
                "ignored_fields": _dedupe_preserving_order(ignored_fields),
            }
        )

    # Deterministic escalation safety check: if the policy requires escalation,
    # prevent the brain from suggesting the prior (failed) worker via profile or worker hints.
    disallowed_worker: WorkerType | None = (
        prior_worker if allowed_strategy == "escalate_to_alternate" else None
    )

    if suggestion.suggested_profile:
        profile_route, profile_ignored = _apply_brain_route_profile_suggestion(
            suggestion=suggestion,
            available_profiles=available_profiles,
            routable_profiles=routable_profiles,
            disallowed_worker=disallowed_worker,
        )
        ignored_fields.extend(profile_ignored)
        if profile_route is not None:
            return profile_route, report.model_copy(
                update={
                    "applied": True,
                    "ignored_fields": _dedupe_preserving_order(ignored_fields),
                }
            )

    worker_route, worker_ignored = _apply_brain_route_worker_suggestion(
        suggestion=suggestion,
        available_workers=available_workers,
        available_profiles=available_profiles,
        routable_profiles=routable_profiles,
        disallowed_worker=disallowed_worker,
    )
    ignored_fields.extend(worker_ignored)
    if worker_route is not None:
        return worker_route, report.model_copy(
            update={
                "applied": True,
                "ignored_fields": _dedupe_preserving_order(ignored_fields),
            }
        )

    return None, report.model_copy(
        update={"ignored_fields": _dedupe_preserving_order(ignored_fields)}
    )


def _apply_brain_route_profile_suggestion(
    suggestion: RouteBrainSuggestion,
    available_profiles: Mapping[str, WorkerProfile] | None,
    routable_profiles: Mapping[str, WorkerProfile],
    disallowed_worker: WorkerType | None,
) -> tuple[RouteDecision | None, list[str]]:
    ignored_fields: list[str] = []
    suggested_profile = suggestion.suggested_profile
    if not suggested_profile:
        return None, ignored_fields

    if not available_profiles:
        ignored_fields.append("suggested_profile")
        return None, ignored_fields

    profile = available_profiles.get(suggested_profile)
    if (
        profile is None
        or suggested_profile not in routable_profiles
        or (disallowed_worker and profile.worker_type == disallowed_worker)
    ):
        ignored_fields.append("suggested_profile")
        return None, ignored_fields

    if (
        suggestion.suggested_worker is not None
        and suggestion.suggested_worker != profile.worker_type
    ):
        ignored_fields.append("suggested_worker")
    route = _route_for_profile(
        profile,
        reason="brain_recommendation",
        override_applied=False,
    )
    return route, ignored_fields


def _apply_brain_route_worker_suggestion(
    suggestion: RouteBrainSuggestion,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
    routable_profiles: Mapping[str, WorkerProfile],
    disallowed_worker: WorkerType | None,
) -> tuple[RouteDecision | None, list[str]]:
    ignored_fields: list[str] = []
    suggested_worker = suggestion.suggested_worker
    if suggested_worker is None:
        return None, ignored_fields

    if suggested_worker not in available_workers or (
        disallowed_worker and suggested_worker == disallowed_worker
    ):
        ignored_fields.append("suggested_worker")
        return None, ignored_fields

    worker_route = _route_for_worker(
        worker_type=suggested_worker,
        reason="brain_recommendation",
        available_profiles=available_profiles,
        routable_profiles=routable_profiles,
    )
    if worker_route is None:
        ignored_fields.append("suggested_worker")
        return None, ignored_fields

    return worker_route, ignored_fields


async def _execute_route_brain_suggestion(
    state: OrchestratorState,
    orchestrator_brain: OrchestratorBrain,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
    routable_profiles: Mapping[str, WorkerProfile],
) -> tuple[RouteDecision | None, RouteBrainMergeReport | None]:
    provider_name = type(orchestrator_brain).__name__
    route: RouteDecision | None = None
    brain_report: RouteBrainMergeReport | None = None
    try:
        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.choose_worker.brain",
            attributes={"openinference.span.kind": SPAN_KIND_TOOL},
            task_id=state.task.task_id,
            session_id=state.session.session_id if state.session else None,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            suggestion = await orchestrator_brain.suggest_route(
                state=state,
                available_workers=available_workers,
                available_profiles=available_profiles,
            )
            set_span_input_output(
                input_data=state.task_spec.model_dump() if state.task_spec else None,
                output_data=suggestion.model_dump() if suggestion else None,
            )
    except Exception as exc:
        detail = str(exc).strip()
        brain_report = RouteBrainMergeReport(
            enabled=True,
            provider=provider_name,
            error=(f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__),
        )
    else:
        if suggestion is None:
            brain_report = RouteBrainMergeReport(
                enabled=True,
                provider=provider_name,
            )
        else:
            route, brain_report = _apply_brain_route_suggestion(
                state=state,
                suggestion=suggestion,
                provider=provider_name,
                available_workers=available_workers,
                available_profiles=available_profiles,
                routable_profiles=routable_profiles,
            )
    return route, brain_report


def _enforce_route_rotation(
    state: OrchestratorState,
    route: RouteDecision,
    available_workers: frozenset[str],
    available_profiles: Mapping[str, WorkerProfile] | None,
    routable_profiles: Mapping[str, WorkerProfile],
) -> RouteDecision:
    prior_worker, allowed_strategy = _resolve_brain_retry_context(state)
    if (
        allowed_strategy == "escalate_to_alternate"
        and route.chosen_worker == prior_worker
        and route.route_reason != "runtime_unavailable"
    ):
        alternates = [
            w for w in SUPPORTED_WORKER_TYPES if w != prior_worker and w in available_workers
        ]
        if alternates:
            new_worker = alternates[0]
            logger.info(
                "Enforcing worker rotation on timeout/failure override",
                extra={"prior_worker": prior_worker, "new_worker": new_worker},
            )
            enforced_route = _route_for_worker(
                worker_type=new_worker,
                reason="previous_worker_failed",
                available_profiles=available_profiles,
                routable_profiles=routable_profiles,
            )
            if enforced_route:
                return enforced_route
    return route


def build_choose_worker_node(
    available_workers: frozenset[str],
    *,
    available_profiles: Mapping[str, WorkerProfile] | None = None,
    orchestrator_brain: OrchestratorBrain | None = None,
) -> Callable[[OrchestratorState], Awaitable[dict[str, Any]]]:
    """Create the choose-worker node bound to the given set of available workers."""

    async def choose_worker_node(state_input: OrchestratorState) -> dict[str, Any]:
        state = _ensure_state(state_input)
        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.choose_worker",
            attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
            task_id=state.task.task_id,
            session_id=state.session.session_id if state.session else None,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            route: RouteDecision | None = None
            brain_report: RouteBrainMergeReport | None = None
            routable_profiles = (
                _routable_execution_profiles(state, available_profiles, available_workers)
                if available_profiles
                else {}
            )
            if orchestrator_brain is not None and _should_attempt_brain_route(state):
                route, brain_report = await _execute_route_brain_suggestion(
                    state=state,
                    orchestrator_brain=orchestrator_brain,
                    available_workers=available_workers,
                    available_profiles=available_profiles,
                    routable_profiles=routable_profiles,
                )

            if route is None:
                route = _compute_route_decision(
                    state,
                    available_workers,
                    available_profiles=available_profiles,
                )

            route = _enforce_route_rotation(
                state=state,
                route=route,
                available_workers=available_workers,
                available_profiles=available_profiles,
                routable_profiles=routable_profiles,
            )
            if brain_report is not None:
                brain_report = _record_route_brain_final_choice(brain_report, route)

            event_payload = route.model_dump(mode="json")
            if brain_report is not None:
                event_payload["brain"] = brain_report.model_dump(mode="json")

            set_span_input_output(input_data=state.task_kind, output_data=event_payload)
            set_span_status_from_outcome("success")

            return {
                "current_step": "choose_worker",
                "route": route.model_dump(),
                "progress_updates": _progress_update(
                    state,
                    f"worker selected: {route.chosen_worker} (reason: {route.route_reason})",
                ),
                **_timeline_event(
                    state,
                    TimelineEventType.WORKER_SELECTED,
                    message=f"Worker '{route.chosen_worker}' selected for task execution.",
                    payload=event_payload,
                ),
            }

    return choose_worker_node


def choose_worker(state_input: OrchestratorState) -> dict[str, Any]:
    """Synchronous legacy wrapper for worker routing (used in unit tests)."""
    state = _ensure_state(state_input)
    route = _compute_route_decision(state, frozenset(SUPPORTED_WORKER_TYPES))
    return {
        "current_step": "choose_worker",
        "route": route.model_dump(),
        "progress_updates": _progress_update(state, f"worker {route.chosen_worker} chosen"),
        **_timeline_event(
            state,
            TimelineEventType.WORKER_SELECTED,
            message=f"Worker '{route.chosen_worker}' chosen ({route.route_reason}).",
            payload={"route": route.model_dump()},
        ),
    }


def dispatch_job(state_input: OrchestratorState) -> dict[str, Any]:
    """Transition to the blocking worker-dispatch phase."""
    state = _ensure_state(state_input)
    with start_optional_span(
        tracer_name="orchestrator.graph",
        span_name="orchestrator.node.dispatch_job",
        attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
        task_id=state.task.task_id,
        session_id=state.session.session_id if state.session else None,
        attempt=state.attempt_count,
        task_kind=state.task_kind,
        route_reason=state.route.route_reason if state.route else None,
        verification_summary=state.verification.summary if state.verification else None,
    ):
        worker_type = state.route.chosen_worker
        if state.route.route_reason != "runtime_unavailable" and worker_type is None:
            raise ValueError("choose_worker must set route.chosen_worker before dispatch.")
        model_exec = _resolve_state_model_execution(state)
        dispatch = WorkerDispatch(
            worker_type=worker_type,
            worker_profile=state.route.chosen_profile,
            runtime_mode=state.route.runtime_mode,
            workspace_id=state.dispatch.workspace_id,
            model=state.route.model,
            reasoning_effort=state.route.reasoning_effort,
            model_execution=model_exec,
        )
        set_span_input_output(input_data=state.task.task_text, output_data=state.route.model_dump())
        return {
            "current_step": "dispatch_job",
            "dispatch": dispatch.model_dump(),
            "repair_handoff_requested": False,
            "progress_updates": _progress_update(state, "worker dispatched"),
            **_timeline_event(
                state,
                TimelineEventType.WORKER_DISPATCHED,
                message=f"Dispatched attempt {state.attempt_count} to {worker_type}.",
                payload={"attempt_count": state.attempt_count, "worker_type": worker_type},
            ),
        }


def check_approval(state_input: OrchestratorState) -> dict[str, Any]:
    """Persist approval metadata before any destructive action is dispatched."""
    state = _ensure_state(state_input)
    approval = _build_approval_checkpoint(state)
    progress_message = "approval requested" if approval.required else "approval not required"
    return {
        "current_step": "check_approval",
        "approval": approval.model_dump(),
        "progress_updates": _progress_update(state, progress_message),
        **_timeline_event(
            state,
            TimelineEventType.APPROVAL_REQUESTED,
            message=f"Approval requested: {approval.reason}"
            if approval.required
            else "Approval not required.",
            payload=approval.model_dump() if approval.required else None,
        ),
    }


def _build_unavailable_route_result(
    state: OrchestratorState,
    worker_type: str | None,
    requested_profile: str | None,
    available_profile_names: frozenset[str],
    available_worker_names: frozenset[str],
) -> tuple[WorkerResult, list[str]]:
    if available_profile_names:
        if requested_profile is None:
            result = _worker_missing_routable_profile_result(
                worker_type,
                available_profiles=available_profile_names,
            )
            progress_message = (
                f"no routable profile available for worker: {worker_type or 'unknown'}"
            )
        else:
            result = _profile_unavailable_result(
                requested_profile,
                available_profiles=available_profile_names,
            )
            progress_message = f"worker profile unavailable or incompatible: {requested_profile}"
    else:
        result = _worker_unavailable_result(
            worker_type,
            available_workers=available_worker_names,
        )
        progress_message = f"worker unavailable: {worker_type or 'unknown'}"
    return result, _progress_update(state, progress_message)


def build_await_result_node(
    worker: Worker | None = None,
    *,
    available_profile_names: frozenset[str] = frozenset(),
    session_factory: Callable[[], Session] | None = None,
    context_envelope_enabled: bool = True,
    workspace_path_resolver: Callable[[str], Path] | None = None,
    diagnostics_service: ProviderDiagnosticsService | None = None,
    secret_registry: SecretRegistry | None = None,
) -> Callable[[OrchestratorState], Awaitable[dict[str, Any]]]:
    """Create the await-result node around the workers wired into the graph."""
    available_workers = _available_workers(worker)

    async def await_result(state_input: OrchestratorState) -> dict[str, Any]:
        state = _ensure_state(state_input)
        request = None
        node_outcomes: list[NodeOutcome] = []
        repair_execution = state.completion_loop.phase == "repair_requested"

        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.await_result",
            attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
            task_id=state.task.task_id,
            session_id=state.session.session_id if state.session else None,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            worker_type = state.dispatch.worker_type or state.route.chosen_worker
            requested_profile = state.dispatch.worker_profile or state.route.chosen_profile
            if state.route.route_reason in ("runtime_unavailable", "incompatible_profile"):
                result, progress_updates = _build_unavailable_route_result(
                    state,
                    worker_type,
                    requested_profile,
                    available_profile_names,
                    frozenset(available_workers.keys()),
                )
            else:
                bound_worker = available_workers.get(str(worker_type or ""))
                if bound_worker is None:
                    result, progress_updates = _build_unavailable_route_result(
                        state,
                        worker_type,
                        requested_profile,
                        available_profile_names,
                        frozenset(available_workers.keys()),
                    )
                else:
                    if (
                        state.decomposed_plan
                        and state.decomposed_plan.status == "decomposed"
                        and not repair_execution
                    ):
                        result, node_outcomes, runtime_manifest = await _await_decomposed_nodes(
                            state,
                            bound_worker,
                            session_factory=session_factory,
                            workspace_path_resolver=workspace_path_resolver,
                            context_envelope_enabled=context_envelope_enabled,
                            diagnostics_service=diagnostics_service,
                            secret_registry=secret_registry,
                        )
                        progress_message = "sequential task nodes completed"
                        request = _build_worker_request(state)
                        agg_manifest = dict(runtime_manifest or {})
                        has_node_envelopes = any(
                            getattr(a, "artifact_type", None) == "context_envelope"
                            for outcome in node_outcomes
                            for a in (getattr(outcome.result, "artifacts", []) or [])
                        )
                        if context_envelope_enabled and has_node_envelopes:
                            agg_manifest["context_envelope_status"] = "decomposed_aggregated"
                        elif not context_envelope_enabled:
                            agg_manifest["context_envelope_status"] = "disabled"
                        request = request.model_copy(update={"runtime_manifest": agg_manifest})
                    else:
                        active_slice: Literal["primary", "node", "repair"] = (
                            "repair" if repair_execution else "primary"
                        )
                        gate_eligible, gate_reason, gate_ledger = check_pre_dispatch_budget_gate(
                            state, active_slice=active_slice
                        )
                        if not gate_eligible:
                            model_exec = _resolve_state_model_execution(state)
                            result = WorkerResult(
                                status="failure",
                                failure_kind="budget_exceeded",
                                execution_not_started=True,
                                next_action_hint="await_manual_follow_up",
                                summary=(
                                    "Task execution halted: hierarchical budget "
                                    f"exhausted ({gate_reason})."
                                ),
                                budget_usage={
                                    "hierarchical_budget": gate_ledger.model_dump(mode="json"),
                                    **(
                                        {
                                            "native_agent": {
                                                "model_execution": model_exec.model_dump(
                                                    mode="json"
                                                )
                                            }
                                        }
                                        if model_exec
                                        else {}
                                    ),
                                },
                            )
                            progress_message = "budget exhausted before dispatch"
                            request = _build_worker_request(state)
                        else:
                            request = _build_worker_request(state)
                            envelope_artifact: ArtifactReference | None = None
                            envelope_status = "disabled"
                            if context_envelope_enabled:
                                ws_path = (
                                    workspace_path_resolver(request.workspace_id)
                                    if workspace_path_resolver and request.workspace_id
                                    else None
                                )
                                trusted_git = (
                                    ws_path.parent / ".code-agent-git" / request.workspace_id
                                    if ws_path and request.workspace_id
                                    else None
                                )
                                trusted_dir = (
                                    trusted_git if trusted_git and trusted_git.is_dir() else None
                                )
                                envelope, envelope_status = assemble_context_envelope(
                                    task_id=state.task.task_id or "",
                                    session_id=state.session.session_id if state.session else None,
                                    node_id=None,
                                    dispatch_role="primary",
                                    logical_attempt=state.attempt_count or 1,
                                    task_spec=state.task_spec,
                                    task_text=request.task_text,
                                    memory_context=state.memory,
                                    worker_request=request,
                                    prior_node_context=None,
                                    workspace_path=ws_path,
                                    trusted_git_dir=trusted_dir,
                                )
                                if envelope is not None:
                                    envelope_dump = envelope.model_dump(mode="json")
                                    request = request.model_copy(
                                        update={"context_envelope": copy.deepcopy(envelope_dump)}
                                    )
                                    envelope_artifact = ArtifactReference(
                                        name="context_envelope",
                                        uri=f"envelope://{envelope.envelope_id}",
                                        artifact_type="context_envelope",
                                        artifact_metadata=copy.deepcopy(envelope_dump),
                                    )
                            curr_manifest = dict(request.runtime_manifest or {})
                            curr_manifest["context_envelope_status"] = envelope_status
                            request = request.model_copy(update={"runtime_manifest": curr_manifest})

                            logical_key = (
                                f"{state.task.task_id}:attempt:{state.attempt_count or 1}:primary"
                            )
                            result, progress_message = await execute_with_preflight(
                                bound_worker,
                                request,
                                worker_type=worker_type or "unknown",
                                session_id=request.session_id,
                                timeout_seconds=_resolve_orchestrator_timeout_seconds(state),
                                diagnostics_service=diagnostics_service,
                                secret_registry=secret_registry,
                                task_id=state.task.task_id,
                                attempt_count=state.attempt_count or 1,
                                logical_execution_key=logical_key,
                            )
                            if result is not None and envelope_artifact is not None:
                                result = result.model_copy(
                                    update={"artifacts": [*result.artifacts, envelope_artifact]}
                                )
                            if result is not None:
                                result = attach_hierarchical_budget_usage(
                                    result, state, active_slice=active_slice
                                )
                    if result.workspace_id is None and state.dispatch.workspace_id:
                        result = result.model_copy(
                            update={"workspace_id": state.dispatch.workspace_id}
                        )
                    if _is_scout_task(state):
                        result = normalize_scout_worker_result(
                            result,
                            constraints=state.task.constraints,
                        )
                    progress_updates = _progress_update(state, progress_message)
            response: dict[str, Any] = {
                "current_step": "await_result",
                "result": result.model_dump(),
                "progress_updates": progress_updates,
                "dispatch": {
                    **state.dispatch.model_dump(),
                    "workspace_id": state.dispatch.workspace_id or result.workspace_id,
                    "runtime_manifest": request.runtime_manifest if request is not None else None,
                },
                "node_outcomes": [
                    outcome.model_dump()
                    for outcome in (state.node_outcomes if repair_execution else node_outcomes)
                ],
                "current_node_id": (
                    state.current_node_id
                    if repair_execution
                    else node_outcomes[-1].node_id
                    if node_outcomes
                    else None
                ),
                **_timeline_event(
                    state,
                    (
                        TimelineEventType.WORKER_COMPLETED
                        if result.status == "success"
                        else TimelineEventType.WORKER_FAILED
                        if result.status == "failure"
                        else TimelineEventType.WORKER_ERROR
                    ),
                    message=result.summary or progress_message,
                    payload={
                        "status": result.status,
                        "repair_pass": (
                            state.completion_loop.repair_pass if repair_execution else None
                        ),
                        "repair_source": (
                            state.completion_loop.repair_source if repair_execution else None
                        ),
                    },
                ),
            }
            clear_ws = result.status == "error" or (
                result.status == "failure" and result.failure_kind in ("timeout", "sandbox_infra")
            )
            if clear_ws and state.dispatch.workspace_id:
                response["dispatch"]["workspace_id"] = None
            return response

    return await_result


def transition_to_research_phase(state_input: OrchestratorState) -> dict[str, Any]:
    """Transition state from repo phase to research phase for deep scout."""
    state = _ensure_state(state_input)
    if state.result is None:
        return {"current_step": "transition_to_research_phase"}

    new_results: list[Any] = list(state.scout_phase_results)
    new_results.append({"phase": state.scout_phase or "repo", "result": state.result})

    return {
        "current_step": "transition_to_research_phase",
        "scout_phase_results": new_results,
        "scout_phase": "research",
        "result": None,
    }


def _map_worker_memory_to_persist(
    state: OrchestratorState,
    result: WorkerResult,
) -> list[PersistMemoryEntry]:
    """Convert worker-produced memory updates into orchestrator admission candidates."""
    memory_to_persist = list(state.memory_to_persist)

    for worker_entry in result.memory_to_persist:
        repo_url = worker_entry.repo_url
        if worker_entry.category == "project":
            repo_url = repo_url or state.task.repo_url

        memory_to_persist.append(
            PersistMemoryEntry(
                category=worker_entry.category,
                memory_key=worker_entry.memory_key,
                value=worker_entry.value,
                repo_url=repo_url,
                source=worker_entry.source,
                confidence=worker_entry.confidence,
                scope=worker_entry.scope,
                last_verified_at=worker_entry.last_verified_at,
                requires_verification=worker_entry.requires_verification,
            )
        )

    return memory_to_persist


def _resolve_memory_to_persist(state: OrchestratorState) -> list[PersistMemoryEntry]:
    """Resolve effective memory-to-persist candidates for admission.

    If state already contains memory_to_persist (e.g. legacy snapshot or in-memory graph),
    use it directly. Otherwise, derive candidates canonically from the retained worker result.
    """
    if state.memory_to_persist:
        return list(state.memory_to_persist)
    if state.result is None or not getattr(state.result, "memory_to_persist", None):
        return []
    return _map_worker_memory_to_persist(state, state.result)


def _session_state_update_from_result(
    state: OrchestratorState,
    result: WorkerResult | None,
) -> SessionStateUpdate:
    """Build the compact session-state update emitted after a terminal outcome."""
    task_spec = state.task_spec
    dispatch = state.dispatch
    route = state.route
    verification = state.verification

    decisions_made = {
        "task_type": task_spec.task_type if task_spec is not None else None,
        "delivery_mode": task_spec.delivery_mode if task_spec is not None else None,
        "worker_type": dispatch.worker_type or route.chosen_worker,
        "worker_profile": dispatch.worker_profile or route.chosen_profile,
        "approval_status": state.approval.status if state.approval is not None else None,
    }
    identified_risks = {
        "risk_level": task_spec.risk_level if task_spec is not None else None,
        "requires_permission": task_spec.requires_permission if task_spec is not None else None,
        "worker_status": result.status if result is not None else None,
        "worker_failure_kind": result.failure_kind if result is not None else None,
        "requested_permission": result.requested_permission if result is not None else None,
        "verification_status": verification.status if verification is not None else None,
        "verification_failure_kind": verification.failure_kind
        if verification is not None
        else None,
        "review_findings": _compact_session_review_findings(state, result),
    }

    return SessionStateUpdate(
        active_goal=state.normalized_task_text or state.task.task_text,
        decisions_made=decisions_made,
        identified_risks=identified_risks,
        files_touched=result.files_changed if result is not None else [],
    )


def build_rejected_session_state_update(state: OrchestratorState) -> SessionStateUpdate:
    """Build the typed compact update for an operator-rejected terminal path."""
    approval = state.approval
    rejected_approval = (
        approval.model_copy(update={"status": "rejected"})
        if approval is not None
        else ApprovalCheckpoint(required=True, status="rejected")
    )
    rejected_state = state.model_copy(update={"approval": rejected_approval})
    return _session_state_update_from_result(rejected_state, rejected_state.result)


def _compact_session_review_findings(
    state: OrchestratorState,
    result: WorkerResult | None,
) -> list[dict[str, str]]:
    """Return concise, structured review risks without retaining free-form evidence."""
    candidates: list[dict[str, str]] = []
    for review in (result.review_result if result is not None else None, state.review):
        if review is None:
            continue
        for finding in review.findings:
            candidates.append(
                {
                    "reviewer": review.reviewer_kind,
                    "severity": finding.severity,
                    "category": _truncate_compact_session_review_text(finding.category),
                    "title": _truncate_compact_session_review_text(finding.title),
                    "file_path": _truncate_compact_session_review_text(finding.file_path),
                }
            )

    candidates.sort(
        key=lambda finding: (
            -SEVERITY_RANK[finding["severity"]],
            COMPACT_SESSION_REVIEWER_PRECEDENCE[finding["reviewer"]],
        )
    )
    findings: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for candidate in candidates:
        key = (candidate["category"], candidate["title"], candidate["file_path"])
        if key not in seen:
            seen.add(key)
            findings.append(candidate)
    if len(findings) > COMPACT_SESSION_REVIEW_FINDINGS_LIMIT:
        logger.info(
            "Compact session review findings truncated",
            extra={
                "task_id": state.task.task_id,
                "limit": COMPACT_SESSION_REVIEW_FINDINGS_LIMIT,
            },
        )
    return findings[:COMPACT_SESSION_REVIEW_FINDINGS_LIMIT]


def _truncate_compact_session_review_text(value: str) -> str:
    """Keep persisted compact-session review values bounded and single-line."""
    normalized = " ".join(value.split())
    if len(normalized) <= COMPACT_SESSION_REVIEW_TEXT_LIMIT:
        return normalized
    return normalized[: COMPACT_SESSION_REVIEW_TEXT_LIMIT - 3].rstrip() + "..."


def summarize_result(state_input: OrchestratorState) -> dict[str, Any]:
    """Ensure the worker result has a human-readable summary."""
    state = _ensure_state(state_input)
    if state.result is None:
        result = WorkerResult(
            status="error",
            summary="Worker did not return a result.",
            failure_kind="unknown",
            commands_run=[],
            files_changed=[],
            test_results=[],
            artifacts=[],
        )
    elif state.result.summary is None:
        worker_name = state.dispatch.worker_type
        assert worker_name is not None, "dispatch_job must set dispatch.worker_type before summary."
        result = state.result.model_copy(
            update={"summary": f"{worker_name} finished with status {state.result.status}"},
        )
    else:
        result = state.result

    # T-117: Append independent reviewer findings to the final summary
    if state.review is not None and state.review.outcome == "findings":
        current_summary = result.summary or ""
        review_lines = [
            "---",
            "### Reviewer Findings",
            state.review.summary,
            "",
        ]
        for finding in state.review.findings:
            review_lines.append(
                f"- **{finding.severity.upper()}**: {finding.title} ({finding.file_path})"
            )
            review_lines.append(f"  {finding.why_it_matters}")

        summary_prefix = f"{current_summary}\n" if current_summary else ""
        result = result.model_copy(
            update={"summary": summary_prefix + "\n".join(review_lines)},
        )

    if state.task_plan is not None and state.task_plan.triggered:
        plan_json = state.task_plan.model_dump_json()
        plan_digest = hashlib.sha256(plan_json.encode("utf-8")).hexdigest()
        result = result.model_copy(
            update={
                "artifacts": [
                    *result.artifacts,
                    ArtifactReference(
                        name="task_plan",
                        uri=f"task-plan://sha256/{plan_digest}",
                        artifact_type="result_summary",
                    ),
                ]
            }
        )

    session_state_update = _session_state_update_from_result(state, result)
    memory_to_persist = _map_worker_memory_to_persist(state, result)

    return {
        "current_step": "summarize_result",
        "result": result.model_dump(mode="json"),
        "session_state_update": session_state_update.model_dump(),
        "memory_to_persist": [entry.model_dump(mode="json") for entry in memory_to_persist],
        "progress_updates": _progress_update(state, "result summarized and session state updated"),
        **_timeline_event(
            state,
            TimelineEventType.TASK_COMPLETED
            if result.status == "success"
            else TimelineEventType.TASK_FAILED,
            message=result.summary,
            payload={"status": result.status},
        ),
    }


def persist_memory(state_input: OrchestratorState) -> dict[str, Any]:
    """Terminate the happy path without yet writing memory anywhere."""
    state = _ensure_state(state_input)
    payload = {
        "requested_count": len(state.memory_to_persist),
        "persisted_count": 0,
        "proposal_count": 0,
        "rejected_count": 0,
        "decision_counts": {},
        "risk_counts": {},
    }
    with start_optional_span(
        tracer_name="orchestrator.graph",
        span_name="orchestrator.node.persist_memory",
        attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
        task_id=state.task.task_id,
        session_id=state.session.session_id if state.session else None,
        attempt=state.attempt_count,
        task_kind=state.task_kind,
        route_reason=state.route.route_reason if state.route else None,
        verification_summary=state.verification.summary if state.verification else None,
    ):
        set_span_input_output(
            input_data={
                "source": "state",
                "requested_count": len(state.memory_to_persist),
                "memory_keys": [entry.memory_key for entry in state.memory_to_persist],
            },
            output_data=payload,
        )
        set_span_status_from_outcome("success")
    # Placeholder for skeptical memory update
    return {
        "current_step": "persist_memory",
        "memory_to_persist": [entry.model_dump(mode="json") for entry in state.memory_to_persist],
        "progress_updates": _progress_update(state, "memory persistence queued"),
    }


def _persist_memory_entry(
    db_session: Session,
    state: OrchestratorState,
    entry: PersistMemoryEntry,
) -> bool:
    """Persist one scoped memory entry, returning whether a row was written."""
    if entry.category == "personal":
        PersonalMemoryRepository(db_session).upsert(
            memory_key=entry.memory_key,
            value=entry.value,
            source=entry.source,
            confidence=entry.confidence,
            scope=entry.scope,
            last_verified_at=entry.last_verified_at,
            requires_verification=entry.requires_verification,
        )
        return True

    repo_url = entry.repo_url or state.task.repo_url
    if not repo_url:
        logger.warning(
            "Skipping project memory persistence without a repo URL.",
            extra={
                "task_id": state.task.task_id,
                "memory_key": entry.memory_key,
            },
        )
        return False

    ProjectMemoryRepository(db_session).upsert(
        repo_url=repo_url,
        memory_key=entry.memory_key,
        value=entry.value,
        source=entry.source,
        confidence=entry.confidence,
        scope=entry.scope,
        last_verified_at=entry.last_verified_at,
        requires_verification=entry.requires_verification,
    )
    return True


def _memory_admission_evidence(state: OrchestratorState) -> list[str]:
    """Collect concrete run evidence available to the memory admission policy."""
    if state.result is None:
        return []

    evidence: list[str] = []
    for command in state.result.commands_run:
        suffix = f" exit_code={command.exit_code}" if command.exit_code is not None else ""
        evidence.append(f"command: {command.command}{suffix}")
    for test_result in state.result.test_results:
        evidence.append(f"test: {test_result.name} {test_result.status}")
    for file_path in state.result.files_changed:
        evidence.append(f"file: {file_path}")
    for artifact in state.result.artifacts:
        evidence.append(f"artifact: {artifact.name} {artifact.uri}")
    if state.verification is not None:
        evidence.append(f"verification: {state.verification.status}")
    return evidence


def _memory_candidate_from_entry(
    state: OrchestratorState,
    entry: PersistMemoryEntry,
    evidence: list[str],
) -> MemoryAdmissionCandidate:
    """Map orchestrator memory candidates into the admission service DTO."""
    repo_url = entry.repo_url
    if entry.category == "project":
        repo_url = repo_url or state.task.repo_url
    return MemoryAdmissionCandidate(
        category=entry.category,
        repo_url=repo_url,
        memory_key=entry.memory_key,
        value=entry.value,
        source=entry.source,
        confidence=entry.confidence,
        scope=entry.scope,
        last_verified_at=entry.last_verified_at,
        requires_verification=entry.requires_verification,
        evidence=evidence,
        task_id=state.task.task_id,
        session_id=state.session.session_id if state.session is not None else None,
        producer="worker",
    )


def _memory_admission_outcome(
    state: OrchestratorState,
    admission_result: MemoryAdmissionBatchResult | None,
) -> tuple[dict[str, int], dict[str, int], int, int, int, str, str]:
    if admission_result is None:
        logger.warning(
            "Admission result is None; falling back to no memory writes.",
            extra={
                "task_id": state.task.task_id,
                "requested_count": len(state.memory_to_persist),
            },
        )
        return (
            {},
            {},
            0,
            0,
            0,
            f"failed to admit {len(state.memory_to_persist)} memory candidates",
            "Failed to admit memory candidates.",
        )
    return (
        admission_result.decision_counts,
        admission_result.risk_counts,
        admission_result.durable_write_count,
        admission_result.proposal_count,
        admission_result.rejected_count,
        (
            f"admitted {len(state.memory_to_persist)} memory candidates: "
            f"{admission_result.durable_write_count} direct writes, "
            f"{admission_result.proposal_count} proposals, "
            f"{admission_result.rejected_count} rejected"
        ),
        f"Admitted {len(state.memory_to_persist)} memory candidates.",
    )


def _admit_memory_candidates(
    session_factory: Callable[[], Session],
    state: OrchestratorState,
) -> MemoryAdmissionBatchResult | None:
    """Run memory admission and keep persistence failures isolated to this node."""
    db_session: Session | None = None
    try:
        db_session = session_factory()
        evidence = _memory_admission_evidence(state)
        candidates = [
            _memory_candidate_from_entry(state, entry, evidence)
            for entry in state.memory_to_persist
        ]
        admission_result = CustomMemoryAdmissionService(db_session).admit_candidates(
            candidates=candidates
        )
        db_session.commit()
        return admission_result
    except Exception:
        if db_session is not None:
            db_session.rollback()
        logger.exception(
            "Failed to admit worker memory; continuing without memory writes.",
            extra={
                "task_id": state.task.task_id,
                "requested_count": len(state.memory_to_persist),
            },
        )
        return None
    finally:
        if db_session is not None:
            db_session.close()


def _memory_persistence_span_input(
    state: OrchestratorState,
    *,
    source: str,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "source": source,
        "requested_count": len(state.memory_to_persist),
        "memory_keys": [entry.memory_key for entry in state.memory_to_persist],
    }
    if source == "database":
        payload["categories"] = [entry.category for entry in state.memory_to_persist]
    return payload


def _memory_persisted_payload(
    *,
    state: OrchestratorState,
    persisted_count: int,
    proposal_count: int,
    rejected_count: int,
    decision_counts: dict[str, int],
    risk_counts: dict[str, int],
) -> dict[str, Any]:
    return {
        "requested_count": len(state.memory_to_persist),
        "persisted_count": persisted_count,
        "proposal_count": proposal_count,
        "rejected_count": rejected_count,
        "decision_counts": decision_counts,
        "risk_counts": risk_counts,
    }


def _build_persist_memory_response(
    state: OrchestratorState,
    *,
    progress_msg: str,
    timeline_msg: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    return {
        "current_step": "persist_memory",
        "memory_to_persist": [entry.model_dump(mode="json") for entry in state.memory_to_persist],
        "progress_updates": _progress_update(state, progress_msg),
        **_timeline_event(
            state,
            TimelineEventType.MEMORY_PERSISTED,
            message=timeline_msg,
            payload=payload,
        ),
    }


def build_persist_memory_node(
    session_factory: Callable[[], Session],
) -> Callable[[OrchestratorState], dict[str, Any]]:
    """Build a DB-backed memory-persistence node."""

    def persist_memory_node(state_input: OrchestratorState) -> dict[str, Any]:
        state = _ensure_state(state_input)
        state = state.model_copy(
            update={
                "memory_to_persist": _resolve_memory_to_persist(state),
            }
        )
        with start_optional_span(
            tracer_name="orchestrator.graph",
            span_name="orchestrator.node.persist_memory",
            attributes={"openinference.span.kind": SPAN_KIND_CHAIN},
            task_id=state.task.task_id,
            session_id=state.session.session_id if state.session else None,
            attempt=state.attempt_count,
            task_kind=state.task_kind,
            route_reason=state.route.route_reason if state.route else None,
            verification_summary=state.verification.summary if state.verification else None,
        ):
            admission_result = _admit_memory_candidates(session_factory, state)
            (
                decision_counts,
                risk_counts,
                persisted_count,
                proposal_count,
                rejected_count,
                progress_msg,
                timeline_msg,
            ) = _memory_admission_outcome(state, admission_result)
            payload = _memory_persisted_payload(
                state=state,
                persisted_count=persisted_count,
                proposal_count=proposal_count,
                rejected_count=rejected_count,
                decision_counts=decision_counts,
                risk_counts=risk_counts,
            )
            set_span_input_output(
                input_data=_memory_persistence_span_input(state, source="database"),
                output_data=payload,
            )
            set_span_status_from_outcome("success" if admission_result is not None else "failure")

        return _build_persist_memory_response(
            state,
            progress_msg=progress_msg,
            timeline_msg=timeline_msg,
            payload=payload,
        )

    return persist_memory_node


def build_review_result_node(
    worker: Worker | None = None,
) -> Callable[[OrchestratorState], Awaitable[dict[str, Any]]]:
    """Create the review-result domain callable around the configured workers."""
    available_workers = _available_workers(worker)

    async def review_result_node(state_input: OrchestratorState) -> dict[str, Any]:
        state = _ensure_state(state_input)
        return await review_result(state, worker_factory=available_workers)

    return review_result_node
