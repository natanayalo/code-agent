"""Codex CLI worker backed by the shared CLI runtime."""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from apps.observability import (
    set_span_status_from_outcome,
)
from db.enums import WorkerRuntimeMode
from sandbox import (
    DockerSandboxContainer,
    WorkspaceHandle,
)
from sandbox.native_agent_executor import CODEX_FINAL_MESSAGE_FILENAME
from sandbox.policy import is_in_container
from sandbox.redact import SecretRedactor
from sandbox.scratch import node_run_root
from tools import (
    ToolPermissionLevel,
)
from workers.adapter_utils import build_failure_summary, format_native_run_summary
from workers.base import (
    ArtifactReference,
    FailureKind,
    WorkerCommand,
    WorkerRequest,
    WorkerResult,
)
from workers.cli_adapter_utils import (
    build_worker_result,
    resolve_runtime_mode,
    runtime_mode_not_supported_result,
)
from workers.cli_runtime import (
    CliRuntimeExecutionResult,
    CliRuntimeSettings,
    ShellSessionProtocol,
)
from workers.codex_event_normalizer import CodexStreamNormalizer
from workers.codex_usage import CodexUsageObserver
from workers.failure_taxonomy import classify_failure_kind
from workers.model_config import (
    build_codex_model_cli_args,
    resolve_codex_model_config,
    stamp_native_agent_model_execution,
)
from workers.native_agent_messages import _detect_reason_code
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

DEFAULT_CODEX_NATIVE_SANDBOX_MODE = "workspace-write"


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
    return f"codex-cli-{_slugify(source)}"


