"""Reusable one-shot native-agent CLI runner."""

from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any, Final, Literal
from uuid import uuid4

from apps.observability import (
    NATIVE_AGENT_COMMAND_ATTRIBUTE,
    NATIVE_AGENT_TRACING_STREAM_MAX_LENGTH,
    SPAN_KIND_AGENT,
    add_current_span_event,
    inject_w3c_trace_context_env,
    set_current_span_attribute,
    start_optional_span,
    with_span_kind,
)
from sandbox.native_agent_executor import (
    DockerNativeAgentExecutor,
    NativeAgentExecutorError,
    NativeAgentProcessRunner,
    native_executor_workspace_handle,
)
from sandbox.redact import SecretRedactor, sanitize_command
from sandbox.scratch import node_agent_home, node_run_root
from workers.adapter_utils import truncate_detail_keep_tail
from workers.agent_event import AgentEvent, AgentFailed, AgentStarted
from workers.agent_event_normalizer import (
    NormalizationStats,
    normalize_provider_stream,
)
from workers.base import ArtifactReference
from workers.cli_runtime import collect_changed_files_since_ref_from_repo_path
from workers.failure_taxonomy import find_infra_failure_marker
from workers.llm_tracing import set_llm_span_output, with_llm_span
from workers.native_agent_artifacts import (
    DEFAULT_NATIVE_AGENT_ARTIFACTS_DIR,
    _collect_diff_text_since_ref,
    _collect_standard_artifacts,
    _copy_artifact,
    _write_artifact,
)
from workers.native_agent_finalize import _finalize_native_agent_run
from workers.native_agent_json import (
    _extract_business_json_payload,
    _split_llm_output_and_metadata,
)
from workers.native_agent_messages import (
    _normalize_stream_payload,
    _read_final_message,
    _stdout_fallback_final_message,
)
from workers.native_agent_models import NativeAgentRunRequest, NativeAgentRunResult
from workers.native_agent_read_only import (
    ReadOnlySnapshotError,
    ReadOnlyWorkspaceSnapshot,
    capture_read_only_workspace_snapshot,
    read_only_mutation_evidence,
)
from workers.native_agent_tracing import _record_span_data

logger = logging.getLogger(__name__)

_FINAL_MESSAGE_FIELDS: Final = (
    "error",
    "final_output",
    "summary",
    "message",
    "content",
    "response",
)
_LLM_METADATA_ATTR_PREFIX: Final[str] = "code_agent.native.llm_wrapper"
_JSON_PAYLOAD_ATTR_PREFIX: Final[str] = "code_agent.native.json_payload"
_INTERIM_STATUS_START_MARKERS: Final[tuple[str, ...]] = (
    "i have started ",
    "i've started ",
)
_INTERIM_STATUS_COMPLETION_MARKERS: Final[tuple[str, ...]] = (
    "wait for the task to complete",
    "report back",
)

# Standardized system environment variables that are safe to propagate to the sandbox.
SAFE_SYSTEM_ENV_ALLOWLIST: Final[frozenset[str]] = frozenset(
    {
        "BASH_ENV",
        "PATH",
        "LANG",
        "LC_ALL",
        "TERM",
        "PYTHONPATH",
        "PYTHONUNBUFFERED",
        "PYTHONDONTWRITEBYTECODE",
        "PIP_CERT",
        "SSL_CERT_FILE",
        "GPG_KEY",
        "PYTHON_VERSION",
        "PYTHON_SHA256",
        "AGY_CLI_DISABLE_AUTO_UPDATE",
        "PWD",
        "USER",
        "HOSTNAME",
    }
)

# Environment variable prefixes that must never be passed to the sandbox
# unless explicitly overridden.
SENSITIVE_ENV_PREFIX_DENYLIST: Final[frozenset[str]] = frozenset(
    {
        "AWS_",
        "GCP_",
        "OTEL_",
        "PHOENIX_",
        "DATABASE_",
        "POSTGRES_",
        "TELEGRAM_",
        "GEMINI_",
        "OPENROUTER_",
        "CODE_AGENT_",
    }
)

# Explicit auth-home keys that are safe to propagate even when HOME is isolated.
ALLOWED_AUTH_HOME_KEYS: Final[frozenset[str]] = frozenset({"CODEX_HOME", "GEMINI_HOME"})


_SIGNAL_EXIT_CODES: Final = {
    132: "SIGILL",
    -4: "SIGILL",
    134: "SIGABRT",
    -6: "SIGABRT",
    137: "SIGKILL",
    -9: "SIGKILL",
    135: "SIGBUS",
    138: "SIGBUS",
    -7: "SIGBUS",
    -10: "SIGBUS",
    139: "SIGSEGV",
    -11: "SIGSEGV",
}


def _read_only_snapshot_failure_result(
    result: NativeAgentRunResult,
    error: ReadOnlySnapshotError,
) -> NativeAgentRunResult:
    """Fail closed when a read-only invocation cannot be compared to its baseline."""
    result.status = "error"
    result.summary = f"READ_ONLY_SNAPSHOT_UNAVAILABLE: {error}"
    result.files_changed = []
    result.diff_text = None
    result.friction_reports.append(
        _build_friction_report_dict(
            source="sandbox",
            description="Read-only native execution could not capture workspace mutation evidence.",
            impact="blocked",
            context={"error_type": type(error).__name__},
        )
    )
    return result


