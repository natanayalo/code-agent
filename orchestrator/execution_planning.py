"""Validate model-proposed execution shape against the authorized task."""

from __future__ import annotations

from orchestrator.brain import ExecutionPlanSuggestion
from orchestrator.decomposition import MAX_DECOMPOSED_NODES, decompose_task_plan
from orchestrator.execution_types import POST_TERMINAL_QUALITY_EVALUATION_CONSTRAINT
from orchestrator.state import (
    AggregationRole,
    OrchestratorState,
    TaskPlan,
    TaskPlanStep,
    TaskSpec,
    is_task_read_only,
)

_STEP_ROLES: dict[str, AggregationRole] = {
    "inspect": "context",
    "implement": "mutation",
    "verify": "validation",
}
_NODE_ID_LIMIT = 255  # execution_plan_nodes.node_id


def _validate_split(
    state: OrchestratorState, spec: TaskSpec, suggestion: ExecutionPlanSuggestion
) -> TaskPlan | None:
    steps = suggestion.steps
    if state.task.constraints.get(POST_TERMINAL_QUALITY_EVALUATION_CONSTRAINT) is True:
        return None
    if not 2 <= len(steps) <= MAX_DECOMPOSED_NODES:
        return None
    read_only = is_task_read_only(state.model_copy(update={"task_spec": spec}))
    has_implementation = any(step.kind == "implement" for step in steps)
    if (read_only and has_implementation) or (
        spec.delivery_mode == "draft_pr" and not has_implementation
    ):
        return None
    seen: set[str] = set()
    referenced: set[str] = set()
    validated_steps: list[TaskPlanStep] = []
    for step in steps:
        step_id = step.step_id.strip()
        title = step.title.strip()
        outcome = step.expected_outcome.strip()
        dependencies = set(step.depends_on)
        if (
            not 1 <= len(step_id) <= _NODE_ID_LIMIT
            or not title
            or not outcome
            or any("\x00" in value for value in (step_id, title, outcome))
            or step_id in seen
            or not dependencies <= seen
            or len(dependencies) != len(step.depends_on)
        ):
            return None
        seen.add(step_id)
        referenced.update(dependencies)
        validated_steps.append(
            TaskPlanStep(
                step_id=step_id,
                title=title,
                expected_outcome=outcome,
                depends_on=step.depends_on,
                node_kind=step.kind,
                aggregation_role=_STEP_ROLES[step.kind],
                execution_mode="read_only" if read_only else "mutable",
                parallel_safe=read_only and step.kind == "inspect",
            )
        )
    if referenced != seen - {validated_steps[-1].step_id}:
        return None
    plan = TaskPlan(triggered=True, complexity_reason="model_dependencies", steps=validated_steps)
    return plan if decompose_task_plan(plan, spec).status == "decomposed" else None


def resolve_execution_plan(
    state: OrchestratorState,
    spec: TaskSpec,
    suggestion: ExecutionPlanSuggestion | None,
    fallback_reason: str | None,
) -> tuple[TaskSpec, TaskPlan | None, dict[str, str | None]]:
    """Preserve the task's safety gates and recover when planning is unavailable."""
    if spec.requires_clarification:
        return (
            spec,
            None,
            {
                "shape": "clarify",
                "source": "task_spec",
                "fallback_reason": fallback_reason,
            },
        )
    if state.task_plan is not None:
        shape = "split" if state.task_plan.triggered else "single"
        return spec, state.task_plan, {"shape": shape, "source": "persisted"}
    if suggestion is not None:
        question = (suggestion.question or "").strip()
        if suggestion.shape == "single" and not suggestion.steps and not question:
            return spec, None, {"shape": "single", "source": "model"}
        if (
            suggestion.shape == "clarify"
            and question
            and "\x00" not in question
            and not suggestion.steps
        ):
            spec = spec.model_copy(
                update={
                    "requires_clarification": True,
                    "clarification_questions": [question],
                }
            )
            return spec, None, {"shape": "clarify", "source": "model"}
        if suggestion.shape == "split" and not question:
            plan = _validate_split(state, spec, suggestion)
            if plan is not None:
                return spec, plan, {"shape": "split", "source": "model"}
        fallback_reason = "invalid_plan"
    return (
        spec,
        None,
        {
            "shape": "single",
            "source": "fallback",
            "fallback_reason": fallback_reason or "missing_plan",
        },
    )
