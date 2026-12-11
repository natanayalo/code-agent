from pathlib import Path

import pytest

from db.enums import WorkerRuntimeMode
from sandbox.capability import FileSystemAccessPolicy
from sandbox.native_agent_executor import native_executor_workspace_handle
from workers import CodexCliWorker, WorkerRequest
from workers.cli_runtime import CliRuntimeSettings
from workers.codex_exec_adapter import CodexExecCliRuntimeAdapter


def test_managed_codex_prepares_a_lease_only_context(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "protected-login"
    home.mkdir()
    (home / "auth.json").write_text("must never be loaded into the task", encoding="utf-8")
    monkeypatch.setenv("CODE_AGENT_CODEX_MANAGED_LOGIN_DIR", str(home))
    monkeypatch.setenv("CODE_AGENT_CODEX_AUTH_DIR", str(home))
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = native_executor_workspace_handle(
        workspace_path=tmp_path, repo_path=repo, task_id="test"
    )
    worker = CodexCliWorker(
        runtime_adapter=CodexExecCliRuntimeAdapter(model="gpt-4o", profile="fast", env={}),
        workspace_root=tmp_path / "workspaces",
    )
    request = WorkerRequest(
        task_text="Inspect repository", runtime_mode=WorkerRuntimeMode.NATIVE_AGENT
    )

    run, _ = worker._prepare_native_agent_run_request(
        request, workspace, CliRuntimeSettings(), WorkerRuntimeMode.NATIVE_AGENT, None
    )

    assert run.context is not None
    assert run.context.managed_codex_home == home
    assert run.context.codex_model == "gpt-4o"
    assert not run.context.provider_bootstrap.definitions
    assert not run.context.provider_bootstrap.file_store
    assert "--profile" not in run.command

    result, _, _ = worker._execute_runtime_mode(
        request.model_copy(update={"runtime_mode": WorkerRuntimeMode.TOOL_LOOP}),
        workspace,
        None,
        None,
    )
    assert result.status == "error"
    assert "requires the native Codex runtime" in result.summary


@pytest.mark.parametrize("scratch_namespace", [None, "scout-node"])
def test_managed_read_only_codex_uses_mounted_result_path(
    tmp_path: Path, monkeypatch, scratch_namespace: str | None
) -> None:
    monkeypatch.setenv("CODE_AGENT_CODEX_MANAGED_LOGIN_DIR", str(tmp_path / "protected-login"))
    repo = tmp_path / "repo"
    repo.mkdir()
    workspace = native_executor_workspace_handle(
        workspace_path=tmp_path, repo_path=repo, task_id="test"
    )
    worker = CodexCliWorker(
        runtime_adapter=CodexExecCliRuntimeAdapter(model="gpt-4o", env={}),
        workspace_root=tmp_path,
    )
    request = WorkerRequest(
        task_text="Inspect repository",
        constraints={"read_only": True},
        scratch_namespace=scratch_namespace,
        response_schema={"type": "object"},
    )

    run, _ = worker._prepare_native_agent_run_request(
        request, workspace, CliRuntimeSettings(), WorkerRuntimeMode.NATIVE_AGENT, None
    )
    assert run.artifact_root is not None
    assert run.final_message_path is not None
    assert run.final_message_path.parent == run.artifact_root
    assert not run.final_message_path.is_relative_to(repo)
    output_argument = run.command[run.command.index("--output-last-message") + 1]
    assert output_argument == str(run.final_message_path)
    schema_path = Path(run.command[run.command.index("--output-schema") + 1])
    assert schema_path.parent == run.artifact_root and schema_path.is_file()
    assert run.context is not None
    assert run.context.grant.filesystem == FileSystemAccessPolicy.READ_ONLY
