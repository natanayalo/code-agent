"""Gemini CLI worker backed by the shared CLI runtime."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from apps.observability import set_span_status_from_outcome
from db.enums import WorkerRuntimeMode
from sandbox import DockerSandboxContainer, WorkspaceHandle
from sandbox.redact import SecretRedactor
from sandbox.scratch import node_agent_home
from tools import ToolPermissionLevel
from workers.adapter_utils import build_failure_summary, format_native_run_summary
from workers.antigravity_cli_adapter import AntigravityCliRuntimeAdapter
from workers.antigravity_cli_worker_native import (
    AntigravityCommandConfig,
    antigravity_permission_boundary_result,
    antigravity_permission_denied,
    build_antigravity_native_command,
    is_antigravity_native_adapter,
)
from workers.antigravity_event_normalizer import AntigravityStreamNormalizer
from workers.antigravity_usage import AntigravityUsageObserver
from workers.base import (
    ArtifactReference,
    FailureKind,
    ModelExecutionMetadata,
    WorkerCommand,
    WorkerRequest,
    WorkerResult,
)
from workers.cli_adapter_utils import build_worker_result, requested_permission_for_failure
from workers.cli_runtime import (
    CliRuntimeExecutionResult,
    CliRuntimeSettings,
    ShellSessionProtocol,
)
from workers.failure_taxonomy import classify_failure_kind
from workers.model_config import stamp_native_agent_model_execution
from workers.native_agent_models import NativeAgentRunResult
from workers.native_agent_runner import (
    NativeAgentRunRequest,
    run_native_agent,
)
from workers.post_run_lint import apply_native_post_run_lint, post_run_lint_worker_commands
from workers.prompt import build_effective_system_prompt
from workers.prompt_memory import native_memory_delivery_receipt
from workers.review import ReviewResult
from workers.usage_common import build_fallback_attempt_usage, enrich_attempt_usages_duration

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_NATIVE_SANDBOX_ENABLED = True
DEFAULT_GEMINI_NATIVE_APPROVAL_MODE = "default"


@dataclass
class _RuntimeSetup:
    """Container/session/runtime context prepared before entering the CLI loop."""

    container: DockerSandboxContainer
    session: ShellSessionProtocol
    runtime_settings: CliRuntimeSettings
    granted_permission: ToolPermissionLevel
    expects_changed_files: bool
    fallback_command_template: str | None
    system_prompt: str


@dataclass
class _RuntimeExecutionPhase:
    """Outputs captured from runtime execution and post-processing phases."""

    execution: CliRuntimeExecutionResult
    files_changed: list[str]
    lint_format_result: dict[str, object] | None
    lint_format_artifacts: list[ArtifactReference]
    review_result: ReviewResult | None


def _slugify(value: str) -> str:
    """Create a filesystem-safe slug for sandbox bookkeeping."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:48] or "task"


def _workspace_task_id(request: WorkerRequest) -> str:
    """Build a readable workspace task identifier from the worker request."""
    if request.task_id:
        return request.task_id
    source = request.session_id or request.task_text
    return f"gemini-cli-{_slugify(source)}"


def _is_gemini_api_key_secret(definition: Any | None) -> bool:
    """Identify API-key references from broker-owned secret metadata."""
    return bool(
        definition
        and (
            getattr(definition, "name", None) == "GEMINI_API_KEY"
            or getattr(definition, "source_key", None) == "GEMINI_API_KEY"
            or getattr(definition, "destination_env_var", None) == "GEMINI_API_KEY"
        )
    )


def _workspace_artifacts(workspace: WorkspaceHandle) -> list[ArtifactReference]:
    """Build the default artifact references for a retained workspace."""
    return [
        ArtifactReference(
            name="workspace",
            uri=workspace.workspace_path.as_uri(),
            artifact_type="workspace",
        )
    ]


