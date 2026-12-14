"""Unit tests for Antigravity-backed native worker execution."""

from __future__ import annotations

import json
from pathlib import Path

from db.enums import WorkerRuntimeMode
from sandbox import WorkspaceCleanupPolicy, WorkspaceHandle
from workers import AntigravityCliRuntimeAdapter, AntigravityCliWorker, WorkerRequest
from workers.antigravity_cli_worker_native import (
    AntigravityCommandConfig,
    _copy_file_if_missing,
    _copytree_if_missing,
    _exclude_local_git_path_if_present,
    _write_json_if_missing,
    build_antigravity_native_command,
)
from workers.base import WorkerResult
from workers.cli_runtime import CliRuntimeSettings
from workers.native_agent_runner import NativeAgentRunResult


class _FakeWorkspaceManager:
    def __init__(self, workspace: WorkspaceHandle) -> None:
        self.workspace = workspace
        self.cleanup_requests: list[tuple[WorkspaceHandle, bool]] = []

    def create_workspace(self, request: object) -> WorkspaceHandle:
        return self.workspace

    def cleanup_workspace(self, workspace: WorkspaceHandle, *, succeeded: bool) -> bool:
        self.cleanup_requests.append((workspace, succeeded))
        return False


class _FakeContainerManager:
    def stop(self, container: object) -> None:
        raise AssertionError("native Antigravity run should not start a tool-loop container")


def _make_workspace(tmp_path: Path) -> WorkspaceHandle:
    repo_path = tmp_path / "repo"
    repo_path.mkdir(parents=True)
    return WorkspaceHandle(
        workspace_id="ws-antigravity-test",
        task_id="antigravity-test-task",
        workspace_path=tmp_path,
        repo_path=repo_path,
        repo_url="https://example.com/repo.git",
        branch="main",
        cleanup_policy=WorkspaceCleanupPolicy(delete_on_success=False, retain_on_failure=True),
    )


def _make_worker(
    tmp_path: Path,
    *,
    tool_permission: str = "proceed-in-sandbox",
    native_sandbox_enabled: bool = True,
) -> tuple[AntigravityCliWorker, WorkspaceHandle]:
    workspace = _make_workspace(tmp_path)
    provider_home = tmp_path / "provider-home"
    token_path = provider_home / "antigravity-cli" / "antigravity-oauth-token"
    token_path.parent.mkdir(parents=True)
    token_path.write_text('{"token":{"access_token":"test-access","refresh_token":"test-refresh"}}')
    worker = AntigravityCliWorker(
        runtime_adapter=AntigravityCliRuntimeAdapter(
            executable="/opt/bin/agy",
            model="gemini-3-pro",
            tool_permission=tool_permission,
            artifact_review_policy="auto",
            env={"GEMINI_HOME": str(provider_home)},
        ),
        workspace_manager=_FakeWorkspaceManager(workspace),
        container_manager=_FakeContainerManager(),  # type: ignore[arg-type]
        native_sandbox_enabled=native_sandbox_enabled,
    )
    return worker, workspace


def test_antigravity_worker_builds_prompt_argv_command_and_settings(tmp_path: Path) -> None:
    worker, workspace = _make_worker(tmp_path)
    native_request, provider_metadata = worker._build_native_agent_run_request(
        WorkerRequest(
            session_id="session-antigravity",
            repo_url="https://example.com/repo.git",
            branch="main",
            task_text="Apply a small Antigravity change",
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        ),
        workspace=workspace,
        runtime_settings=CliRuntimeSettings(),
        runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        system_prompt_override="system prompt",
    )
    command = native_request.command
    assert native_request.context is not None
    bootstrap = native_request.context.provider_bootstrap
    assert bootstrap is not None
    assert bootstrap.ref_names == ("antigravity_oauth_token",)
    assert "daily-cloudcode-pa.googleapis.com" in native_request.context.grant.allowed_egress_hosts
    assert bootstrap.definitions[0].permitted_egress_hosts == (
        native_request.context.grant.allowed_egress_hosts
    )
    assert native_request.redactor is not None
    assert "test-access" not in native_request.redactor.redact("failure test-access")
    assert "test-refresh" not in native_request.redactor.redact("failure test-refresh")
    assert command[:3] == ["/opt/bin/agy", "-p", native_request.prompt]
    assert "--model" in command
    assert command[command.index("--model") + 1] == "gemini-3-pro"
    assert "--dangerously-skip-permissions" in command
    assert native_request.artifact_root is not None
    assert native_request.provider_log_path == native_request.artifact_root / "provider.log"
    assert native_request.artifact_root.parent.name == "native-agent-runner"
    assert command[command.index("--log-file") + 1] == str(native_request.provider_log_path)
    assert native_request.stdin_prompt is False
    assert native_request.command_redactions == [native_request.prompt]
    assert native_request.env is not None
    assert native_request.env["GEMINI_HOME"] == str(
        workspace.workspace_path / ".agent_home" / ".gemini"
    )
    assert native_request.events_path is None

    settings_path = (
        workspace.workspace_path / ".agent_home" / ".gemini" / "antigravity-cli" / "settings.json"
    )
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings == {
        "artifactReviewPolicy": "agent-decides",
        "enableTerminalSandbox": True,
        "toolPermission": "proceed-in-sandbox",
    }
    assert provider_metadata["provider"] == "antigravity"
    assert provider_metadata["tool_permission"] == "proceed-in-sandbox"
    assert provider_metadata["noninteractive_tool_confirmation_bypass"] is True
    assert provider_metadata["log_file"] == str(native_request.provider_log_path)
    assert provider_metadata["gemini_home"] == str(
        workspace.workspace_path / ".agent_home" / ".gemini"
    )


