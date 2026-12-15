"""Unit tests for post-run lint/format helpers."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from db.enums import WorkerRuntimeMode
from sandbox import (
    DockerSandboxContainerError,
    DockerShellCommandResult,
    WorkspaceCleanupPolicy,
    WorkspaceHandle,
)
from sandbox.workspace import SandboxArtifact
from workers import CodexCliWorker, GeminiCliWorker, WorkerRequest
from workers.antigravity_cli_adapter import AntigravityCliRuntimeAdapter
from workers.cli_runtime import CliRuntimeSettings
from workers.native_agent_models import NativeAgentRunRequest, NativeAgentRunResult
from workers.post_run_lint import (
    apply_post_run_lint_format,
    collect_changed_files_and_apply_post_run_lint_format,
    detect_post_run_lint_commands,
    merge_post_run_lint_results,
    run_native_post_run_lint,
    run_post_run_lint,
)


class _FakeSession:
    def __init__(self, responses: dict[str, DockerShellCommandResult]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, int]] = []

    def execute(self, command: str, *, timeout_seconds: int = 300) -> DockerShellCommandResult:
        self.calls.append((command, timeout_seconds))
        return self._responses[command]

    def close(self) -> None:
        return None


class _FakeSandboxAdapter:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, object]] = []
        self.starts = 0

    @contextmanager
    def session_context(self, **kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(kwargs)
        self.starts += 1
        if self.error:
            raise self.error
        yield SimpleNamespace(working_dir="/workspace"), _FakeSession({})


class _NativeLintAdapter(_FakeSandboxAdapter):
    @contextmanager
    def session_context(self, **kwargs):  # type: ignore[no-untyped-def]
        self.calls.append(kwargs)
        self.starts += 1
        session = _NativeSession()
        yield SimpleNamespace(working_dir="/workspace"), session


class _NativeSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    def execute(self, command: str, *, timeout_seconds: int = 300) -> DockerShellCommandResult:
        self.calls.append((command, timeout_seconds))
        return DockerShellCommandResult(
            command=command, output="", exit_code=0, duration_seconds=0.1, artifacts=[]
        )

    def close(self) -> None:
        return None


def _native_worker(tmp_path: Path) -> tuple[CodexCliWorker, WorkspaceHandle]:
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = WorkspaceHandle(
        workspace_id="test-workspace",
        task_id="test-task",
        workspace_path=repo,
        repo_path=repo,
        repo_url="https://example.com/repo.git",
        branch="main",
        cleanup_policy=WorkspaceCleanupPolicy(delete_on_success=False, retain_on_failure=True),
    )
    worker = CodexCliWorker(runtime_adapter=SimpleNamespace())
    worker.sandbox_adapter = _NativeLintAdapter()
    return worker, workspace


def _run_native_worker(
    worker: CodexCliWorker,
    workspace: WorkspaceHandle,
    *,
    read_only: bool = False,
    constraints: dict[str, object] | None = None,
) -> object:
    run_request = NativeAgentRunRequest(
        command=["codex"],
        prompt="test",
        repo_path=workspace.repo_path,
        workspace_path=workspace.workspace_path,
        read_only_workspace=read_only,
    )
    worker._prepare_native_agent_run_request = lambda *args: (
        run_request,
        {  # type: ignore[method-assign]
            "memory_delivery": {"complete": True},
            "model": None,
            "reasoning_effort": None,
            "model_execution": None,
        },
    )
    native_result = NativeAgentRunResult(
        status="success",
        summary="done",
        command="codex",
        exit_code=0,
        duration_seconds=1,
        timed_out=False,
        files_changed=["src.py"],
    )
    request = WorkerRequest(
        task_text="change code",
        repo_url="https://example.com/repo.git",
        constraints=constraints or {},
        read_only=read_only,
    )
    with patch("workers.codex_cli_worker_native.run_native_agent", return_value=native_result):
        return worker._execute_native_runtime(
            request,
            workspace=workspace,
            runtime_settings=CliRuntimeSettings(),
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            system_prompt_override=None,
            cancel_token=None,
        )


def test_detect_post_run_lint_commands_prefers_ruff_with_python_changes(tmp_path: Path) -> None:
    """Ruff lint/format should be selected when pyproject config is present."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")

    commands = detect_post_run_lint_commands(
        repo_path=tmp_path,
        files_changed=["workers/codex_cli_worker.py", "README.md"],
    )

    assert commands == [
        "ruff format -- workers/codex_cli_worker.py",
        "ruff check --fix -- workers/codex_cli_worker.py",
    ]


