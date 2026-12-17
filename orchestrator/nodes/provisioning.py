"""Nodes for workspace provisioning and environment initialization."""

from __future__ import annotations

import logging
import os
import shlex
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from apps.observability import (
    NATIVE_AGENT_STDERR_ATTRIBUTE,
    NATIVE_AGENT_STDOUT_ATTRIBUTE,
    OPENINFERENCE_SPAN_KIND_ATTRIBUTE,
    SPAN_KIND_TOOL,
    set_current_span_attribute,
    set_span_input_output,
)
from db.enums import TimelineEventType
from orchestrator.github_repo import github_repo_spec_from_url
from orchestrator.nodes.utils import _ensure_state, _progress_update, _timeline_event
from orchestrator.repository_config import load_repository_config
from orchestrator.state import OrchestratorState, TaskRequest, is_task_read_only
from sandbox import WorkspaceManager, WorkspaceMode, WorkspaceRequest
from workers.base import Worker, WorkerRequest

logger = logging.getLogger(__name__)
_POETRY_SETUP_COMMAND = (
    "command -v poetry >/dev/null 2>&1 || pip install poetry "
    '&& poetry_config_dir=$(mktemp -d) && POETRY_CONFIG_DIR="$poetry_config_dir" poetry install'
)


def _check_env_marker_missing(repo_path: Any) -> bool:
    if (
        (repo_path / "poetry.lock").exists()
        or (repo_path / "pyproject.toml").exists()
        or (repo_path / "uv.lock").exists()
        or (repo_path / "requirements.txt").exists()
    ) and not (repo_path / ".venv").exists():
        return True
    if (
        (repo_path / "package-lock.json").exists()
        or (repo_path / "yarn.lock").exists()
        or (repo_path / "pnpm-lock.yaml").exists()
        or (repo_path / "package.json").exists()
    ) and not (repo_path / "node_modules").exists():
        return True
    return False


def _determine_setup_command(repo_path: Any, task: TaskRequest) -> tuple[str | None, str | None]:
    allow_non_reproducible = (task.constraints or {}).get("allow_non_reproducible_install", False)
    if (repo_path / "uv.lock").exists():
        return "command -v uv >/dev/null 2>&1 || pip install uv && uv sync", None
    elif (repo_path / "poetry.lock").exists():
        return _POETRY_SETUP_COMMAND, None
    elif (repo_path / "pnpm-lock.yaml").exists():
        return (
            "command -v pnpm >/dev/null 2>&1 || npm install -g pnpm && "
            "pnpm install --frozen-lockfile"
        ), None
    elif (repo_path / "yarn.lock").exists():
        return (
            "command -v yarn >/dev/null 2>&1 || npm install -g yarn && "
            "yarn install --frozen-lockfile"
        ), None
    elif (repo_path / "package-lock.json").exists():
        return "npm ci", None
    elif (repo_path / "Cargo.toml").exists():
        return "cargo fetch", None
    elif (repo_path / "go.mod").exists():
        return "go mod download", None
    elif (repo_path / "requirements.txt").exists():
        if _allows_pip_requirements(task.repo_url):
            requirements = (
                "requirements-dev.txt"
                if (repo_path / "requirements-dev.txt").is_file()
                else "requirements.txt"
            )
            # Large wheels can exceed the sandbox's bounded temporary filesystem.
            return (
                "python3 -m venv .venv && mkdir -p .venv/.pip-tmp "
                '&& TMPDIR="$PWD/.venv/.pip-tmp" .venv/bin/pip install --no-cache-dir '
                f"-r {requirements}",
                None,
            )
        elif allow_non_reproducible:
            return "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt", None
        else:
            return (
                None,
                "Missing lockfile (poetry.lock or uv.lock) for deterministic Python install.",
            )
    elif (repo_path / "pyproject.toml").exists():
        if allow_non_reproducible:
            return _POETRY_SETUP_COMMAND, None
        else:
            return (
                None,
                "Missing lockfile (poetry.lock or uv.lock) for deterministic Python install.",
            )
    elif (repo_path / "package.json").exists():
        if allow_non_reproducible:
            return "npm install", None
        else:
            return None, (
                "Missing lockfile (package-lock.json, yarn.lock, or pnpm-lock.yaml) "
                "for deterministic Node install."
            )
    elif (repo_path / "Makefile").exists():
        if _makefile_has_target(repo_path / "Makefile", "setup"):
            return (
                "if command -v make >/dev/null 2>&1; then "
                "make setup; "
                "else echo 'make not installed; skipping Makefile setup'; fi"
            ), None
    return None, None