def _apply_read_only_snapshot_result(
    result: NativeAgentRunResult,
    before: ReadOnlyWorkspaceSnapshot,
    repo_path: Path,
) -> NativeAgentRunResult:
    """Replace task-wide git evidence with this invocation's mutation evidence."""
    try:
        after = capture_read_only_workspace_snapshot(repo_path)
    except ReadOnlySnapshotError as exc:
        logger.error("Read-only native execution snapshot failed after invocation: %s", exc)
        return _read_only_snapshot_failure_result(result, exc)

    files_changed, diff_text = read_only_mutation_evidence(before, after)
    result.files_changed = files_changed
    result.diff_text = diff_text
    if not files_changed:
        return result

    result.status = "failure"
    result.summary = "READ_ONLY_VIOLATION: native executor mutated the workspace."
    result.friction_reports.append(
        _build_friction_report_dict(
            source="sandbox",
            description="Read-only native execution produced invocation-scoped mutation evidence.",
            impact="blocked",
            context={"files_changed": files_changed},
        )
    )
    return result


def _native_sandbox_db_path(request: NativeAgentRunRequest) -> Path:
    """Return this run's isolated sandbox database path."""
    root = (
        node_run_root(request.workspace_path, request.scratch_namespace)
        if request.scratch_namespace
        else request.workspace_path
    )
    return root / ".sandbox.db"