def _native_gemini_home(workspace_path: Path, scratch_namespace: str | None) -> Path:
    agent_home = (
        node_agent_home(workspace_path, scratch_namespace)
        if scratch_namespace
        else workspace_path / ".agent_home"
    )
    return agent_home / ".gemini"


def _antigravity_provider_dir(adapter: AntigravityCliRuntimeAdapter) -> Path:
    """Find the trusted AGY token directory without loading generic Gemini OAuth."""
    from sandbox.provider_bootstrap import resolve_antigravity_provider_dir

    return resolve_antigravity_provider_dir(adapter_env=adapter.env)


def _register_antigravity_token_fields(redactor: SecretRedactor, token: str) -> None:
    """Redact nested AGY OAuth values in addition to the staged file payload."""
    try:
        payload = json.loads(token)
    except (TypeError, json.JSONDecodeError):
        return
    token_fields = payload.get("token") if isinstance(payload, dict) else None
    if not isinstance(token_fields, dict):
        return
    for field_name in ("access_token", "refresh_token"):
        value = token_fields.get(field_name)
        if isinstance(value, str) and value:
            redactor.register(value)


def _prepare_workspace_gemini_home(
    *,
    workspace_path: Path,
    source_gemini_home: Path | None = None,
) -> None:
    """Best-effort sync of Gemini auth/config into isolated workspace HOME."""
    candidates: list[Path] = []
    if source_gemini_home is not None:
        candidates.append(source_gemini_home)
    env_gemini_home = os.environ.get("GEMINI_HOME")
    if env_gemini_home:
        candidates.append(Path(env_gemini_home))
    try:
        candidates.append(Path.home() / ".gemini")
    except Exception:
        pass
    candidates.append(Path("/root/.gemini"))

    resolved_source: Path | None = None
    for candidate in candidates:
        expanded = candidate.expanduser()
        try:
            if expanded.exists() and expanded.is_dir():
                resolved_source = expanded
                break
        except OSError:  # pragma: no cover
            continue

    if resolved_source is None:
        return

    agent_home = workspace_path / ".agent_home"
    agent_home.mkdir(parents=True, exist_ok=True)
    target = agent_home / ".gemini"
    target_settings = target / "settings.json"
    if target.exists() or target.is_symlink():
        # Repair stale or partial workspace state: if the auth settings file is
        # missing, refresh the target from the resolved source.
        if target_settings.exists():
            try:
                if not target.is_symlink() or os.readlink(target) == str(resolved_source):
                    return
            except OSError:  # pragma: no cover
                pass
        try:
            if target.is_symlink() or target.is_file():
                target.unlink()
            else:
                shutil.rmtree(target)
        except OSError:  # pragma: no cover
            logger.warning(
                "Failed to reset stale workspace Gemini home before sync",
                extra={"target": str(target)},
                exc_info=True,
            )
            return

    try:
        target.symlink_to(resolved_source, target_is_directory=True)
        return
    except OSError:  # pragma: no cover
        logger.info(
            "Falling back to copy for workspace Gemini home sync",
            extra={"source": str(resolved_source), "target": str(target)},
        )

    try:
        shutil.copytree(resolved_source, target)
    except OSError:  # pragma: no cover
        logger.warning(
            "Failed to sync Gemini home into workspace agent home",
            extra={"source": str(resolved_source), "target": str(target)},
            exc_info=True,
        )


def _apply_cleanup_outcome(result: WorkerResult, *, workspace_deleted: bool) -> WorkerResult:
    """Keep the reported result aligned with the final workspace state."""
    if not workspace_deleted:
        return result

    summary = (
        f"{result.summary.rstrip('.')} Workspace cleaned up per policy."
        if result.summary
        else "GeminiCliWorker cleaned up the workspace per policy."
    )
    return result.model_copy(
        update={
            "summary": summary,
            "artifacts": [],
            "next_action_hint": None,
        }
    )