def _allows_pip_requirements(repo_url: str | None) -> bool:
    """Match an operator-configured GitHub repository for pip requirements setup."""
    repo = github_repo_spec_from_url(repo_url)
    if not repo or repo.count("/") != 1:
        return False
    slug = repo.lower()
    configured = os.environ.get("CODE_AGENT_PIP_REQUIREMENTS_REPOS", "")
    return slug in {entry.strip().lower() for entry in configured.split(",")} or any(
        registration.pip_requirements and registration.github_slug == slug
        for registration in load_repository_config().repos.values()
    )


def _makefile_has_target(makefile_path: Any, target: str) -> bool:
    """Return true when a Makefile declares a concrete top-level target."""
    try:
        lines = makefile_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return False

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line.startswith((" ", "\t")):
            continue
        parts = stripped.split(":", 1)
        if len(parts) > 1:
            remaining = parts[1].lstrip().lstrip(":")
            if remaining.startswith("=") or "=" in remaining:
                continue
            targets = parts[0].strip().split()
            if target in targets:
                return True
    return False


async def _execute_gitignore_hardening(
    shell_worker: Worker,
    state: OrchestratorState,
    workspace_id: str,
) -> tuple[list[str], str | None]:
    if is_task_read_only(state):
        return [], "read_only_task"

    noise_patterns = [
        ".cache",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        "node_modules",
        "target",
        ".idea",
        ".vscode",
        ".DS_Store",
        ".env",
        ".agent_home",
        ".code-agent",
    ]
    patterns_str = " ".join(noise_patterns)
    hardening_script = (
        "GIT_DIR=$(git rev-parse --git-dir 2>/dev/null); "
        'if [ -n "$GIT_DIR" ]; then '
        f"MISSING=''; for p in {patterns_str}; do "
        'if ! git check-ignore -q "$p" 2>/dev/null; then '
        'mkdir -p "$GIT_DIR/info"; '
        'if [ -f "$GIT_DIR/info/exclude" ] && '
        '[ -n "$(tail -c1 "$GIT_DIR/info/exclude" 2>/dev/null)" ]; '
        'then echo "" >> "$GIT_DIR/info/exclude"; fi; '
        'echo "$p" >> "$GIT_DIR/info/exclude"; MISSING="$MISSING $p"; fi; done; '
        'if [ -n "$MISSING" ]; then echo "hardened:$MISSING"; fi; '
        "fi"
    )

    try:
        hardening_result = await shell_worker.run(
            WorkerRequest(
                session_id=state.session.session_id if state.session else None,
                task_id=state.task.task_id,
                repo_url=state.task.repo_url,
                branch=state.task.branch,
                workspace_id=workspace_id,
                task_text=hardening_script,
                budget={"worker_timeout_seconds": 15},
            )
        )

        if (
            hardening_result.status == "success"
            and hardening_result.stdout
            and "hardened:" in hardening_result.stdout
        ):
            import re

            for line in (hardening_result.stdout or "").splitlines():
                match = re.search(r"\bhardened:(.*)", line)
                if match:
                    raw_list = match.group(1).strip()
                    return raw_list.split(), None
    except RuntimeError as exc:
        logger.debug("Gitignore self-healing failed: %s", exc)
    return [], None


def _run_provision_workspace(
    state_input: OrchestratorState,
    workspace_manager: WorkspaceManager,
    session_factory: Any | None = None,
    *,
    secret_registry: Any | None = None,
) -> dict[str, Any]:
    state = _ensure_state(state_input)

    # If workspace_id is already set in the dispatch, we reuse it.
    # Note: We currently scope this to the task attempt in the graph transitions.
    if state.dispatch.workspace_id:
        return {"current_step": "provision_workspace", "result": None}

    workspace_task_id = (
        state.task.task_id or f"task-{state.session.session_id if state.session else 'unknown'}"
    )

    logger.info(
        "Provisioning shared workspace for task attempt",
        extra={
            "task_id": workspace_task_id,
            "repo_url": state.task.repo_url,
            "attempt": state.attempt_count,
        },
    )

    workspace_mode = state.task_spec.workspace_mode if state.task_spec else "clone"

    from orchestrator.nodes.delivery import _resolve_broker_github_token

    git_token = _resolve_broker_github_token(
        state,
        session_factory,
        secret_registry=secret_registry,
    )

    handle = workspace_manager.create_workspace(
        WorkspaceRequest(
            task_id=workspace_task_id,
            repo_url=state.task.repo_url or "",
            branch=state.task.branch,
            attempt=state.attempt_count + 1,
            workspace_mode=WorkspaceMode(workspace_mode),
            git_token=git_token,
        )
    )

    return {
        "current_step": "provision_workspace",
        "result": None,
        "dispatch": {
            **state.dispatch.model_dump(),
            "workspace_id": handle.workspace_id,
        },
        "progress_updates": _progress_update(
            state, f"workspace provisioned: {handle.workspace_id}"
        ),
        **_timeline_event(
            state,
            TimelineEventType.WORKSPACE_PROVISIONED,
            message=f"Workspace '{handle.workspace_id}' created.",
            payload={"workspace_id": handle.workspace_id},
        ),
    }


