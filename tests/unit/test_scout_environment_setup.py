"""Read-only scout environment policy."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from orchestrator.nodes.provisioning import build_init_environment_node
from orchestrator.state import OrchestratorState
from orchestrator.task_spec import build_task_spec
from workers import WorkerResult


def _scout_state(setup_commands: list[str] | None = None) -> OrchestratorState:
    repo = "https://github.com/example/scout"
    goal = "Read the README and report suggested documentation improvements"
    constraints = {"task_type": "scout", "read_only": True}
    spec = build_task_spec(
        task_text=goal, repo_url=repo, target_branch="master", constraints=constraints
    )
    if setup_commands:
        spec = spec.model_copy(update={"setup_commands": setup_commands})
    return OrchestratorState(
        task={"task_id": "scout", "repo_url": repo, "task_text": goal, "constraints": constraints},
        task_spec=spec,
        dispatch={"workspace_id": "scout-workspace"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("dependency_file", ["requirements.txt", "poetry.lock", "package.json"])
async def test_scout_skips_automatic_dependency_setup(tmp_path: Path, dependency_file: str) -> None:
    (tmp_path / dependency_file).write_text("fixture", encoding="utf-8")
    manager = MagicMock()
    manager.get_workspace.return_value.repo_path = tmp_path
    shell = AsyncMock()
    run = build_init_environment_node(manager, shell)

    result = await run(_scout_state())

    assert result["current_step"] == "init_environment"
    assert result["result"] is None
    shell.run.assert_not_awaited()
    assert sorted(path.name for path in tmp_path.iterdir()) == [dependency_file]


@pytest.mark.asyncio
async def test_scout_keeps_explicitly_configured_setup(tmp_path: Path) -> None:
    (tmp_path / "requirements.txt").write_text("fixture", encoding="utf-8")
    manager = MagicMock()
    manager.get_workspace.return_value.repo_path = tmp_path
    shell = AsyncMock()
    shell.run.return_value = WorkerResult(status="success", summary="configured setup")
    setup = "printf 'explicit setup'"
    run = build_init_environment_node(manager, shell)

    result = await run(_scout_state([setup]))

    assert result["result"].status == "success"
    request = shell.run.call_args.args[0]
    assert request.task_text == setup
    shell.run.assert_awaited_once()