def _next_action_hint(execution: CliRuntimeExecutionResult) -> str:
    """Return the best follow-up hint for a retained workspace."""
    if execution.stop_reason == "permission_required":
        return "request_higher_permission"
    if execution.stop_reason in {
        "max_iterations",
        "worker_timeout",
        "budget_exceeded",
        "stalled_in_inspection",
        "exploration_exhausted",
        "no_progress_before_budget",
    }:
        return "increase_budget_or_reduce_scope"
    if execution.stop_reason == "context_window":
        return "reduce_context_or_scope"
    if execution.stop_reason == "adapter_error":
        return "inspect_worker_configuration"
    return "inspect_workspace_artifacts"


def _worker_result_from_execution(
    workspace: WorkspaceHandle,
    execution: CliRuntimeExecutionResult,
    *,
    files_changed: list[str],
    post_run_lint_format: dict[str, object] | None = None,
    review_result: ReviewResult | None = None,
    diff_text: str | None = None,
    artifacts: list[ArtifactReference] | None = None,
) -> WorkerResult:
    """Map the shared CLI runtime output into the worker contract."""
    requested_permission = (
        execution.permission_decision.required_permission.value
        if execution.permission_decision is not None
        else None
    )
    budget_usage = execution.budget_ledger.model_dump(mode="json")
    if post_run_lint_format is not None:
        budget_usage["post_run_lint_format"] = post_run_lint_format
    return build_worker_result(
        execution=execution,
        files_changed=files_changed,
        requested_permission=requested_permission,
        post_run_lint_format=post_run_lint_format,
        review_result=review_result,
        diff_text=diff_text,
        artifacts=[*_workspace_artifacts(workspace), *(artifacts or [])],
        next_action_hint=_next_action_hint(execution),
        workspace_id=workspace.workspace_id,
    )


def _workspace_error_result(
    *,
    request: WorkerRequest,
    workspace: WorkspaceHandle,
    workspace_task_id: str,
    exc: Exception,
    summary_prefix: str,
    next_action_hint: str,
) -> WorkerResult:
    """Log a workspace-scoped failure and map it into the worker contract."""
    logger.exception(
        "Gemini CLI worker failed inside a provisioned workspace",
        extra={
            "session_id": request.session_id,
            "workspace_id": workspace.workspace_id,
            "workspace_task_id": workspace_task_id,
        },
    )
    return WorkerResult(
        status="error",
        summary=f"{summary_prefix}: {exc}",
        failure_kind="sandbox_infra",
        artifacts=_workspace_artifacts(workspace),
        next_action_hint=next_action_hint,
    )