def test_antigravity_fanout_namespace_does_not_migrate_shared_repository_files(
    tmp_path: Path,
) -> None:
    """Native read-only nodes keep provider setup out of the shared repository."""
    workspace = _make_workspace(tmp_path)
    (workspace.repo_path / ".gemini" / "skills" / "legacy").mkdir(parents=True)

    _, _, metadata = build_antigravity_native_command(
        AntigravityCommandConfig(
            adapter=AntigravityCliRuntimeAdapter(executable="/opt/bin/agy"),
            workspace=workspace,
            request=WorkerRequest(
                repo_url="https://example.com/repo.git",
                task_text="inspect",
                scratch_namespace="node-activity:v1:plan:node:1",
            ),
            prompt="inspect",
            runtime_settings=CliRuntimeSettings(),
            native_sandbox_enabled=True,
        )
    )

    assert not (workspace.repo_path / ".agents").exists()
    assert "copied_workspace_skills" not in metadata["migration_actions"]


def test_antigravity_workspace_migration_replaces_symlink_and_copies_legacy_config(
    tmp_path: Path,
) -> None:
    workspace = _make_workspace(tmp_path / "workspace")
    legacy_gemini_home = tmp_path / "legacy-gemini"
    legacy_gemini_home.mkdir()
    (legacy_gemini_home / "GEMINI.md").write_text("global rules\n", encoding="utf-8")
    (legacy_gemini_home / "skills" / "global-skill").mkdir(parents=True)
    (legacy_gemini_home / "skills" / "global-skill" / "SKILL.md").write_text(
        "---\nname: global\n---\n",
        encoding="utf-8",
    )
    (legacy_gemini_home / "settings.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "remote": {
                        "url": "https://example.com/sse",
                        "httpUrl": "https://example.com/unused",
                        "header": "kept",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    oauth_token_path = legacy_gemini_home / "antigravity-cli" / "antigravity-oauth-token"
    oauth_token_path.parent.mkdir(parents=True)
    oauth_token_path.write_text("dummy token", encoding="utf-8")
    legacy_workspace_skills = workspace.repo_path / ".gemini" / "skills" / "local-skill"
    legacy_workspace_skills.mkdir(parents=True)
    (legacy_workspace_skills / "SKILL.md").write_text("---\nname: local\n---\n", encoding="utf-8")
    (workspace.repo_path / ".gemini" / "settings.json").write_text(
        json.dumps({"mcpServers": {"local": {"httpUrl": "https://example.com/ws"}}}),
        encoding="utf-8",
    )
    git_exclude = workspace.repo_path / ".git" / "info" / "exclude"
    git_exclude.parent.mkdir(parents=True)
    git_exclude.write_text("# local excludes\n", encoding="utf-8")
    agent_home = workspace.workspace_path / ".agent_home"
    agent_home.mkdir()
    (agent_home / ".gemini").symlink_to(legacy_gemini_home, target_is_directory=True)

    _, _, metadata = build_antigravity_native_command(
        AntigravityCommandConfig(
            adapter=AntigravityCliRuntimeAdapter(executable="/opt/bin/agy"),
            workspace=workspace,
            request=WorkerRequest(repo_url="https://example.com/repo.git", task_text="run"),
            prompt="run",
            runtime_settings=CliRuntimeSettings(),
            native_sandbox_enabled=True,
        )
    )

    gemini_home = agent_home / ".gemini"
    assert not gemini_home.is_symlink()
    assert (gemini_home / "GEMINI.md").read_text(encoding="utf-8") == "global rules\n"
    assert (gemini_home / "antigravity-cli" / "skills" / "global-skill" / "SKILL.md").exists()
    assert json.loads((gemini_home / "config" / "mcp_config.json").read_text()) == {
        "mcpServers": {"remote": {"header": "kept", "serverUrl": "https://example.com/sse"}}
    }
    assert (workspace.repo_path / ".agents" / "skills" / "local-skill" / "SKILL.md").exists()
    assert json.loads((workspace.repo_path / ".agents" / "mcp_config.json").read_text()) == {
        "mcpServers": {"local": {"serverUrl": "https://example.com/ws"}}
    }
    assert ".agents/" in git_exclude.read_text(encoding="utf-8").splitlines()
    assert not (legacy_gemini_home / "antigravity-cli" / "settings.json").exists()
    assert not (gemini_home / "antigravity-cli" / "antigravity-oauth-token").exists()
    assert "replaced_symlinked_gemini_home" in metadata["migration_actions"]
    assert "excluded_workspace_agents_from_git" in metadata["migration_actions"]
    assert "symlinked_oauth_token" not in metadata["migration_actions"]


def test_antigravity_workspace_migration_copy_errors_are_best_effort(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = _make_workspace(tmp_path / "workspace")
    legacy_gemini_home = tmp_path / "legacy-gemini"
    (legacy_gemini_home / "skills" / "global-skill").mkdir(parents=True)
    agent_home = workspace.workspace_path / ".agent_home"
    agent_home.mkdir()
    (agent_home / ".gemini").symlink_to(legacy_gemini_home, target_is_directory=True)

    def _raise_copy_error(*_args, **_kwargs):
        raise OSError("blocked legacy skills")

    monkeypatch.setattr(
        "workers.antigravity_cli_worker_native.shutil.copytree",
        _raise_copy_error,
    )

    command, _, metadata = build_antigravity_native_command(
        AntigravityCommandConfig(
            adapter=AntigravityCliRuntimeAdapter(executable="/opt/bin/agy"),
            workspace=workspace,
            request=WorkerRequest(repo_url="https://example.com/repo.git", task_text="run"),
            prompt="run",
            runtime_settings=CliRuntimeSettings(),
            native_sandbox_enabled=True,
        )
    )

    assert command[:2] == ["/opt/bin/agy", "-p"]
    assert "copied_global_skills" not in metadata["migration_actions"]
    assert "replaced_symlinked_gemini_home" in metadata["migration_actions"]


def test_antigravity_write_json_handles_parent_mkdir_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    target = tmp_path / "readonly" / "mcp_config.json"
    original_mkdir = Path.mkdir

    def _raise_target_mkdir_error(path: Path, *args: object, **kwargs: object) -> None:
        if path == target.parent:
            raise OSError("blocked config directory")
        original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _raise_target_mkdir_error)

    assert _write_json_if_missing(target, {"mcpServers": {}}) is False
    assert not target.exists()


def test_antigravity_copytree_handles_parent_mkdir_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "source-skills"
    source.mkdir()
    target = tmp_path / "readonly" / "skills"
    original_mkdir = Path.mkdir

    def _raise_target_mkdir_error(path: Path, *args: object, **kwargs: object) -> None:
        if path == target.parent:
            raise OSError("blocked skills directory")
        original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _raise_target_mkdir_error)

    assert _copytree_if_missing(source, target) is False
    assert not target.exists()