def _build_effective_env(request: NativeAgentRunRequest) -> dict[str, str]:
    effective_env: dict[str, str] = {
        k: v for k, v in os.environ.items() if k.upper() in SAFE_SYSTEM_ENV_ALLOWLIST
    }
    auth_home_overrides: dict[str, str] = {}
    agent_home = (
        node_agent_home(request.workspace_path, request.scratch_namespace)
        if request.scratch_namespace
        else request.workspace_path / ".agent_home"
    )
    agent_home.mkdir(parents=True, exist_ok=True)
    agent_home_value = str(agent_home)
    effective_env["HOME"] = agent_home_value

    if request.env:
        for k, v in request.env.items():
            k_upper = k.upper()
            if k_upper == "HOME":
                logger.warning("Native agent runner dropped protected environment key: %s", k)
                continue
            if k_upper in ALLOWED_AUTH_HOME_KEYS:
                auth_home_overrides[k] = v
                continue
            is_denied = any(k_upper.startswith(prefix) for prefix in SENSITIVE_ENV_PREFIX_DENYLIST)
            if is_denied:
                logger.warning("Native agent runner dropped sensitive environment key: %s", k)
                continue
            effective_env[k] = v

    effective_env.update(
        {
            "HOME": agent_home_value,
            "CODEX_HOME": auth_home_overrides.get("CODEX_HOME", str(agent_home / ".codex")),
            "GEMINI_HOME": auth_home_overrides.get("GEMINI_HOME", str(agent_home / ".gemini")),
            "CODE_AGENT_ENABLE_TRACING": "0",
            "CODE_AGENT_ENABLE_TASK_SERVICE": "0",
            "CODE_AGENT_INDEPENDENT_VERIFIER_ENABLED": "0",
            "DATABASE_URL": f"sqlite:///{_native_sandbox_db_path(request)}",
            "TELEGRAM_BOT_TOKEN": "",
        }
    )
    if "DBUS_SESSION_BUS_ADDRESS" not in effective_env and "DBUS_SESSION_BUS_ADDRESS" in os.environ:
        effective_env["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    return effective_env


def _build_friction_report_dict(
    source: str,
    description: str,
    impact: str,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "source": source,
        "description": description,
        "impact": impact,
        "context": context or {},
    }


def _sanitize_run_command(command_text: str, request: NativeAgentRunRequest) -> str:
    """Return the command string safe for logs, spans, and WorkerResult payloads."""
    sanitized = sanitize_command(command_text, request.redactor)
    active_redactions = [
        clean
        for redaction in request.command_redactions
        if (clean := (redaction or "").strip() or None)
    ]
    if active_redactions:
        sanitized = SecretRedactor(active_redactions).redact(sanitized)
    return sanitized


def _is_incomplete_interim_status(text: str) -> bool:
    """Return whether a native agent emitted a status update instead of a result."""
    normalized_text = " ".join(text.lower().split())
    return any(marker in normalized_text for marker in _INTERIM_STATUS_START_MARKERS) and any(
        marker in normalized_text for marker in _INTERIM_STATUS_COMPLETION_MARKERS
    )


def _determine_exit_status(
    completed_returncode: int,
    final_message: str | None,
    stderr_text: str,
    stdout_text: str = "",
    require_observable_result: bool = True,
) -> tuple[Literal["success", "failure", "error"], str, list[dict[str, Any]]]:
    friction_reports: list[dict[str, Any]] = []
    if completed_returncode == 0:
        if require_observable_result:
            provider_failure_markers = (
                "resource_exhausted",
                "individual quota reached",
                "quota exceeded",
                "not logged into antigravity",
            )
            combined_text = f"{stdout_text}\n{stderr_text}\n{final_message or ''}".lower()
            if any(marker in combined_text for marker in provider_failure_markers):
                friction_reports.append(
                    _build_friction_report_dict(
                        source="tooling",
                        description=(
                            "Native agent reported a provider quota or authentication failure."
                        ),
                        impact="blocked",
                        context={"exit_code": completed_returncode},
                    )
                )
                return (
                    "error",
                    "NATIVE_AGENT_PROVIDER_FAILURE: provider request was not completed.",
                    friction_reports,
                )
            if _is_incomplete_interim_status(combined_text):
                friction_reports.append(
                    _build_friction_report_dict(
                        source="tooling",
                        description=(
                            "Native agent exited after reporting an interim status instead of "
                            "a completed result."
                        ),
                        impact="blocked",
                        context={"exit_code": completed_returncode},
                    )
                )
                return (
                    "error",
                    "NATIVE_AGENT_INCOMPLETE_RESULT: native agent produced only an interim status.",
                    friction_reports,
                )
            if (
                not (final_message or "").strip()
                and not stdout_text.strip()
                and not stderr_text.strip()
            ):
                friction_reports.append(
                    _build_friction_report_dict(
                        source="tooling",
                        description="Native agent exited successfully without producing a result.",
                        impact="blocked",
                        context={"exit_code": completed_returncode},
                    )
                )
                return (
                    "error",
                    "NATIVE_AGENT_EMPTY_RESULT: native agent produced no result.",
                    friction_reports,
                )
        return (
            "success",
            final_message or "Native agent run completed successfully.",
            friction_reports,
        )

    summary = f"Native agent command exited with code {completed_returncode}."
    status: Literal["success", "failure", "error"] = "failure"

    stderr_tail = truncate_detail_keep_tail(stderr_text, max_characters=8192)
    if marker := find_infra_failure_marker(stderr_tail):
        friction_reports.append(
            _build_friction_report_dict(
                source="sandbox",
                description=f"Sandbox infra crash detected: {marker}",
                impact="blocked",
                context={"marker": marker, "exit_code": completed_returncode},
            )
        )
        return "error", f"SANDBOX_INFRA: detected shell crash ({marker})", friction_reports
    if "requires user confirmation" in stderr_tail.lower():
        friction_reports.append(
            _build_friction_report_dict(
                source="sandbox",
                description=(
                    "Shell command blocked (requires user confirmation in non-interactive mode)"
                ),
                impact="blocked",
                context={"exit_code": completed_returncode},
            )
        )
        return (
            "error",
            "SANDBOX_INFRA: shell command blocked (requires user confirmation in non-interactive mode)",  # noqa: E501
            friction_reports,
        )
    if "tool" in stderr_tail.lower() and "not found" in stderr_tail.lower():
        truncated_stderr = truncate_detail_keep_tail(stderr_tail, max_characters=1024)
        lines = truncated_stderr.strip().splitlines()
        last_line = lines[-1] if lines else "unknown error"
        friction_reports.append(
            _build_friction_report_dict(
                source="sandbox",
                description=f"Tool registry mismatch: {last_line}",
                impact="blocked",
                context={"last_line": last_line, "exit_code": completed_returncode},
            )
        )
        return (
            "error",
            f"SANDBOX_INFRA: tool registry mismatch detected ({last_line})",
            friction_reports,
        )
    if completed_returncode in _SIGNAL_EXIT_CODES:
        sig_name = _SIGNAL_EXIT_CODES[completed_returncode]
        friction_reports.append(
            _build_friction_report_dict(
                source="sandbox",
                description=f"Sandbox infra crash detected via signal: {sig_name}",
                impact="blocked",
                context={"signal": sig_name, "exit_code": completed_returncode},
            )
        )
        return "error", f"SANDBOX_INFRA: detected shell crash ({sig_name})", friction_reports

    stdout_tail = stdout_text[-10000:] if stdout_text else ""
    combined_text = stdout_tail + stderr_text
    if any(err in combined_text for err in ["ECONNRESET", "socket hang up", "ETIMEDOUT"]):
        friction_reports.append(
            _build_friction_report_dict(
                source="tooling",
                description="Native agent command failed with network retry exhaustion.",
                impact="blocked",
                context={"exit_code": completed_returncode},
            )
        )
        return "error", "SANDBOX_INFRA: network retry exhaustion detected.", friction_reports

    return status, summary, friction_reports


def _process_llm_metadata(llm_metadata: dict[str, Any] | None) -> None:  # type: ignore[name-defined]
    if llm_metadata is None:
        return
    set_current_span_attribute(
        f"{_LLM_METADATA_ATTR_PREFIX}.present",
        True,
    )
    if isinstance(llm_metadata.get("session_id"), str):
        set_current_span_attribute(
            f"{_LLM_METADATA_ATTR_PREFIX}.session_id",
            llm_metadata["session_id"],
        )
    set_current_span_attribute(
        f"{_LLM_METADATA_ATTR_PREFIX}.json",
        truncate_detail_keep_tail(
            json.dumps(llm_metadata, default=str),
            max_characters=NATIVE_AGENT_TRACING_STREAM_MAX_LENGTH,
        ),
    )
    add_current_span_event(
        "code_agent.native.metadata_detected",
        {
            "has_session_id": isinstance(llm_metadata.get("session_id"), str),
            "metadata_keys_count": len(llm_metadata),
        },
    )


def _handle_network_error_retry(
    output_text: str,
    retry_count: int,
    max_retries: int,
    command_text: str,
    retry_reason: str,
) -> bool:
    if (
        any(err in output_text for err in ["ECONNRESET", "socket hang up", "ETIMEDOUT"])
        and retry_count < max_retries
    ):
        new_retry_count = retry_count + 1
        wait_seconds = 2**new_retry_count
        logger.warning(
            f"Native agent {retry_reason}, retrying...",
            extra={
                "retry_count": new_retry_count,
                "wait_seconds": wait_seconds,
                "command": command_text,
            },
        )
        add_current_span_event(
            "code_agent.native.run_retry",
            {
                "retry_count": new_retry_count,
                "wait_seconds": wait_seconds,
                "retry_reason": retry_reason,
            },
        )
        time.sleep(wait_seconds)
        return True
    return False


def _resolve_run_id(request: NativeAgentRunRequest) -> str:
    if request.run_id and request.run_id.strip():
        return request.run_id.strip()
    return f"run-{uuid4().hex[:12]}"


def _persist_normalized_events_artifact(
    events: list[AgentEvent],
    artifact_root: Path,
    artifacts: list[ArtifactReference],
) -> None:
    """Persist normalized events to disk and add to artifact list."""
    if not events:
        return
    event_artifact_path = artifact_root / "agent-events-v1.jsonl"
    try:
        with event_artifact_path.open("w", encoding="utf-8") as f:
            for ev in events:
                f.write(ev.model_dump_json() + "\n")
        if not any(a.name == "agent_event_stream" for a in artifacts):
            artifacts.append(
                ArtifactReference(
                    name="agent_event_stream",
                    uri=event_artifact_path.as_uri(),
                    artifact_type="agent_event_stream",
                )
            )
    except OSError as exc:
        logger.warning("Failed to write agent-events-v1.jsonl: %s", exc)


def _build_timeout_events(
    request: NativeAgentRunRequest,
    summary: str,
) -> list[AgentEvent]:
    if request.normalizer is None:
        return []
    run_id = _resolve_run_id(request)
    return [
        AgentStarted(
            run_id=run_id,
            sequence=1,
            task_id=request.task_id,
            session_id=request.session_id,
            worker_type=request.worker_type,
        ),
        AgentFailed(
            run_id=run_id,
            sequence=2,
            task_id=request.task_id,
            session_id=request.session_id,
            worker_type=request.worker_type,
            failure_summary=summary,
            failure_kind="timeout",
        ),
    ]


def _handle_native_agent_timeout(
    request: NativeAgentRunRequest,
    exc: subprocess.TimeoutExpired,
    retry_count: int,
    max_retries: int,
    command_text: str,
    started_at: float,
    artifact_root: Path,  # type: ignore[name-defined]
    events_path: Path | None,  # type: ignore[name-defined]
    provider_log_path: Path | None,  # type: ignore[name-defined]
) -> tuple[bool, NativeAgentRunResult | None]:
    """Handle timeout. Returns (should_retry, run_result)."""
    stdout_text = _normalize_stream_payload(exc.stdout)
    stderr_text = _normalize_stream_payload(exc.stderr)
    output_text = stdout_text + stderr_text

    friction_reports = []
    if _handle_network_error_retry(
        output_text, retry_count, max_retries, command_text, "timed out with network error"
    ):
        return True, None
    else:
        friction_reports.append(
            _build_friction_report_dict(
                source="tooling",
                description=f"Native agent command timed out after {request.timeout_seconds}s.",
                impact="blocked",
                context={"timeout_seconds": request.timeout_seconds},
            )
        )

    artifacts: list[ArtifactReference] = []
    try:
        artifacts.extend(
            _collect_standard_artifacts(
                artifact_root=artifact_root,
                stdout_text=stdout_text,
                stderr_text=stderr_text,
                events_path=events_path,
                provider_log_path=provider_log_path,
                redactor=request.redactor,
            )
        )
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as e:
        logger.debug("Native agent runner failed to collect timeout artifacts: %s", e)
        logger.exception(
            "Native agent runner failed while collecting timeout artifacts.",
            extra={"command": command_text},
        )
        friction_reports.append(
            _build_friction_report_dict(
                source="orchestrator",
                description=f"Native agent runner failed to collect artifacts on timeout: {e}",
                impact="blocked",
                context={"error_type": type(e).__name__},
            )
        )

    timeout_summary = f"Native agent command timed out after {request.timeout_seconds}s."
    timeout_events = _build_timeout_events(request, timeout_summary)
    _persist_normalized_events_artifact(timeout_events, artifact_root, artifacts)
    return False, _finalize_native_agent_run(
        request=request,
        status="error",
        summary=timeout_summary,
        command_text=command_text,
        started_at=started_at,
        timed_out=True,
        stdout=stdout_text,
        stderr=stderr_text,
        artifacts=artifacts,
        friction_reports=friction_reports,
        normalized_events=timeout_events,
    )


def _execute_native_agent_subprocess(
    request: NativeAgentRunRequest,
    repo_path: Path,  # type: ignore[name-defined]
    command_text: str,
    started_at: float,
    artifact_root: Path,  # type: ignore[name-defined]
    events_path: Path | None,  # type: ignore[name-defined]
    provider_log_path: Path | None = None,  # type: ignore[name-defined]
) -> tuple[subprocess.CompletedProcess[str], str] | NativeAgentRunResult:
    """Run the native agent subprocess with retries for network errors."""
    max_retries = 2
    retry_count = 0

    while retry_count <= max_retries:
        try:
            with with_llm_span(
                tracer_name="workers.native_agent_runner",
                span_name=f"native_agent_run.{request.span_kind.lower()}",
                input_data=request.prompt,
                task_id=request.task_id,
                session_id=request.session_id,
                kind=request.span_kind,
            ):
                effective_env = inject_w3c_trace_context_env(_build_effective_env(request))
                runner: NativeAgentProcessRunner = (
                    request.process_runner
                    if request.process_runner is not None
                    else DockerNativeAgentExecutor()
                )
                execution = runner.run(
                    command=request.command,
                    prompt=request.prompt if request.stdin_prompt else None,
                    workspace=native_executor_workspace_handle(
                        workspace_path=request.workspace_path,
                        repo_path=repo_path,
                        task_id=request.task_id,
                    ),
                    artifact_root=artifact_root,
                    environment=effective_env,
                    timeout_seconds=request.timeout_seconds,
                    scratch_namespace=request.scratch_namespace,
                    cancel_requested=request.cancel_requested,
                    redactor=request.redactor,
                    context=request.context,
                )
                completed = execution.completed
                if request.observe_stdout is not None:
                    completed.stdout = request.observe_stdout(
                        completed.stdout or "", execution.termination_reason, completed.returncode
                    )
                llm_output, llm_metadata = _split_llm_output_and_metadata(completed.stdout or "")
                set_llm_span_output(llm_output)
                _process_llm_metadata(llm_metadata)

            # Check for network-like errors in stdout/stderr even if it finished
            output_text = (completed.stdout or "") + (completed.stderr or "")
            if _handle_network_error_retry(
                output_text, retry_count, max_retries, command_text, "encountered network error"
            ):
                retry_count += 1
                continue

            if execution.termination_reason == "timeout":
                _retry, timeout_result = _handle_native_agent_timeout(
                    request,
                    subprocess.TimeoutExpired(
                        request.command,
                        request.timeout_seconds,
                        completed.stdout,
                        completed.stderr,
                    ),
                    retry_count,
                    max_retries,
                    command_text,
                    started_at,
                    artifact_root,
                    events_path,
                    provider_log_path,
                )
                if timeout_result is None:
                    timeout_events: list[AgentEvent] = _build_timeout_events(
                        request, "Native agent executor timed out."
                    )
                    timeout_artifacts = _collect_standard_artifacts(
                        artifact_root=artifact_root,
                        stdout_text=completed.stdout or "",
                        stderr_text=completed.stderr or "",
                        events_path=events_path,
                        provider_log_path=provider_log_path,
                        redactor=request.redactor,
                    )
                    _persist_normalized_events_artifact(
                        timeout_events, artifact_root, timeout_artifacts
                    )
                    timeout_result = _finalize_native_agent_run(
                        request=request,
                        status="error",
                        summary="Native agent executor timed out.",
                        command_text=command_text,
                        started_at=started_at,
                        timed_out=True,
                        artifacts=timeout_artifacts,
                        termination_reason="timeout",
                        normalized_events=timeout_events,
                    )
                timeout_result.termination_reason = "timeout"
                return timeout_result
            if execution.termination_reason == "cancelled":
                cancelled_events: list[AgentEvent] = []
                if request.normalizer is not None:
                    c_run_id = _resolve_run_id(request)
                    cancelled_events = [
                        AgentStarted(
                            run_id=c_run_id,
                            sequence=1,
                            task_id=request.task_id,
                            session_id=request.session_id,
                            worker_type=request.worker_type,
                        ),
                        AgentFailed(
                            run_id=c_run_id,
                            sequence=2,
                            task_id=request.task_id,
                            session_id=request.session_id,
                            worker_type=request.worker_type,
                            failure_summary=(
                                "Native agent execution was cancelled by the orchestrator."
                            ),
                            failure_kind="cancelled",
                        ),
                    ]
                cancelled_artifacts = _collect_standard_artifacts(
                    artifact_root=artifact_root,
                    stdout_text=completed.stdout or "",
                    stderr_text=completed.stderr or "",
                    events_path=events_path,
                    provider_log_path=provider_log_path,
                    redactor=request.redactor,
                )
                _persist_normalized_events_artifact(
                    cancelled_events, artifact_root, cancelled_artifacts
                )
                return _finalize_native_agent_run(
                    request=request,
                    status="error",
                    summary="Native agent execution was cancelled by the orchestrator.",
                    command_text=command_text,
                    started_at=started_at,
                    timed_out=False,
                    exit_code=completed.returncode,
                    stdout=completed.stdout or "",
                    stderr=completed.stderr or "",
                    artifacts=cancelled_artifacts,
                    termination_reason="cancelled",
                    normalized_events=cancelled_events,
                )
            return completed, execution.termination_reason
        except subprocess.TimeoutExpired as exc:
            if request.observe_stdout is not None:
                stdout = _normalize_stream_payload(exc.stdout)
                exc.stdout = request.observe_stdout(stdout, "timeout", None).encode()
            should_retry, result = _handle_native_agent_timeout(
                request,
                exc,
                retry_count,
                max_retries,
                command_text,
                started_at,
                artifact_root,
                events_path,
                provider_log_path,
            )
            if should_retry:
                retry_count += 1
                continue
            assert result is not None
            return result
        except NativeAgentExecutorError as exc:
            return _finalize_native_agent_run(
                request=request,
                status="error",
                summary=f"Native agent isolated executor failed: {exc}",
                command_text=command_text,
                started_at=started_at,
                timed_out=False,
                termination_reason="startup_error",
            )

    raise RuntimeError("Unexpected escape from retry loop")


def _collect_optional_diff_and_changed_files(
    request: NativeAgentRunRequest,
    repo_path: Path,  # type: ignore[name-defined]
    base_git_ref: str | None,
    artifact_root: Path,  # type: ignore[name-defined]
    artifacts: list[ArtifactReference],
) -> tuple[list[str], str | None]:
    """Collect git diff and changed files if requested."""
    files_changed = (
        collect_changed_files_since_ref_from_repo_path(
            repo_path,
            base_ref=base_git_ref,
            timeout_seconds=request.changed_files_timeout_seconds,
        )
        if request.collect_changed_files
        else []
    )
    diff_text = (
        _collect_diff_text_since_ref(
            repo_path=repo_path,
            base_ref=base_git_ref,
            timeout_seconds=request.diff_timeout_seconds,
        )
        if request.collect_diff
        else None
    )
    if diff_text is not None:
        artifacts.append(
            _write_artifact(
                artifact_root=artifact_root,
                file_name="diff.patch",
                content=diff_text,
                name="native-agent-diff",
                artifact_type="diff",
            )
        )
    return files_changed, diff_text


def _build_native_agent_artifacts(
    request: NativeAgentRunRequest,
    repo_path: Path,  # type: ignore[name-defined]
    base_git_ref: str | None,
    artifact_root: Path,  # type: ignore[name-defined]
    events_path: Path | None,  # type: ignore[name-defined]
    provider_log_path: Path | None,  # type: ignore[name-defined]
    final_message_path: Path | None,  # type: ignore[name-defined]
    stdout_text: str,
    stderr_text: str,
) -> tuple[list[ArtifactReference], str | None, list[str], str | None]:
    """Returns artifacts, final_message, files_changed, diff_text."""
    artifacts: list[ArtifactReference] = []
    artifacts.extend(
        _collect_standard_artifacts(
            artifact_root=artifact_root,
            stdout_text=stdout_text,
            stderr_text=stderr_text,
            events_path=events_path,
            provider_log_path=provider_log_path,
            redactor=request.redactor,
        )
    )
    isolation_manifest = artifact_root / "native-isolation-manifest.json"
    if isolation_manifest.is_file():
        artifacts.append(
            ArtifactReference(
                name="native-isolation-manifest",
                uri=isolation_manifest.as_uri(),
                artifact_type="security_manifest",
            )
        )

    final_message_artifact = (
        _copy_artifact(
            artifact_root=artifact_root,
            source_path=final_message_path,
            file_name="final-message.txt",
            name="native-agent-final-message",
            artifact_type="result_summary",
        )
        if final_message_path is not None
        else None
    )
    if final_message_artifact is not None:
        artifacts.append(final_message_artifact)

    final_message = _read_final_message(final_message_path) if final_message_path else None
    if final_message is None:
        final_message = _stdout_fallback_final_message(stdout_text)

    files_changed, diff_text = _collect_optional_diff_and_changed_files(
        request, repo_path, base_git_ref, artifact_root, artifacts
    )
    return artifacts, final_message, files_changed, diff_text


def _process_native_agent_events(
    request: NativeAgentRunRequest,
    *,
    artifact_root: Path,
    events_path: Path | None,
    stdout_text: str,
    files_changed: list[str],
    exit_code: int | None,
    artifacts: list[ArtifactReference],
    execution_status: Literal["success", "failure", "error"] | None = None,
    execution_summary: str | None = None,
) -> tuple[list[AgentEvent], NormalizationStats | None]:
    """Normalize raw provider events, write agent-events-v1.jsonl, and attach to artifacts."""
    if request.normalizer is None:
        return [], None

    raw_records: list[str] = []
    if events_path is not None and events_path.is_file() and events_path.stat().st_size > 0:
        raw_records = events_path.read_text(encoding="utf-8", errors="replace").splitlines()
    elif events_path is not None:
        logger.warning(
            "Expected provider event stream not found or empty: %s",
            events_path,
            extra={"session_id": request.session_id, "task_id": request.task_id},
        )
    elif stdout_text and stdout_text.strip():
        raw_records = stdout_text.splitlines()

    run_id = _resolve_run_id(request)
    try:
        normalized_events, stats = normalize_provider_stream(
            records=raw_records,
            normalizer=request.normalizer,
            run_id=run_id,
            task_id=request.task_id,
            session_id=request.session_id,
            worker_type=request.worker_type,
            redactor=request.redactor,
            default_exit_code=exit_code,
            files_changed=files_changed,
            execution_status=execution_status,
            execution_summary=execution_summary,
        )
    except Exception as exc:
        logger.warning(
            "Agent event normalization failed: %s",
            exc,
            extra={"session_id": request.session_id, "task_id": request.task_id},
        )
        return [], None

    if normalized_events:
        _persist_normalized_events_artifact(normalized_events, artifact_root, artifacts)
        return normalized_events, stats

    return [], stats


def _collect_native_agent_results(
    request: NativeAgentRunRequest,
    completed: subprocess.CompletedProcess[str],
    repo_path: Path,  # type: ignore[name-defined]
    base_git_ref: str | None,
    command_text: str,
    started_at: float,
    artifact_root: Path,  # type: ignore[name-defined]
    events_path: Path | None,  # type: ignore[name-defined]
    provider_log_path: Path | None,  # type: ignore[name-defined]
    final_message_path: Path | None,  # type: ignore[name-defined]
) -> NativeAgentRunResult:
    """Collect artifacts, determine status, and finalize the result."""
    stdout_text = completed.stdout or ""
    stderr_text = completed.stderr or ""
    artifacts: list[ArtifactReference] = []
    friction_reports: list[dict[str, Any]] = []

    try:
        artifacts, final_message, files_changed, diff_text = _build_native_agent_artifacts(
            request,
            repo_path,
            base_git_ref,
            artifact_root,
            events_path,
            provider_log_path,
            final_message_path,
            stdout_text,
            stderr_text,
        )

        status, summary, friction_reports = _determine_exit_status(
            completed.returncode,
            final_message,
            stderr_text,
            stdout_text,
            request.require_observable_result,
        )

        normalized_events, normalization_stats = _process_native_agent_events(
            request,
            artifact_root=artifact_root,
            events_path=events_path,
            stdout_text=stdout_text,
            files_changed=files_changed,
            exit_code=completed.returncode,
            artifacts=artifacts,
            execution_status=status,
            execution_summary=summary,
        )

        terminal_event = normalized_events[-1] if normalized_events else None
        if isinstance(terminal_event, AgentFailed) and status == "success":
            status = "failure" if terminal_event.failure_kind == "task_failure" else "error"
            if terminal_event.failure_summary:
                summary = terminal_event.failure_summary
            final_message = None

        json_payload, json_payload_source, json_payload_rejected_reason = (
            _extract_business_json_payload(
                final_message=final_message,
                stdout_text=stdout_text,
                response_format=request.response_format,
                response_schema=request.response_schema,
            )
        )

        return _finalize_native_agent_run(
            request=request,
            status=status,
            summary=summary,
            command_text=command_text,
            started_at=started_at,
            timed_out=False,
            exit_code=completed.returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            final_message=final_message,
            diff_text=diff_text,
            files_changed=files_changed,
            artifacts=artifacts,
            json_payload=json_payload,
            json_payload_source=json_payload_source,
            json_payload_rejected_reason=json_payload_rejected_reason,
            friction_reports=friction_reports,
            normalized_events=normalized_events,
            normalization_stats=normalization_stats,
        )
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, AttributeError) as exc:
        logger.debug("Failed while collecting artifacts: %s", exc)
        logger.exception(
            "Native agent runner failed while collecting artifacts or metadata.",
            extra={
                "command": command_text,
                "exit_code": completed.returncode if completed else None,
            },
        )
        friction_reports.append(
            _build_friction_report_dict(
                source="orchestrator",
                description=f"Native agent runner failed while collecting artifacts: {exc}",
                impact="blocked",
                context={"error_type": type(exc).__name__, "error": str(exc)},
            )
        )
        return _finalize_native_agent_run(
            request=request,
            status="error",
            summary=f"Native agent runner failed while collecting artifacts: {exc}",
            command_text=command_text,
            started_at=started_at,
            timed_out=False,
            exit_code=completed.returncode if completed else None,
            stdout=stdout_text,
            stderr=stderr_text,
            artifacts=artifacts,
            friction_reports=friction_reports,
        )