class GeminiCliWorkerNativeMixin:
    """Extracted mixin methods for Gemini CLI worker."""

    def _is_antigravity_native_adapter(self) -> bool:
        """Return whether this worker is backed by the Antigravity CLI adapter."""
        return is_antigravity_native_adapter(getattr(self, "runtime_adapter", None))

    def _build_native_command(
        self,
        *,
        request: WorkerRequest,
        runtime_mode: WorkerRuntimeMode,
    ) -> list[str]:
        """Build a one-shot Gemini headless command for native-agent mode."""
        executable = getattr(self.runtime_adapter, "executable", "gemini")  # type: ignore[attr-defined]
        model = getattr(self.runtime_adapter, "model", None)  # type: ignore[attr-defined]
        read_only_requested = request.read_only or bool(request.constraints.get("read_only"))
        is_native = runtime_mode == WorkerRuntimeMode.NATIVE_AGENT
        approval_mode = (
            "plan"
            if read_only_requested
            else ("yolo" if is_native else DEFAULT_GEMINI_NATIVE_APPROVAL_MODE)
        )
        command = [
            executable,
            "--output-format",
            request.response_format if request.response_format == "json" else "text",
            "--approval-mode",
            approval_mode,
        ]
        if model:
            command.extend(["--model", str(model)])
        if (
            getattr(self, "native_sandbox_enabled", True)
            and runtime_mode == WorkerRuntimeMode.NATIVE_AGENT
        ):
            command.append("--sandbox")
        return command

    def _build_native_prompt(
        self, *, system_prompt: str, request: WorkerRequest, runtime_mode: WorkerRuntimeMode
    ) -> str:
        """Build the native-agent prompt packet for one-shot Gemini execution."""
        task_text = request.task_text.strip()
        delivery_mode = (request.task_spec or {}).get("delivery_mode", "workspace")
        is_read_only = delivery_mode == "summary"
        output_instructions = (
            "Return a comprehensive summary of your findings and any recommendations."
            if is_read_only
            else (
                "Return a concise final summary of what changed, verification performed, "
                "and any remaining blocker."
            )
        )
        if request.response_schema:
            schema_json = json.dumps(request.response_schema, indent=2)
            output_instructions = (
                "Return exactly one JSON object that strictly matches this JSON schema:\n"
                f"{schema_json}\n"
                "Do not include markdown fences, explanatory prose, or extra keys."
            )

        role_instructions = ""
        if runtime_mode == WorkerRuntimeMode.REVIEWER_ONLY:
            role_instructions = (
                "## Specialist Role: Reviewer\n"
                "You are operating as a dedicated code reviewer. Focus on qualitative "
                "assessment, correctness, and architectural alignment. Do not perform "
                "implementation unless strictly required to verify a finding."
            )
        elif runtime_mode == WorkerRuntimeMode.PLANNER_ONLY:
            role_instructions = (
                "## Specialist Role: Planner\n"
                "You are operating as a dedicated task planner. Your goal is to break "
                "down the request into actionable steps. Do not execute the changes; "
                "provide the blueprint."
            )

        sections = [
            system_prompt.strip(),
            role_instructions,
            "## Native Execution Task",
            task_text,
            "## Output",
            output_instructions,
        ]
        return "\n\n".join(section for section in sections if section.strip())

    def _native_next_action_hint(self, native_result: NativeAgentRunResult) -> str:
        """Map native run outcomes to follow-up hints."""
        if native_result.timed_out:
            return "increase_budget_or_reduce_scope"
        if (
            self._is_antigravity_native_adapter()
            and self._native_failure_kind(native_result) == "permission_denied"
        ):
            return "request_higher_permission"
        if native_result.status == "error":
            return "inspect_worker_configuration"
        return "inspect_workspace_artifacts"

    def _native_failure_kind(self, native_result: NativeAgentRunResult) -> FailureKind | None:
        """Classify failure kind for native-agent outcomes."""
        if native_result.status == "success":
            return None
        if "READ_ONLY_VIOLATION" in native_result.summary:
            return "read_only_violation"
        if native_result.timed_out:
            return "timeout"

        summary = build_failure_summary(
            summary=format_native_run_summary(native_result),
            final_message=native_result.final_message,
        )
        if self._is_antigravity_native_adapter():
            if antigravity_permission_denied(summary):
                return "permission_denied"

        classified = classify_failure_kind(
            status=native_result.status,
            summary=summary,
            final_message=native_result.final_message,
            commands_run=[
                WorkerCommand(
                    command=native_result.command,
                    exit_code=native_result.exit_code,
                    duration_seconds=native_result.duration_seconds,
                )
            ],
        )
        if classified == "unknown" and native_result.status == "error":
            return "provider_error"
        return classified

    def _native_run_env(self) -> dict[str, str] | None:
        """Build native run env with explicit sandbox/no-network defaults when possible."""
        base_env = dict(getattr(self.runtime_adapter, "env", {}) or {})  # type: ignore[attr-defined]
        if getattr(self, "native_sandbox_enabled", True):
            base_env.setdefault("GEMINI_SANDBOX", "true")
            # On macOS seatbelt, prefer the no-network profile unless explicitly overridden.
            base_env.setdefault("SEATBELT_PROFILE", "permissive-closed")
        return base_env or None

    def _build_native_agent_run_request(
        self,
        request: WorkerRequest,
        *,
        workspace: WorkspaceHandle,
        runtime_settings: CliRuntimeSettings,
        runtime_mode: WorkerRuntimeMode,
        system_prompt_override: str | None,
    ) -> tuple[NativeAgentRunRequest, dict[str, Any]]:
        """Build a provider-specific native-agent runner request."""
        system_prompt = build_effective_system_prompt(
            request,
            workspace.repo_path,
            system_prompt_override=system_prompt_override,
            tool_registry=self.tool_registry,  # type: ignore[attr-defined]
        )
        prompt = self._build_native_prompt(
            system_prompt=system_prompt, request=request, runtime_mode=runtime_mode
        )
        memory_delivery = native_memory_delivery_receipt(
            request, system_prompt=system_prompt, native_prompt=prompt
        )
        events_path: Path | None = None
        normalizer: AntigravityStreamNormalizer | None = None
        provider_log_path: Path | None = None
        artifact_root: Path | None = None
        command_redactions: list[str] = []
        stdin_prompt = True
        native_env = self._native_run_env()
        provider_metadata: dict[str, Any] = {}
        if self._is_antigravity_native_adapter():
            adapter = getattr(self, "runtime_adapter", None)
            if not isinstance(adapter, AntigravityCliRuntimeAdapter):
                raise TypeError("Antigravity native run requires AntigravityCliRuntimeAdapter.")
            config = AntigravityCommandConfig(
                adapter=adapter,
                workspace=workspace,
                request=request,
                prompt=prompt,
                runtime_settings=runtime_settings,
                native_sandbox_enabled=getattr(self, "native_sandbox_enabled", True),
            )
            command, provider_log_path, provider_metadata = build_antigravity_native_command(config)
            artifact_root = provider_log_path.parent
            if getattr(self, "native_event_capture_enabled", False):
                command.extend(["--output-format", "stream-json"])
                normalizer = AntigravityStreamNormalizer()
            command_redactions.append(prompt)
            stdin_prompt = False
            native_env = dict(native_env or {})
            native_env["GEMINI_HOME"] = str(
                _native_gemini_home(workspace.workspace_path, request.scratch_namespace)
            )
        else:
            command = self._build_native_command(
                request=request,
                runtime_mode=runtime_mode,
            )
            # Legacy Gemini runs do not participate in Antigravity model resolution.
            # Record truthful metadata only if explicit model is on adapter;
            # otherwise leave model_execution empty for unconfigured legacy runs.
            adapter = getattr(self, "runtime_adapter", None)
            legacy_model = getattr(adapter, "model", None)
            if legacy_model:
                model_exec = ModelExecutionMetadata(
                    provider="gemini",
                    model=str(legacy_model),
                    reasoning_effort=None,
                    requested_model=None,
                    requested_reasoning_effort=None,
                    model_source="environment",
                    reasoning_effort_source=None,
                )
                provider_metadata["model"] = model_exec.model
                provider_metadata["reasoning_effort"] = None
                provider_metadata["model_source"] = model_exec.model_source
                provider_metadata["reasoning_effort_source"] = None
                provider_metadata["model_execution"] = model_exec.model_dump(mode="json")
        task_id = request.task_id or request.session_id or "local"
        if hasattr(self, "ephemeral_store") and self.ephemeral_store is not None:
            self.ephemeral_store.refresh_task_ttl(task_id)

        import os

        from sandbox.capability import (
            CapabilityGrantFactory,
            FileSystemAccessPolicy,
            NetworkEgressPolicy,
            validate_grant_for_execution,
        )
        from sandbox.provider_bootstrap import ProviderBootstrapLoader
        from sandbox.secrets import (
            SecretExposurePolicy,
            SecretRef,
            SecretRegistry,
            SecretResolver,
            SecretScope,
            create_authoritative_secret_registry,
        )
        from sandbox.trusted_context import TrustedSandboxExecutionContext

        injected_registry = getattr(self, "secret_registry", None)
        base_registry = (
            injected_registry
            if injected_registry is not None
            else create_authoritative_secret_registry(
                getattr(self, "secret_env", None) or os.environ
            )
        )
        registry = SecretRegistry(
            definitions=list(base_registry),
            ephemeral_store=getattr(self, "ephemeral_store", None),
            task_id=task_id,
        )
        if self._is_antigravity_native_adapter():
            adapter = getattr(self, "runtime_adapter", None)
            if not isinstance(adapter, AntigravityCliRuntimeAdapter):
                raise TypeError("Antigravity native run requires AntigravityCliRuntimeAdapter.")
            bootstrap = ProviderBootstrapLoader.load_antigravity(_antigravity_provider_dir(adapter))
        else:
            provider_dir = Path(
                os.environ.get("CODE_AGENT_GEMINI_AUTH_DIR", Path.home() / ".gemini")
            )
            try:
                if not provider_dir.exists() and Path("/root/.gemini").exists():
                    provider_dir = Path("/root/.gemini")
            except OSError:  # pragma: no cover
                pass
            has_api_key = "GEMINI_API_KEY" in request.secrets or any(
                _is_gemini_api_key_secret(registry.get(ref.name, task_id=task_id))
                for ref in request.secret_refs or ()
            )
            bootstrap = ProviderBootstrapLoader.load(
                provider_dir,
                provider="gemini",
                has_api_key=has_api_key,
            )
        for d in bootstrap.definitions:
            if d.name not in registry:
                registry.register(d)

        sandbox_refs: list[SecretRef] = []
        for ref in request.secret_refs or ():
            definition = registry.get(ref.name, task_id=task_id)
            if definition and definition.exposure_policy in (
                SecretExposurePolicy.SANDBOX_ENV,
                SecretExposurePolicy.SANDBOX_FILE,
            ):
                sandbox_refs.append(ref)

        for d in bootstrap.definitions:
            sandbox_refs.append(SecretRef(name=d.name))

        has_api_key = "GEMINI_API_KEY" in request.secrets or any(
            _is_gemini_api_key_secret(registry.get(ref.name, task_id=task_id))
            for ref in request.secret_refs or ()
        )
        from sandbox.provider_hosts import (
            ANTIGRAVITY_OAUTH_HOSTS,
            GEMINI_API_KEY_HOSTS,
            GEMINI_OAUTH_HOSTS,
        )

        allowed_hosts = GEMINI_API_KEY_HOSTS if has_api_key else GEMINI_OAUTH_HOSTS
        if self._is_antigravity_native_adapter():
            allowed_hosts = ANTIGRAVITY_OAUTH_HOSTS

        grant = CapabilityGrantFactory(registry).create_grant(
            network=NetworkEgressPolicy.ALLOWLISTED_HOSTS,
            filesystem=FileSystemAccessPolicy.READ_ONLY
            if request.read_only
            else FileSystemAccessPolicy.WORKSPACE_WRITE,
            allowed_secret_refs=tuple(sandbox_refs),
            granted_secret_scopes=frozenset(
                [SecretScope.PROVIDER_AUTH, SecretScope.GIT_PUSH, SecretScope.CUSTOM]
            ),
            allowed_egress_hosts=allowed_hosts,
        )

        validate_grant_for_execution(grant, secret_registry=registry)

        secret_env = getattr(self, "secret_env", None)
        if secret_env is None:
            secret_env = os.environ

        resolver = SecretResolver(
            registry,
            env=secret_env,
            file_store=bootstrap.file_store,
            ephemeral_store=getattr(self, "ephemeral_store", None),
            task_id=task_id,
        )

        redactor = SecretRedactor(list((request.secrets or {}).values()))
        for ref in sandbox_refs:
            resolved = resolver.resolve_for_sandbox(ref, grant)
            resolved_value = resolved.reveal_secret_value()
            redactor.register(resolved_value)
            if ref.name == "antigravity_oauth_token":
                _register_antigravity_token_fields(redactor, resolved_value)

        context = TrustedSandboxExecutionContext(
            grant=grant, task_id=task_id, secret_resolver=resolver, provider_bootstrap=bootstrap
        )

        return (
            NativeAgentRunRequest(
                command=command,
                prompt=prompt,
                repo_path=workspace.repo_path,
                workspace_path=workspace.workspace_path,
                scratch_namespace=request.scratch_namespace,
                artifact_root=artifact_root,
                timeout_seconds=runtime_settings.worker_timeout_seconds,
                diff_timeout_seconds=runtime_settings.command_timeout_seconds,
                changed_files_timeout_seconds=runtime_settings.command_timeout_seconds,
                env=native_env,
                events_path=events_path,
                provider_log_path=provider_log_path,
                collect_diff=True,
                collect_changed_files=True,
                task_id=task_id,
                session_id=request.session_id,
                redactor=redactor,
                stdin_prompt=stdin_prompt,
                command_redactions=command_redactions,
                response_format=request.response_format,
                response_schema=request.response_schema,
                normalizer=normalizer,
                worker_type="antigravity",
                read_only_workspace=request.read_only or bool(request.constraints.get("read_only")),
                context=context,
            ),
            {**provider_metadata, "memory_delivery": memory_delivery},
        )

    def _execute_native_runtime(
        self,
        request: WorkerRequest,
        *,
        workspace: WorkspaceHandle,
        runtime_settings: CliRuntimeSettings,
        runtime_mode: WorkerRuntimeMode,
        system_prompt_override: str | None,
        cancel_token: Callable[[], bool] | None,
    ) -> WorkerResult:
        """Execute one native-agent Gemini run and map it into WorkerResult."""
        if permission_result := antigravity_permission_boundary_result(
            getattr(self, "runtime_adapter", None), request
        ):
            return permission_result
        if cancel_token and cancel_token():
            cancelled_res = WorkerResult(
                status="error",
                summary="Gemini native-agent run was cancelled before execution.",
                failure_kind="timeout",
                artifacts=_workspace_artifacts(workspace),
                next_action_hint="inspect_workspace_artifacts",
            )
            model_exec_fn = getattr(self, "_resolve_request_model_execution", None)
            model_exec = model_exec_fn(request) if model_exec_fn else request.model_execution
            return stamp_native_agent_model_execution(
                cancelled_res, model_exec, runtime_mode=runtime_mode
            )

        run_request, provider_metadata = self._build_native_agent_run_request(
            request,
            workspace=workspace,
            runtime_settings=runtime_settings,
            runtime_mode=runtime_mode,
            system_prompt_override=system_prompt_override,
        )
        memory_delivery = provider_metadata["memory_delivery"]
        if not memory_delivery["complete"]:
            logger.error(
                "Gemini native execution blocked because accepted memory was not delivered",
                extra={"session_id": request.session_id, "memory_delivery": memory_delivery},
            )
            return WorkerResult(
                status="error",
                summary="Accepted memory was not delivered to the native worker prompt.",
                failure_kind="incomplete_delivery",
                budget_usage={
                    "runtime_mode": runtime_mode.value,
                    "native_agent": provider_metadata,
                    "attempt_usages": [
                        build_fallback_attempt_usage(
                            request,
                            worker_type="antigravity",
                            model=provider_metadata.get("model"),
                            reasoning_effort=provider_metadata.get("reasoning_effort"),
                            termination_reason="incomplete_delivery",
                            exit_code=None,
                        )
                    ],
                },
                artifacts=_workspace_artifacts(workspace),
                next_action_hint="inspect_worker_configuration",
                model_execution=provider_metadata.get("model_execution"),
            )
        run_request = replace(run_request, cancel_requested=cancel_token)
        native_result, attempt_usages = self._run_native_with_usage(
            request, run_request, provider_metadata
        )
        post_run_lint_format = apply_native_post_run_lint(
            sandbox_adapter=getattr(self, "sandbox_adapter", None),
            request=request,
            workspace=workspace,
            read_only_workspace=run_request.read_only_workspace,
            native_result=native_result,
            timeout_seconds=runtime_settings.command_timeout_seconds,
            cancel_token=cancel_token,
        )
        return self._build_worker_result_from_native_run(
            workspace,
            native_result,
            runtime_mode,
            cancel_token,
            provider_metadata,
            post_run_lint_format=post_run_lint_format,
            attempt_usages=attempt_usages,
        )

    def _run_native_with_usage(
        self,
        request: WorkerRequest,
        run_request: NativeAgentRunRequest,
        provider_metadata: dict[str, Any],
    ) -> tuple[NativeAgentRunResult, list[dict[str, Any]]]:
        usage_observer = AntigravityUsageObserver(
            request,
            model=provider_metadata.get("model"),
            reasoning_effort=provider_metadata.get("reasoning_effort"),
        )
        native_result = run_native_agent(
            replace(run_request, observe_stdout=usage_observer.observe_stdout)
        )
        if not usage_observer.attempts:
            usage_observer.observe(
                native_result.stdout, native_result.termination_reason, native_result.exit_code
            )
        return native_result, enrich_attempt_usages_duration(
            usage_observer.attempts, native_result.duration_seconds
        )

    def _build_worker_result_from_native_run(
        self,
        workspace: WorkspaceHandle,
        native_result: NativeAgentRunResult,
        runtime_mode: WorkerRuntimeMode,
        cancel_token: Callable[[], bool] | None,
        provider_metadata: dict[str, Any] | None = None,
        post_run_lint_format: dict[str, Any] | None = None,
        attempt_usages: list[dict[str, Any]] | None = None,
    ) -> WorkerResult:
        summary = build_failure_summary(
            summary=format_native_run_summary(native_result),
            final_message=native_result.final_message,
        )
        failure_kind = self._native_failure_kind(native_result)
        resolved_attempts = attempt_usages or []
        result = WorkerResult(
            status=native_result.status,
            summary=summary,
            failure_kind=failure_kind,
            requested_permission=requested_permission_for_failure(failure_kind),
            budget_usage={
                "runtime_mode": runtime_mode.value,
                "native_agent": {
                    "duration_seconds": native_result.duration_seconds,
                    "exit_code": native_result.exit_code,
                    "timed_out": native_result.timed_out,
                    "sandbox_enabled": getattr(self, "native_sandbox_enabled", True),
                    **(provider_metadata or {}),
                },
                "attempt_usages": resolved_attempts,
                **(
                    {"post_run_lint_format": post_run_lint_format}
                    if post_run_lint_format is not None
                    else {}
                ),
            },
            commands_run=[
                WorkerCommand(
                    command=native_result.command,
                    exit_code=native_result.exit_code,
                    duration_seconds=native_result.duration_seconds,
                )
            ]
            + post_run_lint_worker_commands(post_run_lint_format),
            files_changed=native_result.files_changed,
            artifacts=[*_workspace_artifacts(workspace), *native_result.artifacts],
            diff_text=native_result.diff_text,
            json_payload=native_result.json_payload,
            friction_reports=native_result.friction_reports,
            next_action_hint=self._native_next_action_hint(native_result),
            stdout=native_result.stdout,
            stderr=native_result.stderr,
            model_execution=(provider_metadata or {}).get("model_execution"),
        )
        if cancel_token and cancel_token():
            result.status = "error"
            result.summary = "Gemini native-agent run was cancelled by the orchestrator timeout."
            result.failure_kind = "timeout"
            for entry in resolved_attempts:
                entry["termination_reason"] = "timeout"
            result.next_action_hint = "inspect_workspace_artifacts"

        set_span_status_from_outcome(result.status, result.summary)
        return result