def test_antigravity_copytree_cleans_partial_target_on_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "source-skills"
    source.mkdir()
    target = tmp_path / "agent-home" / "skills"

    def _raise_after_partial_copy(source_path: Path, target_path: Path) -> None:
        assert source_path == source
        target_path.mkdir(parents=True)
        (target_path / "partial.txt").write_text("partial\n", encoding="utf-8")
        raise OSError("interrupted copy")

    monkeypatch.setattr(
        "workers.antigravity_cli_worker_native.shutil.copytree",
        _raise_after_partial_copy,
    )

    assert _copytree_if_missing(source, target) is False
    assert not target.exists()


def test_antigravity_copy_file_handles_parent_mkdir_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "GEMINI.md"
    source.write_text("rules\n", encoding="utf-8")
    target = tmp_path / "readonly" / "GEMINI.md"
    original_mkdir = Path.mkdir

    def _raise_target_mkdir_error(path: Path, *args: object, **kwargs: object) -> None:
        if path == target.parent:
            raise OSError("blocked file directory")
        original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _raise_target_mkdir_error)

    assert _copy_file_if_missing(source, target) is False
    assert not target.exists()


def test_antigravity_git_exclude_update_is_idempotent(tmp_path: Path) -> None:
    repo_path = tmp_path / "repo"
    exclude_path = repo_path / ".git" / "info" / "exclude"
    exclude_path.parent.mkdir(parents=True)
    exclude_path.write_text("# local excludes\n.agents/\n", encoding="utf-8")

    assert _exclude_local_git_path_if_present(repo_path, ".agents/") is False
    assert exclude_path.read_text(encoding="utf-8") == "# local excludes\n.agents/\n"