def build_provision_workspace_node(
    workspace_manager: WorkspaceManager,
    session_factory: Any | None = None,
    *,
    secret_registry: Any | None = None,
) -> Callable[[OrchestratorState], dict[str, Any]]:
    """Create a node that ensures a workspace is provisioned for the current attempt."""
    import functools

    kwargs: dict[str, Any] = {
        "workspace_manager": workspace_manager,
        "session_factory": session_factory,
    }
    if secret_registry is not None:
        kwargs["secret_registry"] = secret_registry
    return functools.partial(_run_provision_workspace, **kwargs)


async def _execute_setup_command(
    shell_worker: Worker,
    state: OrchestratorState,
    workspace_id: str,
    setup_command: str,
) -> Any:
    # Run the setup via shell_worker
    # T-182: Ensure poetry knows about the local venv in the init container.
    init_secrets = dict(state.task.secrets or {})
    init_secrets["POETRY_VIRTUALENVS_IN_PROJECT"] = "true"

    request = WorkerRequest(
        session_id=state.session.session_id if state.session else None,
        task_id=state.task.task_id,
        repo_url=state.task.repo_url,
        branch=state.task.branch,
        workspace_id=workspace_id,
        task_text=setup_command,
        budget={"worker_timeout_seconds": 600},  # 10 minutes for install
        network_enabled=True,
        secrets=init_secrets,
    )

    set_span_input_output(input_data=setup_command)
    set_current_span_attribute(OPENINFERENCE_SPAN_KIND_ATTRIBUTE, SPAN_KIND_TOOL)
    try:
        result = await shell_worker.run(request)
    except RuntimeError as exc:
        logger.debug("Shell worker execution failed: %s", exc)
        return _init_fail(
            state,
            f"Environment setup failed with exception: {type(exc).__name__}: {exc}",
        )

    # Propagate execution details to the trace for better visibility (T-180 parity)
    if hasattr(result, "stdout") and result.stdout:
        set_current_span_attribute(NATIVE_AGENT_STDOUT_ATTRIBUTE, result.stdout)
    if hasattr(result, "stderr") and result.stderr:
        set_current_span_attribute(NATIVE_AGENT_STDERR_ATTRIBUTE, result.stderr)
    set_span_input_output(input_data=None, output_data=getattr(result, "summary", ""))

    if getattr(result, "status", None) != "success":
        return {
            "current_step": "init_environment",
            "result": result,
            "progress_updates": _progress_update(state, "environment initialization failed"),
            **_timeline_event(
                state,
                TimelineEventType.INFRA_FAILURE,
                message=f"Environment setup failed: {getattr(result, 'summary', '')}",
                payload={
                    "status": getattr(result, "status", ""),
                    "summary": getattr(result, "summary", ""),
                },
            ),
        }
    return result


def _task_spec_setup_commands(state: OrchestratorState) -> list[str]:
    if not state.task_spec:
        return []
    return [cmd.strip() for cmd in state.task_spec.setup_commands if cmd.strip()]


def _locked_npm_setup_commands(repo: Path, verification_commands: list[str]) -> list[str]:
    """Prepare locked npm subprojects named by explicit prefix-based checks."""
    commands: list[str] = []
    root = repo.resolve()
    for command in verification_commands:
        try:
            tokens = shlex.split(command)
        except ValueError:
            continue
        if len(tokens) < 4 or tokens[:2] != ["npm", "--prefix"] or tokens[3] not in {"run", "test"}:
            continue
        relative = Path(tokens[2])
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            continue
        try:
            target = (root / relative).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        lockfile = target / "package-lock.json"
        if (
            target == root
            or not target.is_relative_to(root)
            or not lockfile.is_file()
            or lockfile.is_symlink()
            or (target / "node_modules").exists()
        ):
            continue
        setup = f"npm ci --ignore-scripts --prefix {shlex.quote(f'./{relative.as_posix()}')}"
        if setup not in commands:
            commands.append(setup)
    return commands


def _can_reuse_initialized_environment(state: OrchestratorState, repo_path: Any) -> bool:
    return (
        not _check_env_marker_missing(repo_path)
        and (state.task.constraints or {}).get("skip_init_if_completed", True)
        and any(
            (e.event_type.value if hasattr(e.event_type, "value") else e.event_type)
            == TimelineEventType.ENVIRONMENT_INITIALIZED.value
            for e in state.timeline_events
        )
    )


