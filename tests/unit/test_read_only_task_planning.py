"""Execution planning preserves a task's read-only authority."""

from orchestrator.brain import ExecutionPlanSuggestion, ProposedPlanStep
from orchestrator.execution_planning import resolve_execution_plan
from orchestrator.state import OrchestratorState
from orchestrator.task_spec import build_task_spec_for_request


def _read_only_state() -> OrchestratorState:
    return OrchestratorState.model_validate(
        {
            "task": {
                "task_text": "Audit cancellation races in the webhook handler",
                "constraints": {"read_only": True},
            },
            "task_kind": "ambiguous",
        }
    )


def test_model_can_propose_parallel_safe_read_only_inspections() -> None:
    state = _read_only_state()
    proposal = ExecutionPlanSuggestion(
        shape="split",
        question=None,
        steps=[
            ProposedPlanStep(
                step_id="handler",
                title="Trace handler",
                expected_outcome="Handler paths",
                kind="inspect",
                depends_on=[],
            ),
            ProposedPlanStep(
                step_id="workflow",
                title="Trace cancellation",
                expected_outcome="Cancellation paths",
                kind="inspect",
                depends_on=[],
            ),
            ProposedPlanStep(
                step_id="check",
                title="Compare ordering",
                expected_outcome="Race assessment",
                kind="verify",
                depends_on=["handler", "workflow"],
            ),
        ],
    )

    _, plan, audit = resolve_execution_plan(
        state,
        build_task_spec_for_request(state.task, task_kind=state.task_kind, task_plan=None),
        proposal,
        None,
    )

    assert audit == {"shape": "split", "source": "model"}
    assert plan is not None
    assert [step.depends_on for step in plan.steps] == [[], [], ["handler", "workflow"]]
    assert [step.execution_mode for step in plan.steps] == ["read_only"] * 3
    assert [step.parallel_safe for step in plan.steps] == [True, True, False]
    assert [step.aggregation_role for step in plan.steps] == ["context", "context", "validation"]


def test_model_cannot_add_implementation_to_read_only_task() -> None:
    state = _read_only_state()
    spec = build_task_spec_for_request(state.task, task_kind=state.task_kind, task_plan=None)
    proposal = ExecutionPlanSuggestion(
        shape="split",
        question=None,
        steps=[
            ProposedPlanStep(
                step_id="patch",
                title="Patch handler",
                expected_outcome="Patch ready",
                kind="implement",
                depends_on=[],
            ),
            ProposedPlanStep(
                step_id="check",
                title="Check handler",
                expected_outcome="Verified",
                kind="verify",
                depends_on=["patch"],
            ),
        ],
    )

    resolved, plan, audit = resolve_execution_plan(state, spec, proposal, None)

    assert resolved == spec
    assert plan is None
    assert audit == {"shape": "single", "source": "fallback", "fallback_reason": "invalid_plan"}
