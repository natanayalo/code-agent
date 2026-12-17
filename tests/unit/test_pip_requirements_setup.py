"""Exercise operator-scoped pip requirements provisioning."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from orchestrator.nodes.provisioning import build_init_environment_node
from orchestrator.state import OrchestratorState
from workers import WorkerResult


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_config", [False, True])
@pytest.mark.parametrize(
    ("repo_url", "extra_file", "expected_setup"),
    [
        (
            "https://github.com/natanayalo/SeenemAll.git",
            "requirements-dev.txt",
            "-r requirements-dev.txt",
        ),
        ("https://github.com/natanayalo/SeenemAll.git", None, "-r requirements.txt"),
        ("https://github.com/natanayalo/SeenemAll.git", "uv.lock", "uv sync"),
        ("https://github.com/natanayalo/Other.git", "requirements-dev.txt", None),
        ("https://example.org/natanayalo/SeenemAll.git", "requirements-dev.txt", None),
    ],
)
async def test_init_environment_uses_requirements_for_configured_repository(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    repo_url: str,
    extra_file: str | None,
    expected_setup: str | None,
    legacy_config: bool,
) -> None:
    if legacy_config:
        monkeypatch.setenv(
            "CODE_AGENT_PIP_REQUIREMENTS_REPOS", " other/repo, NatanAyalo/SeenemAll "
        )
    else:
        monkeypatch.setenv(
            "CODE_AGENT_REPOSITORY_CONFIG",
            '{"repos":{"seenemall":{"url":"https://github.com/natanayalo/SeenemAll.git",'
            '"pip_requirements":true}}}',
        )
    (tmp_path / "requirements.txt").write_text("pinned runtime requirements")
    if extra_file:
        (tmp_path / extra_file).touch()
    manager = MagicMock()
    manager.get_workspace.return_value.repo_path = tmp_path
    shell_worker = AsyncMock()
    shell_worker.run.return_value = WorkerResult(status="success", summary="ok")
    node = build_init_environment_node(manager, shell_worker)
    state = OrchestratorState(
        task={"task_id": "t1", "repo_url": repo_url, "task_text": "setup"},
        dispatch={"workspace_id": "ws-1"},
    )

    result = await node(state)

    if expected_setup is None:
        assert "Missing lockfile" in result["result"].summary
        shell_worker.run.assert_not_called()
    else:
        command = shell_worker.run.call_args_list[0][0][0].task_text
        assert expected_setup in command
        if extra_file != "uv.lock":
            assert 'TMPDIR="$PWD/.venv/.pip-tmp"' in command
            assert "--no-cache-dir" in command