def _setup_native_agent_paths(
    request: NativeAgentRunRequest,
) -> tuple[Path, Path | None, Path | None, Path | None, Path]:  # type: ignore[name-defined]
    repo_path = request.repo_path.expanduser().resolve()
    workspace_path = request.workspace_path.expanduser().resolve()
    final_message_path = (
        request.final_message_path.expanduser().resolve()
        if request.final_message_path is not None
        else None
    )
    events_path = request.events_path.expanduser().resolve() if request.events_path else None
    provider_log_path = (
        request.provider_log_path.expanduser().resolve() if request.provider_log_path else None
    )
    artifact_root = (
        request.artifact_root.expanduser().resolve()
        if request.artifact_root
        else (
            (
                node_run_root(workspace_path, request.scratch_namespace) / "native-agent-runner"
                if request.scratch_namespace
                else workspace_path / DEFAULT_NATIVE_AGENT_ARTIFACTS_DIR
            )
            / f"run-{int(time.time() * 1000)}-{time.monotonic_ns()}"
        )
    )
    artifact_root.mkdir(parents=True, exist_ok=True)
    return repo_path, final_message_path, events_path, provider_log_path, artifact_root


def _capture_git_head(repo_path: Path, *, timeout_seconds: int) -> str | None:
    """Return the current HEAD ref for baseline diffing when the workspace is a git repo."""
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--verify", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("Native agent runner failed to capture starting git HEAD.", exc_info=True)
        return None
    if completed.returncode != 0:
        logger.info(
            "Native agent runner skipped baseline diff capture because HEAD is unavailable.",
            extra={"exit_code": completed.returncode},
        )
        return None
    return completed.stdout.strip() or None


