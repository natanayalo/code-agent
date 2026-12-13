"""Verify model planning, deterministic fallback, and durable plan restoration."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from db.enums import TimelineEventType
from orchestrator.brain import RuleBasedOrchestratorBrain
from orchestrator.decomposition import decompose_task_plan
from orchestrator.execution_resume_service import restore_task_plan_from_events
from orchestrator.graph import build_generate_task_spec_and_route_node, check_approval
from orchestrator.nodes.ingestion import classify_task, ingest_task
from orchestrator.repo_profile import RepoProfile
from orchestrator.state import OrchestratorState, TaskSpec
from workers import WorkerResult

PILOT_TASK = (
    "Add the M32-6 note to docs/status.md for review, run git diff --check, and deliver a Draft PR."
)


def _state(text: str) -> OrchestratorState:
    state = OrchestratorState(
        task={
            "task_text": text,
            "repo_url": "https://github.com/natanayalo/code-agent",
            "branch": "master",
        }
    )
    state.normalized_task_text = ingest_task(state)["normalized_task_text"]
    state.task_kind = classify_task(state)["task_kind"]
    return state


def _proposal(shape: str, *, question: str | None = None, steps: list | None = None) -> dict:
    return {"shape": shape, "steps": steps or [], "question": question}


def _planner(proposal: dict) -> AsyncMock:
    worker = AsyncMock()
    worker.run.return_value = WorkerResult(
        status="success", summary="Planning complete", json_payload={"execution_plan": proposal}
    )
    return worker


def _node(planner: AsyncMock | None):
    brain = RuleBasedOrchestratorBrain(planner_worker=planner) if planner is not None else None
    return build_generate_task_spec_and_route_node(frozenset({"codex"}), orchestrator_brain=brain)


def _planning(response: dict) -> dict:
    event = response["timeline_events"][0]
    assert event.event_type == TimelineEventType.TASK_SPEC_AND_ROUTE_GENERATED
    return event.payload["execution_planning"]


@pytest.mark.asyncio
async def test_pilot_note_with_review_in_scope_runs_once() -> None:
    state = _state(PILOT_TASK)
    assert state.task_kind == "ambiguous"
    worker = _planner(_proposal("single"))
    response = await _node(worker)(state)
    assert response["task_plan"] is None
    assert _planning(response) == {"shape": "single", "source": "model"}
    assert response["task_spec"]["delivery_mode"] == "draft_pr"
    worker.run.assert_awaited_once()
    request = worker.run.await_args.args[0]
    assert "execution_plan" in request.response_schema["properties"]
    assert request.constraints["read_only"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["timeout", "invalid_plan", "invalid_schema", "long_node_id"])
async def test_planner_failure_falls_back_to_a_single_run(error: str) -> None:
    patch_id = "a" * 256 if error == "long_node_id" else "1"
    worker = _planner(
        _proposal(
            "split",
            steps=[
                {
                    "step_id": patch_id,
                    "title": "Patch",
                    "expected_outcome": "Change",
                    "kind": "implement",
                    "depends_on": ["2"] if error == "invalid_plan" else [],
                },
                {
                    "step_id": "2",
                    "title": "Check",
                    "expected_outcome": "Checked",
                    "kind": "verify",
                    "depends_on": [patch_id],
                },
            ],
        )
    )
    if error == "timeout":
        worker.run.side_effect = TimeoutError
    elif error == "invalid_schema":
        worker = _planner(_proposal("unknown"))
    response = await _node(worker)(_state(PILOT_TASK))
    assert response["task_plan"] is None
    assert _planning(response) == {
        "shape": "single",
        "source": "fallback",
        "fallback_reason": "timeout" if error == "timeout" else "invalid_plan",
    }


@pytest.mark.asyncio
async def test_valid_model_split_is_restored_and_keeps_broker_scope() -> None:
    worker = _planner(
        _proposal(
            "split",
            steps=[
                {
                    "step_id": "patch",
                    "title": "Update API and tests",
                    "expected_outcome": "Patch ready",
                    "kind": "implement",
                    "depends_on": [],
                },
                {
                    "step_id": "check",
                    "title": "Exercise the changed API",
                    "expected_outcome": "Tests pass",
                    "kind": "verify",
                    "depends_on": ["patch"],
                },
            ],
        )
    )
    response = await _node(worker)(_state("Update the API and deliver a Draft PR."))
    assert _planning(response) == {"shape": "split", "source": "model"}
    plan = restore_task_plan_from_events(response["timeline_events"])
    assert plan is not None
    assert plan.model_dump() == response["task_plan"]
    spec = TaskSpec.model_validate(response["task_spec"])
    split = decompose_task_plan(plan, spec)
    assert split.status == "decomposed"
    assert [node.depends_on for node in split.nodes] == [[], ["patch"]]
    assert all(node.task_spec.repo_url == spec.repo_url for node in split.nodes)
    assert all(node.task_spec.delivery_mode == "draft_pr" for node in split.nodes)


@pytest.mark.asyncio
async def test_split_steps_are_checked_against_repository_protected_paths() -> None:
    state = _state("Update the event handler and deliver a Draft PR.")
    state.repo_profile = RepoProfile(protected_paths=["private/config.yml"])
    worker = _planner(
        _proposal(
            "split",
            steps=[
                {
                    "step_id": "patch",
                    "title": "Update private/config.yml",
                    "expected_outcome": "Patch ready",
                    "kind": "implement",
                    "depends_on": [],
                },
                {
                    "step_id": "verify",
                    "title": "Check event handling",
                    "expected_outcome": "Checks pass",
                    "kind": "verify",
                    "depends_on": ["patch"],
                },
            ],
        )
    )
    response = await _node(worker)(state)
    assert _planning(response)["shape"] == "split"
    assert response["task_spec"]["requires_permission"]
    assert response["task_spec"]["permission_reason"] == "Task may affect protected paths"


@pytest.mark.asyncio
async def test_clarification_question_is_durable() -> None:
    worker = _planner(_proposal("clarify", question="Which endpoint should change?"))
    response = await _node(worker)(_state("Change the endpoint response."))
    assert response["task_spec"]["requires_clarification"]
    assert response["task_spec"]["clarification_questions"] == ["Which endpoint should change?"]
    assert response["task_plan"] is None
    assert _planning(response)["source"] == "model"


@pytest.mark.asyncio
async def test_planner_failure_preserves_existing_clarification() -> None:
    worker = _planner(_proposal("single"))
    worker.run.side_effect = TimeoutError
    response = await _node(worker)(_state("Fix it"))
    assert response["task_spec"]["requires_clarification"]
    assert response["task_plan"] is None
    assert _planning(response) == {
        "shape": "clarify",
        "source": "task_spec",
        "fallback_reason": "timeout",
    }


@pytest.mark.asyncio
async def test_planner_failure_preserves_existing_approval_gate() -> None:
    worker = _planner(_proposal("single"))
    worker.run.side_effect = TimeoutError
    state = _state("Delete all generated files in the project and deliver a Draft PR.")
    response = await _node(worker)(state)
    contract = state.model_copy(
        update={"task_spec": TaskSpec.model_validate(response["task_spec"])}
    )
    approval = check_approval(contract)
    assert approval["approval"]["required"]
    assert _planning(response)["shape"] == "single"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "task_kind", "spec_type"),
    [
        ("Fix a bug in optimizer.py. Do NOT refactor adjacent logic.", "implementation", "bugfix"),
        ("Fix memory leak in planning engine without refactoring.", "implementation", "bugfix"),
        ("Fix solver error. Avoid refactoring adjacent modules.", "implementation", "bugfix"),
        ("Fix bug in optimizer. Never restructure existing models.", "implementation", "bugfix"),
        ("Refactor architecture across files in orchestrator", "architecture", "refactor"),
        (
            "Do not refactor the database layer. Refactor architecture across files.",
            "architecture",
            "refactor",
        ),
        (
            "Do not refactor the database layer but redesign the task parser.",
            "architecture",
            "refactor",
        ),
    ],
)
async def test_existing_classification_does_not_decide_execution_shape(
    text: str, task_kind: str, spec_type: str
) -> None:
    state = _state(text)
    response = await _node(None)(state)
    assert state.task_kind == task_kind
    assert response["task_spec"]["task_type"] == spec_type
    assert response["task_plan"] is None
    assert _planning(response)["shape"] == "single"