def _is_openai_api_key_secret(definition: Any | None) -> bool:
    """Identify API-key references from broker-owned secret metadata."""
    return bool(
        definition
        and (
            getattr(definition, "name", None) == "OPENAI_API_KEY"
            or getattr(definition, "source_key", None) == "OPENAI_API_KEY"
            or getattr(definition, "destination_env_var", None) == "OPENAI_API_KEY"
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


def _cancelled_before_native_execution_result(workspace: WorkspaceHandle) -> WorkerResult:
    """Return the standard result for work cancelled before native execution."""
    return WorkerResult(
        status="error",
        summary="Codex native-agent run was cancelled before execution.",
        failure_kind="timeout",
        artifacts=_workspace_artifacts(workspace),
        next_action_hint="inspect_workspace_artifacts",
    )


def _apply_cleanup_outcome(result: WorkerResult, *, workspace_deleted: bool) -> WorkerResult:
    """Keep the reported result aligned with the final workspace state."""
    if not workspace_deleted:
        return result

    summary = (
        f"{result.summary.rstrip('.')} Workspace cleaned up per policy."
        if result.summary
        else "CodexCliWorker cleaned up the workspace per policy."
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
        "Codex CLI worker failed inside a provisioned workspace",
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


from typing import TYPE_CHECKING  # noqa: E402

if TYPE_CHECKING:
    pass


def _resolve_codex_sandbox_mode(
    *,
    request: WorkerRequest,
    trusted_repo_patterns: Sequence[re.Pattern[str]],
    default_sandbox_mode: str,
    managed_codex: bool,
) -> tuple[str, bool, bool, bool]:
    in_container = is_in_container()
    repo_approved = any(pattern.search(request.repo_url or "") for pattern in trusted_repo_patterns)
    read_only_requested = request.read_only or bool(request.constraints.get("read_only"))
    if in_container and repo_approved and (managed_codex or not read_only_requested):
        # Managed read-only runs rely on the executor's read-only bind mount and
        # private gateway. Bubblewrap cannot create namespaces inside that container.
        sandbox_mode = "danger-full-access"
    elif read_only_requested:
        sandbox_mode = "read-only"
    else:
        sandbox_mode = default_sandbox_mode
    logger.info(
        "Selected Codex native sandbox mode: %s",
        sandbox_mode,
        extra={
            "session_id": request.session_id,
            "in_container": in_container,
            "repo_approved": repo_approved,
            "read_only_requested": read_only_requested,
        },
    )
    return sandbox_mode, in_container, repo_approved, read_only_requested


def _resolve_codex_model_env(worker: Any, adapter_env: Any) -> dict[str, str]:
    """Assemble environment variables for Codex model/stage resolution."""
    secret_env = getattr(worker, "secret_env", None)
    base_env = secret_env if isinstance(secret_env, Mapping) else os.environ
    resolved: dict[str, str] = dict(base_env)
    adapter = getattr(worker, "runtime_adapter", None)
    adapter_model_env = getattr(adapter, "_model_env", None)
    if isinstance(adapter_model_env, Mapping):
        resolved.update(adapter_model_env)
    if isinstance(adapter_env, Mapping):
        resolved.update(adapter_env)
    return resolved


def _build_native_sandbox_metadata(
    *,
    sandbox_mode: str,
    in_container: bool,
    repo_approved: bool,
    read_only_requested: bool,
    model_exec: Any,
) -> dict[str, Any]:
    """Assemble sandbox and model provenance metadata for a native Codex run."""
    return {
        "sandbox_mode": sandbox_mode,
        "in_container": in_container,
        "repo_approved": repo_approved,
        "read_only_requested": read_only_requested,
        "model": model_exec.model,
        "reasoning_effort": model_exec.reasoning_effort,
        "model_source": model_exec.model_source,
        "reasoning_effort_source": model_exec.reasoning_effort_source,
        "model_execution": model_exec.model_dump(mode="json"),
    }


class CodexCliWorkerNativeMixin:
    def _resolve_runtime_mode(self, request: WorkerRequest) -> WorkerRuntimeMode:
        """Resolve effective runtime mode from request override or worker defaults."""
        return resolve_runtime_mode(request, self.default_runtime_mode)  # type: ignore[attr-defined]

    def _runtime_mode_not_supported_result(self, runtime_mode: WorkerRuntimeMode) -> WorkerResult:
        """Return a structured failure for unsupported execution runtime modes."""
        return runtime_mode_not_supported_result(
            "CodexCliWorker", runtime_mode, ["native_agent", "tool_loop"]
        )

    def _managed_codex_login_home(self) -> Path | None:
        from sandbox.codex_lease import managed_codex_login_home

        return managed_codex_login_home()

    def _build_native_command(
        self,
        *,
        workspace: WorkspaceHandle,
        request: WorkerRequest,
        final_message_path: Path,
        runtime_mode: WorkerRuntimeMode,
        managed_codex: bool,
        output_schema_path: Path | None = None,
    ) -> tuple[list[str], dict[str, Any]]:
        """Build a one-shot `codex exec` command for native-agent mode."""
        executable = getattr(self.runtime_adapter, "executable", "codex")  # type: ignore[attr-defined]
        adapter_model = getattr(self.runtime_adapter, "model", None)  # type: ignore[attr-defined]
        adapter_effort = getattr(self.runtime_adapter, "reasoning_effort", None)  # type: ignore[attr-defined]
        adapter_env = getattr(self.runtime_adapter, "env", None)  # type: ignore[attr-defined]
        profile = getattr(self.runtime_adapter, "profile", None)  # type: ignore[attr-defined]

        sandbox_mode, in_container, repo_approved, read_only_requested = (
            _resolve_codex_sandbox_mode(
                request=request,
                trusted_repo_patterns=self.trusted_repo_patterns,  # type: ignore[attr-defined]
                default_sandbox_mode=self.native_sandbox_mode or DEFAULT_CODEX_NATIVE_SANDBOX_MODE,  # type: ignore[attr-defined]
                managed_codex=managed_codex,
            )
        )

        manifest_worker = (request.runtime_manifest or {}).get("worker")
        model_config = resolve_codex_model_config(
            task_constraints=request.constraints,
            manifest_worker=manifest_worker,
            adapter_model=adapter_model,
            adapter_reasoning_effort=adapter_effort,
            env=_resolve_codex_model_env(self, adapter_env),
            task_spec=request.task_spec,
            read_only=read_only_requested,
        )

        model_exec = model_config.to_metadata()
        sandbox_metadata = _build_native_sandbox_metadata(
            sandbox_mode=sandbox_mode,
            in_container=in_container,
            repo_approved=repo_approved,
            read_only_requested=read_only_requested,
            model_exec=model_exec,
        )

        command = [
            executable,
            "exec",
            "--skip-git-repo-check",
            "--sandbox",
            sandbox_mode,
            "--color",
            "never",
            "--output-last-message",
            str(final_message_path),
            "--ephemeral",
            "-C",
            str(workspace.repo_path),
        ]
        command.extend(build_codex_model_cli_args(model_config))
        if profile and not managed_codex:
            command.extend(["--profile", str(profile)])
        if output_schema_path:
            command.extend(["--output-schema", str(output_schema_path)])
        if self.native_event_capture_enabled and runtime_mode == WorkerRuntimeMode.NATIVE_AGENT:  # type: ignore[attr-defined]
            command.append("--json")
        command.append("-")
        return command, sandbox_metadata

    def _build_native_prompt(self, *, system_prompt: str, request: WorkerRequest) -> str:
        """Build the native-agent prompt packet for one-shot Codex execution."""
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
            import json as json_lib

            schema_json = json_lib.dumps(request.response_schema, indent=2)
            output_instructions = (
                "Return exactly one JSON object that strictly matches this JSON schema:\n"
                f"{schema_json}\n"
                "Do not include markdown fences, explanatory prose, or extra keys."
            )

        sections = [
            system_prompt.strip(),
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
        return classify_failure_kind(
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

    def _prepare_native_agent_run_request(
        self,
        request: WorkerRequest,
        workspace: WorkspaceHandle,
        runtime_settings: CliRuntimeSettings,
        runtime_mode: WorkerRuntimeMode,
        system_prompt_override: str | None,
    ) -> tuple[NativeAgentRunRequest, dict[str, Any]]:
        """Build the run request and setup paths for native execution."""
        system_prompt = build_effective_system_prompt(
            request,
            workspace.repo_path,
            system_prompt_override=system_prompt_override,
            tool_registry=self.tool_registry,  # type: ignore[attr-defined]
        )
        node_root = (
            node_run_root(workspace.workspace_path, request.scratch_namespace)
            if request.scratch_namespace
            else workspace.workspace_path / ".code-agent"
        )
        managed_home = self._managed_codex_login_home()
        read_only = request.read_only or bool(request.constraints.get("read_only"))
        node_root.mkdir(parents=True, exist_ok=True)
        artifact_root = node_root / "native-agent-runner" if request.scratch_namespace else None
        output_root = node_root
        if managed_home is not None and (read_only or request.scratch_namespace):
            artifact_root = Path(mkdtemp(prefix="native-agent-runner-", dir=node_root))
            artifact_root.chmod(0o755)
            output_root = artifact_root
        final_message_path = output_root / CODEX_FINAL_MESSAGE_FILENAME
        events_path: Path | None = None
        output_schema_path = (
            output_root / "native-response.schema.json" if request.response_schema else None
        )
        if output_schema_path:
            output_schema_path.write_text(
                json.dumps(request.response_schema, indent=2, sort_keys=True),
                encoding="utf-8",
            )

        command, sandbox_metadata = self._build_native_command(
            workspace=workspace,
            request=request,
            final_message_path=final_message_path,
            runtime_mode=runtime_mode,
            managed_codex=managed_home is not None,
            output_schema_path=output_schema_path,
        )
        if managed_home is not None and "--json" not in command:
            command.insert(-1, "--json")
        native_prompt = self._build_native_prompt(system_prompt=system_prompt, request=request)
        memory_delivery = native_memory_delivery_receipt(
            request, system_prompt=system_prompt, native_prompt=native_prompt
        )
        sandbox_metadata["memory_delivery"] = memory_delivery
        task_id = request.task_id or request.session_id or "local"
        if hasattr(self, "ephemeral_store") and self.ephemeral_store is not None:
            self.ephemeral_store.refresh_task_ttl(task_id)

        from sandbox.capability import (
            CapabilityGrantFactory,
            FileSystemAccessPolicy,
            NetworkEgressPolicy,
            validate_grant_for_execution,
        )
        from sandbox.provider_bootstrap import (
            ProviderBootstrap,
            ProviderBootstrapLoader,
            resolve_codex_provider_dir,
        )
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
        has_api_key = "OPENAI_API_KEY" in request.secrets or any(
            _is_openai_api_key_secret(registry.get(ref.name, task_id=task_id))
            for ref in request.secret_refs or ()
        )
        if managed_home is None:
            provider_dir = resolve_codex_provider_dir(
                adapter_env=getattr(getattr(self, "runtime_adapter", None), "env", None),
                required_file=None if has_api_key else "auth.json",
            )
            bootstrap = ProviderBootstrapLoader.load(
                provider_dir, provider="codex", has_api_key=has_api_key
            )
        else:
            bootstrap = ProviderBootstrap([], {}, {}, ())
        for d in bootstrap.definitions:
            if d.name not in registry:
                registry.register(d)

        sandbox_refs: list[SecretRef] = []
        for ref in request.secret_refs or ():
            definition = registry.get(ref.name, task_id=task_id)
            if (
                definition
                and definition.exposure_policy
                in (
                    SecretExposurePolicy.SANDBOX_ENV,
                    SecretExposurePolicy.SANDBOX_FILE,
                )
                and (managed_home is None or definition.required_scope != SecretScope.PROVIDER_AUTH)
            ):
                sandbox_refs.append(ref)

        for d in bootstrap.definitions:
            sandbox_refs.append(SecretRef(name=d.name))

        has_api_key = "OPENAI_API_KEY" in request.secrets or any(
            _is_openai_api_key_secret(registry.get(ref.name, task_id=task_id))
            for ref in request.secret_refs or ()
        )
        from sandbox.provider_hosts import CODEX_API_KEY_HOSTS, CODEX_CHATGPT_HOSTS

        allowed_hosts = (
            CODEX_API_KEY_HOSTS if has_api_key and managed_home is None else CODEX_CHATGPT_HOSTS
        )

        secret_scopes = {SecretScope.GIT_PUSH, SecretScope.CUSTOM}
        if managed_home is None:
            secret_scopes.add(SecretScope.PROVIDER_AUTH)
        grant = CapabilityGrantFactory(registry).create_grant(
            network=NetworkEgressPolicy.ALLOWLISTED_HOSTS,
            filesystem=FileSystemAccessPolicy.READ_ONLY
            if read_only
            else FileSystemAccessPolicy.WORKSPACE_WRITE,
            allowed_secret_refs=tuple(sandbox_refs),
            granted_secret_scopes=frozenset(secret_scopes),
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
            redactor.register(resolved.reveal_secret_value())

        context = TrustedSandboxExecutionContext(
            grant=grant,
            task_id=task_id,
            secret_resolver=resolver,
            provider_bootstrap=bootstrap,
            managed_codex_home=managed_home,
            codex_model=sandbox_metadata["model"] if managed_home is not None else None,
        )

        run_request = NativeAgentRunRequest(
            command=command,
            prompt=native_prompt,
            repo_path=workspace.repo_path,
            workspace_path=workspace.workspace_path,
            scratch_namespace=request.scratch_namespace,
            artifact_root=artifact_root,
            timeout_seconds=runtime_settings.worker_timeout_seconds,
            diff_timeout_seconds=runtime_settings.command_timeout_seconds,
            changed_files_timeout_seconds=runtime_settings.command_timeout_seconds,
            env=getattr(self.runtime_adapter, "env", None),  # type: ignore[attr-defined]
            final_message_path=final_message_path,
            events_path=events_path,
            collect_diff=True,
            collect_changed_files=True,
            task_id=task_id,
            session_id=request.session_id,
            redactor=redactor,
            response_format=request.response_format,
            response_schema=request.response_schema,
            normalizer=(
                CodexStreamNormalizer()
                if self.native_event_capture_enabled  # type: ignore[attr-defined]
                else None
            ),
            worker_type="codex",
            read_only_workspace=read_only,
            context=context,
        )
        return run_request, sandbox_metadata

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
        """Execute one native-agent `codex exec` run and map it into WorkerResult."""
        if cancel_token and cancel_token():
            cancelled_res = _cancelled_before_native_execution_result(workspace)
            model_exec_fn = getattr(self, "_resolve_request_model_execution", None)
            model_exec = model_exec_fn(request) if model_exec_fn else request.model_execution
            return stamp_native_agent_model_execution(
                cancelled_res, model_exec, runtime_mode=runtime_mode
            )

        run_request, sandbox_metadata = self._prepare_native_agent_run_request(
            request, workspace, runtime_settings, runtime_mode, system_prompt_override
        )
        memory_delivery = sandbox_metadata["memory_delivery"]
        if not memory_delivery["complete"]:
            logger.error(
                "Codex native execution blocked because accepted memory was not delivered",
                extra={"session_id": request.session_id, "memory_delivery": memory_delivery},
            )
            return WorkerResult(
                status="error",
                summary="Accepted memory was not delivered to the native worker prompt.",
                failure_kind="incomplete_delivery",
                budget_usage={
                    "runtime_mode": runtime_mode.value,
                    "native_agent": sandbox_metadata,
                    "attempt_usages": [
                        build_fallback_attempt_usage(
                            request,
                            worker_type="codex",
                            model=sandbox_metadata.get("model"),
                            reasoning_effort=sandbox_metadata.get("reasoning_effort"),
                            termination_reason="workspace_error",
                            exit_code=None,
                        )
                    ],
                },
                artifacts=_workspace_artifacts(workspace),
                next_action_hint="inspect_worker_configuration",
                model_execution=sandbox_metadata.get("model_execution"),
            )
        run_request = replace(run_request, cancel_requested=cancel_token)
        native_result, attempt_usages = self._run_native_with_usage(
            request, run_request, sandbox_metadata
        )
        post_run_lint_format = self._apply_native_post_run_lint(
            request=request,
            workspace=workspace,
            run_request=run_request,
            native_result=native_result,
            timeout_seconds=runtime_settings.command_timeout_seconds,
            cancel_token=cancel_token,
        )
        return self._finish_native_execution(
            native_result,
            sandbox_metadata,
            runtime_mode,
            workspace,
            post_run_lint_format,
            attempt_usages,
            cancel_token,
        )

    def _run_native_with_usage(
        self,
        request: WorkerRequest,
        run_request: NativeAgentRunRequest,
        sandbox_metadata: dict[str, Any],
    ) -> tuple[NativeAgentRunResult, list[dict[str, Any]]]:
        usage = None
        if run_request.context and run_request.context.managed_codex_home is not None:
            usage = CodexUsageObserver(
                request,
                model=sandbox_metadata["model"],
                reasoning_effort=sandbox_metadata["reasoning_effort"],
                keep_events=run_request.normalizer is not None,
            )
            run_request = replace(run_request, observe_stdout=usage.observe)
        native_result = run_native_agent(run_request)
        if usage is not None and usage.attempts:
            sandbox_metadata["usage_attempts"] = usage.attempts
            attempt_usages = enrich_attempt_usages_duration(
                usage.attempts, native_result.duration_seconds
            )
        else:
            attempt_usages = [
                build_fallback_attempt_usage(
                    request,
                    worker_type="codex",
                    model=sandbox_metadata.get("model"),
                    reasoning_effort=sandbox_metadata.get("reasoning_effort"),
                    termination_reason=native_result.termination_reason,
                    exit_code=native_result.exit_code,
                    duration_seconds=native_result.duration_seconds,
                    invocation_id=usage.invocation_id if usage is not None else None,
                )
            ]
        return native_result, attempt_usages

    def _finish_native_execution(
        self,
        native_result: NativeAgentRunResult,
        sandbox_metadata: dict[str, Any],
        runtime_mode: WorkerRuntimeMode,
        workspace: WorkspaceHandle,
        post_run_lint_format: dict[str, Any] | None,
        attempt_usages: list[dict[str, Any]],
        cancel_token: Callable[[], bool] | None,
    ) -> WorkerResult:
        result = self._build_native_agent_worker_result(
            native_result=native_result,
            sandbox_metadata=sandbox_metadata,
            runtime_mode=runtime_mode,
            workspace=workspace,
            post_run_lint_format=post_run_lint_format,
            attempt_usages=attempt_usages,
        )
        if cancel_token and cancel_token():
            result.status = "error"
            result.summary = "Codex native-agent run was cancelled by the orchestrator timeout."
            result.failure_kind = "timeout"
            result.next_action_hint = "inspect_workspace_artifacts"
            if result.budget_usage and isinstance(result.budget_usage.get("attempt_usages"), list):
                for entry in result.budget_usage["attempt_usages"]:
                    entry["termination_reason"] = "timeout"

        set_span_status_from_outcome(result.status, result.summary)
        return result

    def _apply_native_post_run_lint(
        self,
        *,
        request: WorkerRequest,
        workspace: WorkspaceHandle,
        run_request: NativeAgentRunRequest,
        native_result: NativeAgentRunResult,
        timeout_seconds: int,
        cancel_token: Callable[[], bool] | None,
    ) -> dict[str, Any] | None:
        return apply_native_post_run_lint(
            sandbox_adapter=getattr(self, "sandbox_adapter", None),
            request=request,
            workspace=workspace,
            read_only_workspace=run_request.read_only_workspace,
            native_result=native_result,
            timeout_seconds=timeout_seconds,
            cancel_token=cancel_token,
        )

    def _build_native_agent_worker_result(
        self,
        *,
        native_result: NativeAgentRunResult,
        sandbox_metadata: dict[str, Any],
        runtime_mode: WorkerRuntimeMode,
        workspace: WorkspaceHandle,
        post_run_lint_format: dict[str, Any] | None = None,
        attempt_usages: list[dict[str, Any]] | None = None,
    ) -> WorkerResult:
        summary = build_failure_summary(
            summary=format_native_run_summary(native_result),
            final_message=native_result.final_message,
        )
        reason_code, _ = _detect_reason_code(
            status=native_result.status,
            timed_out=native_result.timed_out,
            exit_code=native_result.exit_code,
            summary=native_result.summary,
            stderr=native_result.stderr or "",
        )
        return WorkerResult(
            status=native_result.status,
            summary=summary,
            failure_kind=self._native_failure_kind(native_result),
            budget_usage={
                "runtime_mode": runtime_mode.value,
                "native_agent": {
                    "duration_seconds": native_result.duration_seconds,
                    "exit_code": native_result.exit_code,
                    "timed_out": native_result.timed_out,
                    "reason_code": reason_code,
                    "event_capture_enabled": self.native_event_capture_enabled,  # type: ignore[attr-defined]
                    **sandbox_metadata,
                },
                "attempt_usages": attempt_usages or [],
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
            model_execution=sandbox_metadata.get("model_execution"),
        )