def run_native_agent(request: NativeAgentRunRequest) -> NativeAgentRunResult:
    """Run one native-agent CLI command and capture stable worker-facing outputs."""

    if not request.command:
        raise ValueError("NativeAgentRunRequest.command must include at least one argv token.")

    repo_path, final_message_path, events_path, provider_log_path, artifact_root = (
        _setup_native_agent_paths(request)
    )

    read_only_snapshot: ReadOnlyWorkspaceSnapshot | None = None
    if request.read_only_workspace:
        try:
            read_only_snapshot = capture_read_only_workspace_snapshot(repo_path)
        except ReadOnlySnapshotError as exc:
            logger.error("Read-only native execution snapshot failed before invocation: %s", exc)
            return _finalize_native_agent_run(
                request=request,
                status="error",
                summary=f"READ_ONLY_SNAPSHOT_UNAVAILABLE: {exc}",
                command_text=_sanitize_run_command(shlex.join(request.command), request),
                started_at=time.perf_counter(),
                timed_out=False,
                friction_reports=[
                    _build_friction_report_dict(
                        source="sandbox",
                        description=(
                            "Read-only native execution could not capture its starting "
                            "workspace state."
                        ),
                        impact="blocked",
                        context={"error_type": type(exc).__name__},
                    )
                ],
            )

    base_git_ref = _capture_git_head(
        repo_path,
        timeout_seconds=request.changed_files_timeout_seconds,
    )
    command_text = _sanitize_run_command(shlex.join(request.command), request)
    started_at = time.perf_counter()
    with start_optional_span(
        tracer_name="workers.native_agent_runner",
        span_name="native_agent_run",
        attributes=with_span_kind(SPAN_KIND_AGENT),
        task_id=request.task_id,
        session_id=request.session_id,
    ):
        _record_span_data(
            input_data=request.prompt,
            redactor=request.redactor,
        )
        set_current_span_attribute(
            NATIVE_AGENT_COMMAND_ATTRIBUTE,
            sanitize_command(command_text, request.redactor),
        )

        try:
            result_or_completed = _execute_native_agent_subprocess(
                request=request,
                repo_path=repo_path,
                command_text=command_text,
                started_at=started_at,
                artifact_root=artifact_root,
                events_path=events_path,
                provider_log_path=provider_log_path,
            )
        except OSError as exc:
            result = _finalize_native_agent_run(
                request=request,
                status="error",
                summary=(f"Native agent command could not start `{request.command[0]}`: {exc}"),
                command_text=command_text,
                started_at=started_at,
                timed_out=False,
            )
        else:
            if isinstance(result_or_completed, NativeAgentRunResult):
                result = result_or_completed
            else:
                completed, termination_reason = result_or_completed
                if completed is None:
                    # Should be unreachable if the loop exited via break
                    result = _finalize_native_agent_run(
                        request=request,
                        status="error",
                        summary="Native agent runner failed unexpectedly (process result missing).",
                        command_text=command_text,
                        started_at=started_at,
                        timed_out=False,
                    )
                else:
                    result = _collect_native_agent_results(
                        request=request,
                        completed=completed,
                        repo_path=repo_path,
                        base_git_ref=base_git_ref,
                        command_text=command_text,
                        started_at=started_at,
                        artifact_root=artifact_root,
                        events_path=events_path,
                        provider_log_path=provider_log_path,
                        final_message_path=final_message_path,
                    )
                    result.termination_reason = termination_reason  # type: ignore[assignment]
        if read_only_snapshot is not None:
            return _apply_read_only_snapshot_result(result, read_only_snapshot, repo_path)
        return result