def test_detect_post_run_lint_commands_uses_fallback_template(tmp_path: Path) -> None:
    """Fallback templates should expand the {files} placeholder."""
    commands = detect_post_run_lint_commands(
        repo_path=tmp_path,
        files_changed=["a.py", "b.py"],
        fallback_command_template="custom-fmt {files}",
    )

    assert commands == ["custom-fmt a.py b.py"]


def test_detect_post_run_lint_commands_uses_package_json_scripts(tmp_path: Path) -> None:
    """Package script detection should prefer format + lint flows with file args."""
    (tmp_path / "package.json").write_text(
        ('{"scripts":{"format":"prettier --write .","lint":"eslint .","test":"vitest run"}}'),
        encoding="utf-8",
    )

    commands = detect_post_run_lint_commands(
        repo_path=tmp_path,
        files_changed=["src/app.ts", "src/app.test.ts"],
    )

    assert commands == [
        "npm run format -- src/app.ts src/app.test.ts",
        "npm run lint -- --fix src/app.ts src/app.test.ts",
    ]


def test_detect_post_run_lint_commands_uses_makefile_targets(tmp_path: Path) -> None:
    """Makefile target detection should emit file-scoped format + lint commands."""
    (tmp_path / "Makefile").write_text(
        "\n".join(
            [
                ".PHONY: lint format test",
                "format:",
                "\t@echo formatting",
                "lint:",
                "\t@echo linting",
            ]
        ),
        encoding="utf-8",
    )

    commands = detect_post_run_lint_commands(
        repo_path=tmp_path,
        files_changed=["workers/codex_cli_worker.py", "workers/gemini_cli_worker.py"],
    )

    assert commands == [
        "make format FILES='workers/codex_cli_worker.py workers/gemini_cli_worker.py'",
        "make lint FILES='workers/codex_cli_worker.py workers/gemini_cli_worker.py'",
    ]


