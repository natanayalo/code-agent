"""Exercise planner-only Codex settings through the task service and planning node."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from apps.api.progress import create_outbound_http_clients
from apps.api.task_service_factory import build_task_service_from_env
from orchestrator.graph import build_generate_task_spec_and_route_node
from orchestrator.state import OrchestratorState
from workers.base import WorkerRequest, WorkerResult
from workers.codex_cli_worker import CodexCliWorker


@pytest.mark.anyio
async def test_managed_planner_model_is_scoped_to_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clients = create_outbound_http_clients()
    service = build_task_service_from_env(
        {
            "CODE_AGENT_ENABLE_TASK_SERVICE": "1",
            "DATABASE_URL": f"sqlite+pysqlite:///{tmp_path / 'planner.db'}",
            "CODE_AGENT_CODEX_MODEL": "gpt-6-luna",
            "CODE_AGENT_CODEX_REASONING_EFFORT": "high",
            "CODE_AGENT_CODEX_PLANNER_MODEL": "gpt-6.2-sol",
            "CODE_AGENT_CODEX_PLANNER_REASONING_EFFORT": "medium",
        },
        outbound_http_clients=clients,
    )
    try:
        assert service is not None
        worker = service.worker.get_worker("codex")
        assert isinstance(worker, CodexCliWorker)
        call = AsyncMock(
            return_value=WorkerResult(
                status="success",
                summary="One bounded task",
                json_payload={"execution_plan": {"shape": "single", "steps": [], "question": None}},
            )
        )
        monkeypatch.setattr(worker, "run", call)
        constraints = {"codex_model": "gpt-6-luna", "codex_reasoning_effort": "high"}
        state = OrchestratorState.model_validate(
            {
                "task": {
                    "task_text": "Read the first heading in README.md",
                    "constraints": constraints,
                }
            }
        )
        node = build_generate_task_spec_and_route_node(
            frozenset({"codex"}), orchestrator_brain=service.orchestrator_brain
        )
        await node(state)

        call.assert_awaited_once()
        planner_request = call.await_args.args[0]
        planned = worker._resolve_request_model_execution(planner_request)
        executed = worker._resolve_request_model_execution(
            WorkerRequest(task_text=state.task.task_text, constraints=state.task.constraints)
        )
        assert planned is not None and executed is not None
        assert (planned.model, planned.reasoning_effort) == ("gpt-6.2-sol", "medium")
        assert (executed.model, executed.reasoning_effort) == ("gpt-6-luna", "high")
        assert state.task.constraints == constraints
    finally:
        await clients.telegram.aclose()
        await clients.webhook.aclose()