async def _run_init_environment(
    state_input: OrchestratorState,
    workspace_manager: WorkspaceManager,
    shell_worker: Worker | None = None,
) -> dict[str, Any]:
    state = _ensure_state(state_input)

    if not shell_worker:
        logger.warning("init_environment skipped: shell_worker is not configured.")
        return {"current_step": "init_environment", "result": None}
    workspace_id = state.dispatch.workspace_id
    if not workspace_id:
        raise RuntimeError("init_environment called before provision_workspace")

    setup_commands = _task_spec_setup_commands(state)
    if state.task_spec and state.task_spec.task_type == "scout" and not setup_commands:
        logger.info(
            "Skipping automatic environment setup for read-only scout",
            extra={"task_id": state.task.task_id},
        )
        return {
            "current_step": "init_environment",
            "result": None,
            "progress_updates": _progress_update(
                state, "automatic environment setup skipped for scout"
            ),
        }

    # Reuse existing workspace handle
    handle = workspace_manager.get_workspace(
        workspace_id,
        repo_url=state.task.repo_url,
        branch=state.task.branch,
        task_id=state.task.task_id,
    )

    repo_path = handle.repo_path

    checks = state.task_spec.verification_commands if state.task_spec and not setup_commands else []
    npm_setup = _locked_npm_setup_commands(repo_path, checks)
    if _can_reuse_initialized_environment(state, repo_path):
        if not npm_setup:
            return {"current_step": "init_environment", "result": None}
    elif not setup_commands:
        heuristic_cmd, error_msg = _determine_setup_command(repo_path, state.task)
        if error_msg:
            return _init_fail(state, error_msg)
        if heuristic_cmd:
            setup_commands.append(heuristic_cmd)
    setup_commands.extend(npm_setup)

    result = None
    setup_command = " && ".join(setup_commands) if setup_commands else None
    if setup_command:
        logger.info(
            "Initializing environment in shared workspace",
            extra={
                "workspace_id": workspace_id,
                "command": setup_command,
            },
        )
        result = await _execute_setup_command(shell_worker, state, workspace_id, setup_command)
        if isinstance(result, dict) and result.get("current_step"):
            return result

    missing_ignores, hardening_skipped_reason = await _execute_gitignore_hardening(
        shell_worker, state, workspace_id
    )

    if not setup_command and not missing_ignores:
        return {"current_step": "init_environment", "result": None}

    return _build_init_response(
        state, setup_command, result, missing_ignores, hardening_skipped_reason
    )


def _build_init_response(
    state: OrchestratorState,
    setup_command: str | None,
    result: Any,
    missing_ignores: list[str],
    hardening_skipped_reason: str | None,
) -> dict[str, Any]:
    if setup_command:
        init_msg = f"Environment initialized successfully via: {setup_command}"
    else:
        init_msg = "Environment setup not required."

    if missing_ignores:
        hardening_msg = (
            f"Proactively hardened .git/info/exclude by adding: {', '.join(missing_ignores)}"
        )
        logger.info(f"Task {state.task.task_id}: {hardening_msg}")
        init_msg += f" ({hardening_msg})"

    return {
        "current_step": "init_environment",
        "result": result,
        "progress_updates": _progress_update(state, "environment initialized"),
        **_timeline_event(
            state,
            TimelineEventType.ENVIRONMENT_INITIALIZED,
            message=init_msg,
            payload={
                "command": setup_command,
                "hardened_ignores": missing_ignores,
                "hardening_skipped_reason": hardening_skipped_reason,
            },
        ),
    }


def build_init_environment_node(
    workspace_manager: WorkspaceManager,
    shell_worker: Worker | None = None,
) -> Callable[[OrchestratorState], Awaitable[dict[str, Any]]]:
    """
    Create a node that initializes the environment (e.g. poetry install)
    in the shared workspace.
    """
    import functools

    return functools.partial(
        _run_init_environment,
        workspace_manager=workspace_manager,
        shell_worker=shell_worker,
    )


def _init_fail(state: OrchestratorState, message: str) -> dict[str, Any]:
    """Return a hard-failure result for environment initialization."""
    from workers.base import WorkerResult

    response: dict[str, Any] = {
        "current_step": "init_environment",
        "result": WorkerResult(
            status="error",
            summary=message,
            failure_kind="sandbox_infra",
        ),
        "progress_updates": _progress_update(state, "environment initialization aborted"),
        **_timeline_event(
            state,
            TimelineEventType.INFRA_FAILURE,
            message=message,
        ),
    }
    # Setup failure does not invalidate the provisioned workspace identity.
    # Execution is blocked by the activity until setup succeeds.
    return response