def test_run_post_run_lint_captures_commands_artifacts_and_errors(tmp_path: Path) -> None:
    """Execution metadata should include artifacts and non-zero exit warnings."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 88\n", encoding="utf-8")
    repo_dir = Path("/workspace/repo")
    format_command = "cd /workspace/repo && ruff format -- workers/codex_cli_worker.py"
    check_command = "cd /workspace/repo && ruff check --fix -- workers/codex_cli_worker.py"
    session = _FakeSession(
        {
            format_command: DockerShellCommandResult(
                command=format_command,
                output="formatted",
                exit_code=0,
                duration_seconds=0.1,
                artifacts=[
                    SandboxArtifact(
                        name="stdout.log",
                        uri="artifacts/run-1/stdout.log",
                        artifact_type="log",
                        artifact_metadata={"stream": "stdout"},
                    ),
                    SandboxArtifact(
                        name="stderr.log",
                        uri="artifacts/run-1/stderr.log",
                        artifact_type="log",
                        artifact_metadata={"stream": "stderr"},
                    ),
                ],
            ),
            check_command: DockerShellCommandResult(
                command=check_command,
                output="lint errors",
                exit_code=1,
                duration_seconds=0.2,
                artifacts=[],
            ),
        }
    )

    result = run_post_run_lint(
        session=session,
        repo_path_for_detection=tmp_path,
        repo_working_directory=repo_dir,
        files_changed=["workers/codex_cli_worker.py"],
        timeout_seconds=12,
    )

    assert result["ran"] is True
    assert result["status"] == "warning"
    assert len(result["commands"]) == 2
    assert result["commands"][0]["command"] == "ruff format -- workers/codex_cli_worker.py"
    assert result["commands"][0]["stdout_artifact_uri"] == "artifacts/run-1/stdout.log"
    assert result["commands"][0]["stderr_artifact_uri"] == "artifacts/run-1/stderr.log"
    assert result["commands"][1]["exit_code"] == 1
    assert len(result["artifacts"]) == 2
    assert result["errors"] == [
        "`ruff check --fix -- workers/codex_cli_worker.py` exited with status 1"
    ]
    assert session.calls == [(format_command, 12), (check_command, 12)]


def test_run_post_run_lint_skips_when_no_command_detected(tmp_path: Path) -> None:
    """Repos without known tooling should skip cleanly."""
    session = _FakeSession({})

    result = run_post_run_lint(
        session=session,
        repo_path_for_detection=tmp_path,
        repo_working_directory=tmp_path,
        files_changed=["README.md"],
        timeout_seconds=3,
    )

    assert result == {
        "ran": False,
        "status": "skipped",
        "reason": "no_detected_lint_or_format_command",
        "commands": [],
        "errors": [],
        "artifacts": [],
    }
    assert session.calls == []


def test_run_native_post_run_lint_skips_without_starting_container(tmp_path: Path) -> None:
    adapter = _FakeSandboxAdapter()
    workspace = SimpleNamespace(repo_path=tmp_path)

    files, result, artifacts, diff = run_native_post_run_lint(
        sandbox_adapter=adapter,
        workspace=workspace,
        files_changed=["README.md"],
        timeout_seconds=10,
    )

    assert files == ["README.md"]
    assert result["status"] == "skipped"
    assert result["reason"] == "no_detected_lint_or_format_command"
    assert artifacts == []
    assert diff is None
    assert adapter.starts == 0


def test_run_native_post_run_lint_reports_unavailable_sandbox(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n", encoding="utf-8")
    adapter = _FakeSandboxAdapter(error=DockerSandboxContainerError("docker unavailable"))

    files, result, artifacts, diff = run_native_post_run_lint(
        sandbox_adapter=adapter,
        workspace=SimpleNamespace(repo_path=tmp_path),
        files_changed=["src.py"],
        timeout_seconds=10,
    )

    assert files == ["src.py"]
    assert result == {
        "ran": False,
        "status": "warning",
        "reason": "sandbox_unavailable",
        "commands": [],
        "errors": ["docker unavailable"],
        "artifacts": [],
    }
    assert artifacts == []
    assert diff is None
    assert adapter.starts == 1


def test_native_coding_run_records_post_run_lint(tmp_path: Path) -> None:
    worker, workspace = _native_worker(tmp_path)
    (workspace.repo_path / "pyproject.toml").write_text("[tool.ruff]\n", encoding="utf-8")
    result = _run_native_worker(worker, workspace)

    assert worker.sandbox_adapter.starts == 1
    assert worker.sandbox_adapter.calls[0]["network_enabled"] is False
    assert worker.sandbox_adapter.calls[0]["read_only_workspace"] is False
    assert result.budget_usage["post_run_lint_format"]["ran"] is True
    assert [item.command for item in result.commands_run[1:]] == [
        "ruff format -- src.py",
        "ruff check --fix -- src.py",
    ]


@pytest.mark.parametrize(
    "read_only,constraints", [(True, {}), (False, {"enable_post_run_lint_format": False})]
)
def test_native_read_only_or_disabled_lint_skips_container(
    tmp_path: Path, read_only: bool, constraints: dict[str, object]
) -> None:
    worker, workspace = _native_worker(tmp_path)
    (workspace.repo_path / "pyproject.toml").write_text("[tool.ruff]\n", encoding="utf-8")
    _run_native_worker(worker, workspace, read_only=read_only, constraints=constraints)

    assert worker.sandbox_adapter.starts == 0


def test_merge_post_run_lint_results_combines_metadata_across_passes() -> None:
    """Multiple lint passes should retain a combined metadata trail."""
    merged = merge_post_run_lint_results(
        {
            "ran": True,
            "status": "passed",
            "reason": None,
            "commands": [{"command": "ruff format -- a.py"}],
            "errors": [],
            "artifacts": [{"name": "first.log"}],
        },
        {
            "ran": True,
            "status": "warning",
            "reason": None,
            "commands": [{"command": "ruff check --fix -- a.py"}],
            "errors": ["`ruff check --fix -- a.py` exited with status 1"],
            "artifacts": [{"name": "second.log"}],
        },
    )

    assert merged["ran"] is True
    assert merged["status"] == "warning"
    assert merged["commands"] == [
        {"command": "ruff format -- a.py"},
        {"command": "ruff check --fix -- a.py"},
    ]
    assert merged["reason"] is None
    assert merged["errors"] == ["`ruff check --fix -- a.py` exited with status 1"]
    assert merged["artifacts"] == [{"name": "first.log"}, {"name": "second.log"}]


def test_collect_and_lint_skips_collection_when_changed_files_not_expected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changed-file collection should be skipped when tool metadata does not expect it."""
    session = _FakeSession({})
    execution = SimpleNamespace(commands_run=[])

    def _unexpected_collect(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("collect_changed_files should not run")

    def _unexpected_fallback(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("collect_changed_files_from_repo_path should not run")

    monkeypatch.setattr("workers.post_run_lint.collect_changed_files", _unexpected_collect)
    monkeypatch.setattr(
        "workers.post_run_lint.collect_changed_files_from_repo_path",
        _unexpected_fallback,
    )

    files_changed, lint_result, lint_artifacts = (
        collect_changed_files_and_apply_post_run_lint_format(
            session=session,
            execution=execution,
            expect_changed_files_artifact=False,
            repo_path_for_detection=tmp_path,
            repo_working_directory=tmp_path,
            timeout_seconds=5,
            existing_files_changed=["README.md"],
        )
    )

    assert files_changed == ["README.md"]
    assert lint_result["status"] == "skipped"
    assert lint_artifacts == []
    assert session.calls == []


def test_collect_and_lint_uses_repo_path_fallback_when_session_collect_returns_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host git fallback should seed post-run lint when session-side collection is empty."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 88\n", encoding="utf-8")
    repo_dir = Path("/workspace/repo")
    format_command = "cd /workspace/repo && ruff format -- workers/codex_cli_worker.py"
    check_command = "cd /workspace/repo && ruff check --fix -- workers/codex_cli_worker.py"
    session = _FakeSession(
        {
            format_command: DockerShellCommandResult(
                command=format_command,
                output="formatted",
                exit_code=0,
                duration_seconds=0.1,
            ),
            check_command: DockerShellCommandResult(
                command=check_command,
                output="checked",
                exit_code=0,
                duration_seconds=0.1,
            ),
        }
    )
    execution = SimpleNamespace(commands_run=[])

    monkeypatch.setattr("workers.post_run_lint.collect_changed_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        "workers.post_run_lint.collect_changed_files_from_repo_path",
        lambda *args, **kwargs: ["workers/codex_cli_worker.py"],
    )

    files_changed, lint_result, lint_artifacts = (
        collect_changed_files_and_apply_post_run_lint_format(
            session=session,
            execution=execution,
            expect_changed_files_artifact=True,
            repo_path_for_detection=tmp_path,
            repo_working_directory=repo_dir,
            timeout_seconds=8,
            existing_files_changed=["README.md"],
        )
    )

    assert files_changed == ["README.md", "workers/codex_cli_worker.py"]
    assert lint_result["ran"] is True
    assert lint_result["status"] == "passed"
    assert len(execution.commands_run) == 2
    assert len(lint_artifacts) == 0
    assert session.calls == [(format_command, 8), (check_command, 8)]


def test_collect_and_lint_preserves_existing_files_when_collectors_return_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty recollection should not discard previously known changed files."""
    session = _FakeSession({})
    execution = SimpleNamespace(commands_run=[])

    monkeypatch.setattr("workers.post_run_lint.collect_changed_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        "workers.post_run_lint.collect_changed_files_from_repo_path",
        lambda *args, **kwargs: [],
    )

    files_changed, lint_result, lint_artifacts = (
        collect_changed_files_and_apply_post_run_lint_format(
            session=session,
            execution=execution,
            expect_changed_files_artifact=True,
            repo_path_for_detection=tmp_path,
            repo_working_directory=tmp_path,
            timeout_seconds=8,
            existing_files_changed=["workers/codex_cli_worker.py"],
        )
    )

    assert files_changed == ["workers/codex_cli_worker.py"]
    assert lint_result["status"] == "skipped"
    assert lint_artifacts == []
    assert session.calls == []


def test_apply_post_run_lint_refresh_uses_fallback_when_session_collect_is_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Post-lint refresh should fall back to host git status when session collection is empty."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    repo_dir = Path("/workspace/repo")
    format_command = "cd /workspace/repo && ruff format -- workers/codex_cli_worker.py"
    check_command = "cd /workspace/repo && ruff check --fix -- workers/codex_cli_worker.py"
    session = _FakeSession(
        {
            format_command: DockerShellCommandResult(
                command=format_command,
                output="formatted",
                exit_code=0,
                duration_seconds=0.1,
            ),
            check_command: DockerShellCommandResult(
                command=check_command,
                output="checked",
                exit_code=0,
                duration_seconds=0.1,
            ),
        }
    )
    execution = SimpleNamespace(commands_run=[])

    monkeypatch.setattr("workers.post_run_lint.collect_changed_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        "workers.post_run_lint.collect_changed_files_from_repo_path",
        lambda *args, **kwargs: ["workers/codex_cli_worker.py", "workers/gemini_cli_worker.py"],
    )

    files_changed, lint_result, lint_artifacts = apply_post_run_lint_format(
        session=session,
        execution=execution,
        files_changed=["README.md", "workers/codex_cli_worker.py"],
        repo_path_for_detection=tmp_path,
        repo_working_directory=repo_dir,
        timeout_seconds=8,
    )

    assert files_changed == [
        "README.md",
        "workers/codex_cli_worker.py",
        "workers/gemini_cli_worker.py",
    ]
    assert lint_result["status"] == "passed"
    assert len(lint_artifacts) == 0


def test_apply_post_run_lint_refresh_preserves_existing_files_when_collectors_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Post-lint refresh should keep prior changed files when both collectors return empty."""
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    repo_dir = Path("/workspace/repo")
    format_command = "cd /workspace/repo && ruff format -- workers/codex_cli_worker.py"
    check_command = "cd /workspace/repo && ruff check --fix -- workers/codex_cli_worker.py"
    session = _FakeSession(
        {
            format_command: DockerShellCommandResult(
                command=format_command,
                output="formatted",
                exit_code=0,
                duration_seconds=0.1,
            ),
            check_command: DockerShellCommandResult(
                command=check_command,
                output="checked",
                exit_code=0,
                duration_seconds=0.1,
            ),
        }
    )
    execution = SimpleNamespace(commands_run=[])

    monkeypatch.setattr("workers.post_run_lint.collect_changed_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        "workers.post_run_lint.collect_changed_files_from_repo_path",
        lambda *args, **kwargs: [],
    )

    files_changed, lint_result, lint_artifacts = apply_post_run_lint_format(
        session=session,
        execution=execution,
        files_changed=["workers/codex_cli_worker.py"],
        repo_path_for_detection=tmp_path,
        repo_working_directory=repo_dir,
        timeout_seconds=8,
    )

    assert files_changed == ["workers/codex_cli_worker.py"]
    assert lint_result["status"] == "passed"
    assert len(lint_artifacts) == 0


def test_detect_post_run_lint_commands_skips_deleted_files(tmp_path: Path) -> None:
    """Deleted files in a git checkout must not be passed to ruff."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    (tmp_path / "kept.py").write_text("x = 1\n", encoding="utf-8")

    commands = detect_post_run_lint_commands(
        repo_path=tmp_path,
        files_changed=["kept.py", "deleted.py"],
    )
    assert commands == [
        "ruff format -- kept.py",
        "ruff check --fix -- kept.py",
    ]

    only_deleted = detect_post_run_lint_commands(
        repo_path=tmp_path,
        files_changed=["deleted.py"],
    )
    assert only_deleted == []


def test_native_antigravity_coding_run_records_post_run_lint(tmp_path: Path) -> None:
    """Antigravity native runs should trigger post-run lint/format identically to Codex."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    workspace = WorkspaceHandle(
        workspace_id="test-workspace",
        task_id="test-task",
        workspace_path=repo,
        repo_path=repo,
        repo_url="https://example.com/repo.git",
        branch="main",
        cleanup_policy=WorkspaceCleanupPolicy(delete_on_success=False, retain_on_failure=True),
    )
    worker = GeminiCliWorker(
        runtime_adapter=AntigravityCliRuntimeAdapter(executable="agy", model="gemini-4-hydrogen")
    )
    worker.sandbox_adapter = _NativeLintAdapter()  # type: ignore[assignment]
    run_request = NativeAgentRunRequest(
        command=["agy"],
        prompt="test",
        repo_path=workspace.repo_path,
        workspace_path=workspace.workspace_path,
        read_only_workspace=False,
    )
    worker._build_native_agent_run_request = lambda *args, **kwargs: (  # type: ignore[method-assign]
        run_request,
        {"memory_delivery": {"complete": True}, "model_execution": None},
    )
    native_result = NativeAgentRunResult(
        status="success",
        summary="done",
        command="agy",
        exit_code=0,
        duration_seconds=1,
        timed_out=False,
        files_changed=["src.py"],
    )
    request = WorkerRequest(
        task_text="change code",
        repo_url="https://example.com/repo.git",
        constraints={},
        read_only=False,
    )
    with patch("workers.gemini_cli_worker_native.run_native_agent", return_value=native_result):
        result = worker._execute_native_runtime(
            request,
            workspace=workspace,
            runtime_settings=CliRuntimeSettings(),
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            system_prompt_override=None,
            cancel_token=None,
        )

    assert worker.sandbox_adapter.starts == 1  # type: ignore[attr-defined]
    assert result.budget_usage["post_run_lint_format"]["ran"] is True
    assert [item.command for item in result.commands_run[1:]] == [
        "ruff format -- src.py",
        "ruff check --fix -- src.py",
    ]