def test_antigravity_git_exclude_update_creates_missing_exclude(tmp_path: Path) -> None:
    repo_path = tmp_path / "repo"
    git_dir = repo_path / ".git"
    git_dir.mkdir(parents=True)

    assert _exclude_local_git_path_if_present(repo_path, ".agents/") is True
    assert (git_dir / "info" / "exclude").read_text(encoding="utf-8") == ".agents/\n"


def test_antigravity_git_exclude_update_supports_gitdir_file(tmp_path: Path) -> None:
    repo_path = tmp_path / "repo"
    repo_path.mkdir()
    worktree_git_dir = tmp_path / "git-common" / "worktrees" / "repo"
    (repo_path / ".git").write_text(
        "gitdir: ../git-common/worktrees/repo\n",
        encoding="utf-8",
    )

    assert _exclude_local_git_path_if_present(repo_path, ".agents/") is True
    assert (worktree_git_dir / "info" / "exclude").read_text(encoding="utf-8") == ".agents/\n"


def test_antigravity_workspace_migration_skips_inaccessible_candidate_home(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = _make_workspace(tmp_path / "workspace")
    blocked_home = Path("/root/.gemini")

    def _candidate_gemini_homes(_adapter, _symlink_source):
        yield blocked_home

    original_exists = Path.exists

    def _exists(path: Path, *args: object, **kwargs: object) -> bool:
        if path == blocked_home:
            raise PermissionError("blocked root gemini home")
        return original_exists(path, *args, **kwargs)

    monkeypatch.setattr(
        "workers.antigravity_cli_worker_native._candidate_gemini_homes",
        _candidate_gemini_homes,
    )
    monkeypatch.setattr(Path, "exists", _exists)

    command, _, metadata = build_antigravity_native_command(
        AntigravityCommandConfig(
            adapter=AntigravityCliRuntimeAdapter(executable="/opt/bin/agy"),
            workspace=workspace,
            request=WorkerRequest(repo_url="https://example.com/repo.git", task_text="run"),
            prompt="run",
            runtime_settings=CliRuntimeSettings(),
            native_sandbox_enabled=True,
        )
    )

    assert command[:2] == ["/opt/bin/agy", "-p"]
    assert metadata["migration_actions"] == []
    assert (workspace.workspace_path / ".agent_home" / ".gemini").is_dir()


def test_antigravity_worker_read_only_uses_strict_tool_permission(tmp_path: Path) -> None:
    worker, workspace = _make_worker(tmp_path, tool_permission="always-proceed")

    worker._build_native_agent_run_request(
        WorkerRequest(
            repo_url="https://example.com/repo.git",
            task_text="Inspect only",
            constraints={"read_only": True},
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        ),
        workspace=workspace,
        runtime_settings=CliRuntimeSettings(),
        runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        system_prompt_override="system prompt",
    )

    settings_path = (
        workspace.workspace_path / ".agent_home" / ".gemini" / "antigravity-cli" / "settings.json"
    )
    assert json.loads(settings_path.read_text(encoding="utf-8"))["toolPermission"] == "strict"


def test_antigravity_worker_permission_grant_controls_tool_permission(tmp_path: Path) -> None:
    worker, workspace = _make_worker(tmp_path, tool_permission="always-proceed")

    for granted_permission, expected_tool_permission in (
        ("read_only", "request-review"),
        ("workspace_write", "always-proceed"),
    ):
        worker._build_native_agent_run_request(
            WorkerRequest(
                repo_url="https://example.com/repo.git",
                task_text="Apply a bounded change",
                constraints={"granted_permission": granted_permission},
                runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            ),
            workspace=workspace,
            runtime_settings=CliRuntimeSettings(),
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            system_prompt_override="system prompt",
        )

        settings_path = (
            workspace.workspace_path
            / ".agent_home"
            / ".gemini"
            / "antigravity-cli"
            / "settings.json"
        )
        assert (
            json.loads(settings_path.read_text(encoding="utf-8"))["toolPermission"]
            == expected_tool_permission
        )


def test_antigravity_worker_restricted_mutation_requests_workspace_write(tmp_path: Path) -> None:
    worker, workspace = _make_worker(tmp_path)

    result = worker._execute_native_runtime(
        WorkerRequest(
            repo_url="https://example.com/repo.git",
            task_text="Apply a bounded change",
            constraints={"granted_permission": "read_only"},
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        ),
        workspace=workspace,
        runtime_settings=CliRuntimeSettings(),
        runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        system_prompt_override="system prompt",
        cancel_token=None,
    )

    assert result.status == "failure"
    assert result.failure_kind == "permission_denied"
    assert result.requested_permission == "workspace_write"
    assert result.next_action_hint == "request_higher_permission"
    assert not (workspace.workspace_path / ".code-agent" / "native-agent-runner").exists()


def test_antigravity_worker_maps_auth_failure_to_provider_auth(tmp_path: Path) -> None:
    worker, _ = _make_worker(tmp_path)
    result = worker._build_worker_result_from_native_run(
        _make_workspace(tmp_path / "manual"),
        NativeAgentRunResult(
            status="failure",
            summary="Native agent command exited with code 2.",
            command="agy --print [REDACTED]",
            exit_code=2,
            duration_seconds=0.1,
            timed_out=False,
            stderr="authentication failed: keyring is locked",
        ),
        WorkerRuntimeMode.NATIVE_AGENT,
        None,
        {"provider": "antigravity"},
    )

    assert isinstance(result, WorkerResult)
    assert result.failure_kind == "provider_auth"


def test_antigravity_worker_maps_permission_denial_to_permission_denied(tmp_path: Path) -> None:
    worker, _ = _make_worker(tmp_path)
    result = worker._build_worker_result_from_native_run(
        _make_workspace(tmp_path / "manual"),
        NativeAgentRunResult(
            status="failure",
            summary="Native agent command exited with code 3.",
            command="agy --print [REDACTED]",
            exit_code=3,
            duration_seconds=0.1,
            timed_out=False,
            stderr="permission denied by tool permission policy",
        ),
        WorkerRuntimeMode.NATIVE_AGENT,
        None,
        {"provider": "antigravity"},
    )

    assert result.failure_kind == "permission_denied"
    assert result.next_action_hint == "request_higher_permission"
    assert result.requested_permission == "workspace_write"


def test_antigravity_workspace_migration_does_not_copy_host_token(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = _make_workspace(tmp_path / "workspace")
    legacy_gemini_home = tmp_path / "legacy-gemini"

    oauth_token_path = legacy_gemini_home / "antigravity-cli" / "antigravity-oauth-token"
    oauth_token_path.parent.mkdir(parents=True)
    oauth_token_path.write_text("dummy token", encoding="utf-8")

    agent_home = workspace.workspace_path / ".agent_home"
    agent_home.mkdir()
    (agent_home / ".gemini").symlink_to(legacy_gemini_home, target_is_directory=True)

    # Mock Path.symlink_to to raise an OSError to trigger the fallback
    original_symlink_to = Path.symlink_to

    def _mock_symlink_to(self, *args, **kwargs):
        if self.name == "antigravity-oauth-token":
            raise OSError("Mocked symlink failure")
        return original_symlink_to(self, *args, **kwargs)

    monkeypatch.setattr("pathlib.Path.symlink_to", _mock_symlink_to)

    _, _, metadata = build_antigravity_native_command(
        AntigravityCommandConfig(
            adapter=AntigravityCliRuntimeAdapter(executable="/opt/bin/agy"),
            workspace=workspace,
            request=WorkerRequest(repo_url="https://example.com/repo.git", task_text="run"),
            prompt="run",
            runtime_settings=CliRuntimeSettings(),
            native_sandbox_enabled=True,
        )
    )

    gemini_home = agent_home / ".gemini"
    target_token = gemini_home / "antigravity-cli" / "antigravity-oauth-token"

    assert not target_token.is_symlink()
    assert not target_token.exists()
    assert oauth_token_path.read_text() == "dummy token"
    assert "copied_oauth_token" not in metadata["migration_actions"]
    assert "symlinked_oauth_token" not in metadata["migration_actions"]
