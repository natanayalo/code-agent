"""Unit tests for worker attempt usage capture, persistence, and stage identity resolution."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from db.base import Base
from db.enums import (
    CanonicalStage,
    CostUnit,
    OrchestrationRuntime,
    TaskStatus,
    TrafficSource,
    WorkerRuntimeMode,
)
from db.models import Session as ConversationSession
from db.models import Task, User, WorkerRun
from db.worker_reliability_models import WorkerAttemptUsage
from evaluation.provider_reliability_identity import resolve_stage_execution_identities
from evaluation.provider_reliability_models import ExecutionIdentity
from evaluation.worker_reliability_aggregator import aggregate_operational_window
from evaluation.worker_reliability_policy import build_default_stage_configs
from orchestrator.execution import TaskExecutionService
from orchestrator.execution_outcome_service import _persist_execution_outcome
from orchestrator.nodes.verification import build_verify_result_node
from orchestrator.review import review_result
from orchestrator.state import OrchestratorState, TaskRequest, VerificationReport, WorkerDispatch
from orchestrator.temporal.activities import _finalize_worker_activity_state
from repositories.worker_reliability import WorkerReliabilityRepository
from sandbox.codex_lease import MANAGED_CODEX_HOME_ENV
from sandbox.native_agent_executor import NativeAgentExecution, native_executor_workspace_handle
from tests.unit.task_execution_service_support import _StaticWorker
from workers import WorkerRequest, WorkerResult
from workers.antigravity_cli_adapter import AntigravityCliRuntimeAdapter
from workers.base import WorkerUsageContext
from workers.cli_runtime import CliRuntimeSettings
from workers.codex_cli_worker import CodexCliWorker
from workers.codex_exec_adapter import CodexExecCliRuntimeAdapter
from workers.codex_usage import CODEX_PRICING_VERSION
from workers.gemini_cli_worker import GeminiCliWorker


def _sqlite_session_factory(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'usage.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _seed_task(session: Session, task_id: str = "task-1") -> None:
    user = User(id="u-1", external_user_id="http:u1", display_name="Tester")
    conv = ConversationSession(
        id="s-1",
        user_id="u-1",
        channel="http",
        external_thread_id="t-1",
        status="active",
    )
    task = Task(
        id=task_id,
        session_id="s-1",
        repo_url="https://example.com/repo.git",
        branch="master",
        task_text="Investigate bug",
        status=TaskStatus.IN_PROGRESS,
        orchestration_runtime=OrchestrationRuntime.TEMPORAL,
    )
    session.add_all([user, conv, task])
    session.flush()


def test_codex_and_antigravity_emit_attempt_usages_on_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both native workers emit normalized attempt_usages with strict cost-unit rules."""
    workspace = native_executor_workspace_handle(
        workspace_path=tmp_path, repo_path=tmp_path, task_id="task-u"
    )
    monkeypatch.setenv(MANAGED_CODEX_HOME_ENV, str(tmp_path / "codex-home"))

    codex = CodexCliWorker(
        runtime_adapter=CodexExecCliRuntimeAdapter(model="gpt-6-luna", env={}),
        workspace_root=tmp_path,
        native_event_capture_enabled=False,
    )
    codex_events = (
        '{"type":"thread.started"}\n'
        '{"type":"item.completed","item":{"type":"agent_message","text":"Done"}}\n'
        '{"type":"turn.completed","usage":{"input_tokens":1000,"cached_input_tokens":200,'
        '"output_tokens":100,"reasoning_output_tokens":50}}\n'
    )
    with patch("workers.native_agent_runner.DockerNativeAgentExecutor") as executor:
        executor.return_value.run.return_value = NativeAgentExecution(
            subprocess.CompletedProcess(["codex"], 0, codex_events, ""),
            "completed",
            tmp_path / "manifest-codex.json",
        )
        codex_res = codex._execute_native_runtime(
            WorkerRequest(
                task_id="task-u",
                task_text="Fix it",
                constraints={"traffic_source": "benchmark"},
            ),
            workspace=workspace,
            runtime_settings=CliRuntimeSettings(),
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            system_prompt_override="sys",
            cancel_token=None,
        )
    assert codex_res.budget_usage is not None
    [codex_attempt] = codex_res.budget_usage["attempt_usages"]
    assert codex_attempt["worker_type"] == "codex"
    assert codex_attempt["stage"] == CanonicalStage.CODING.value
    assert codex_attempt["traffic_source"] == TrafficSource.BENCHMARK.value
    assert codex_attempt["usage_available"] is True
    assert codex_attempt["cost_unit"] == CostUnit.STANDARD_CREDITS.value
    assert codex_attempt["pricing_version"] == CODEX_PRICING_VERSION
    assert codex_attempt["billed_usd"] is None
    assert codex_attempt["estimated_credits"] is not None

    provider_home = tmp_path / "provider-home"
    token_path = provider_home / "antigravity-cli" / "antigravity-oauth-token"
    token_path.parent.mkdir(parents=True)
    token_path.write_text('{"token":{"access_token":"test-access","refresh_token":"test-refresh"}}')
    antigravity = GeminiCliWorker(
        runtime_adapter=AntigravityCliRuntimeAdapter(env={"GEMINI_HOME": str(provider_home)}),
        workspace_root=tmp_path,
        native_event_capture_enabled=True,
    )
    agy_events = (
        '{"type":"message","role":"assistant","content":"Investigated"}\n'
        '{"type":"result","status":"success","usage":{"input_tokens":420,"output_tokens":80,'
        '"total_tokens":500}}\n'
    )
    with patch("workers.native_agent_runner.DockerNativeAgentExecutor") as executor:
        executor.return_value.run.return_value = NativeAgentExecution(
            subprocess.CompletedProcess(["agy"], 0, agy_events, ""),
            "completed",
            tmp_path / "manifest-agy.json",
        )
        agy_res = antigravity._execute_native_runtime(
            WorkerRequest(task_id="task-u", task_text="Investigate", read_only=True),
            workspace=workspace,
            runtime_settings=CliRuntimeSettings(),
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            system_prompt_override="sys",
            cancel_token=None,
        )
    assert agy_res.budget_usage is not None
    [agy_attempt] = agy_res.budget_usage["attempt_usages"]
    assert agy_attempt["worker_type"] == "antigravity"
    assert agy_attempt["stage"] == CanonicalStage.INVESTIGATION.value
    assert agy_attempt["usage_available"] is True
    assert agy_attempt["cost_unit"] == CostUnit.UNKNOWN.value
    assert agy_attempt["billed_usd"] is None
    assert agy_attempt["estimated_credits"] is None
    assert agy_attempt["total_tokens"] == 500

    # Timeout / missing stream-json tokens emits usage_available=False with cost_unit=unknown
    with patch("workers.native_agent_runner.DockerNativeAgentExecutor") as executor:
        executor.return_value.run.return_value = NativeAgentExecution(
            subprocess.CompletedProcess(["agy"], 1, "plain stderr output", ""),
            "timeout",
            tmp_path / "manifest-agy-timeout.json",
        )
        agy_timeout = antigravity._execute_native_runtime(
            WorkerRequest(task_id="task-u", task_text="Investigate", read_only=True),
            workspace=workspace,
            runtime_settings=CliRuntimeSettings(),
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            system_prompt_override="sys",
            cancel_token=None,
        )
    assert agy_timeout.budget_usage is not None
    [timeout_attempt] = agy_timeout.budget_usage["attempt_usages"]
    assert timeout_attempt["usage_available"] is False
    assert timeout_attempt["cost_unit"] == CostUnit.UNKNOWN.value
    assert timeout_attempt["termination_reason"] == "timeout"


@pytest.mark.anyio
async def test_attempt_usages_persisted_across_failed_repair_verification_and_review(
    tmp_path: Path,
) -> None:
    """All attempts across failed primary, verification, repair, and review persist idempotently."""
    factory = _sqlite_session_factory(tmp_path)
    with factory() as session:
        _seed_task(session, "task-full")
        session.commit()

    # 1. Primary attempt 1 failed
    state = OrchestratorState(
        task=TaskRequest(
            task_id="task-full",
            repo_url="https://example.com/repo.git",
            task_text="Fix bug",
            constraints={"allow_independent_review": True},
        ),
        dispatch=WorkerDispatch(worker_type="codex"),
        result=WorkerResult(
            status="failure",
            summary="Tests failed",
            budget_usage={
                "attempt_usages": [
                    {
                        "attempt_id": "inv-1:1",
                        "worker_type": "codex",
                        "stage": "coding",
                        "model": "gpt-6-luna",
                        "reasoning_effort": "high",
                        "termination_reason": "error",
                        "usage_available": True,
                        "cost_unit": "standard_credits",
                        "pricing_version": CODEX_PRICING_VERSION,
                        "estimated_credits": 12.5,
                    }
                ]
            },
        ),
    )
    state, _ = _finalize_worker_activity_state(state.model_dump(), repair_execution=False)

    # 2. Independent verification attempt
    class _FakeVerifierWorker:
        async def run(
            self, request: WorkerRequest, system_prompt: str | None = None
        ) -> WorkerResult:
            assert isinstance(request.usage_context, WorkerUsageContext)
            assert request.usage_context.stage == CanonicalStage.VERIFICATION
            return WorkerResult(
                status="success",
                summary="VERDICT: PASSED",
                budget_usage={
                    "attempt_usages": [
                        {
                            "attempt_id": "inv-ver:1",
                            "worker_type": "antigravity",
                            "stage": "verification",
                            "model": "gemini-3.8-flash",
                            "reasoning_effort": "medium",
                            "usage_available": False,
                            "cost_unit": "unknown",
                        }
                    ]
                },
            )

    assert state.result is not None
    verification_state = state.model_copy(
        update={
            "task": state.task.model_copy(update={"constraints": {"read_only": True}}),
            "result": state.result.model_copy(update={"status": "success"}),
        }
    )
    verify_node = build_verify_result_node(
        enable_independent_verifier=True,
        worker=_FakeVerifierWorker(),  # type: ignore[arg-type]
    )
    verify_updates = await verify_node(verification_state)
    state = state.model_copy(update={"attempt_usages": verify_updates["attempt_usages"]})

    # 3. Repair attempt
    state = state.model_copy(
        update={
            "result": WorkerResult(
                status="success",
                summary="Repaired cleanly",
                files_changed=["src/app.py"],
                budget_usage={
                    "attempt_usages": [
                        {
                            "attempt_id": "inv-rep:1",
                            "worker_type": "codex",
                            "stage": "coding",
                            "model": "gpt-6-luna",
                            "reasoning_effort": "high",
                            "usage_available": True,
                            "cost_unit": "standard_credits",
                            "pricing_version": CODEX_PRICING_VERSION,
                            "estimated_credits": 7.5,
                        }
                    ]
                },
            )
        }
    )
    state, _ = _finalize_worker_activity_state(state.model_dump(), repair_execution=True)

    # 4. Review attempt
    class _FakeReviewWorker:
        async def run(
            self, request: WorkerRequest, system_prompt: str | None = None
        ) -> WorkerResult:
            return WorkerResult(
                status="success",
                summary="Clean",
                json_payload={
                    "reviewer_kind": "independent_reviewer",
                    "confidence": 1.0,
                    "outcome": "no_findings",
                    "findings": [],
                    "summary": "Clean",
                },
                budget_usage={
                    "attempt_usages": [
                        {
                            "attempt_id": "inv-rev:1",
                            "worker_type": "codex",
                            "stage": "review",
                            "model": "gpt-6.1-terra",
                            "reasoning_effort": "medium",
                            "usage_available": True,
                            "cost_unit": "standard_credits",
                            "pricing_version": CODEX_PRICING_VERSION,
                            "estimated_credits": 20.0,
                        }
                    ]
                },
            )

    state = state.model_copy(
        update={
            "verification": VerificationReport(status="passed", summary="Checks passed"),
        }
    )
    review_updates = await review_result(
        state,
        worker_factory={"codex": _FakeReviewWorker()},  # type: ignore[arg-type]
    )
    state = state.model_copy(update={"attempt_usages": review_updates["attempt_usages"]})

    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    _persist_execution_outcome(
        TaskExecutionService(session_factory=factory, worker=_StaticWorker()),
        task_id="task-full",
        state=state,
        started_at=now,
        finished_at=now,
        force_task_status=TaskStatus.COMPLETED,
        persist_friction_proposals=False,
    )

    with factory() as session:
        rows = list(
            session.scalars(
                select(WorkerAttemptUsage).where(WorkerAttemptUsage.task_id == "task-full")
            ).all()
        )
        # Re-inserting same attempt_id is idempotent
        repo = WorkerReliabilityRepository(session)
        repo.record_attempt_usage(
            attempt_id="inv-1:1",
            worker_type="codex",
            stage=CanonicalStage.CODING,
        )
        session.commit()
        rows_after = list(
            session.scalars(
                select(WorkerAttemptUsage).where(WorkerAttemptUsage.task_id == "task-full")
            ).all()
        )

    assert len(rows) == 4
    assert len(rows_after) == 4
    stages = {r.stage.value for r in rows_after}
    assert stages == {"coding", "verification", "review"}
    assert all(r.worker_run_id is not None for r in rows_after)
    codex_credits = sum(r.estimated_credits or 0.0 for r in rows_after if r.worker_type == "codex")
    assert codex_credits == pytest.approx(40.0)


def test_resolve_stage_execution_identities_allows_valid_multistage_codex() -> None:
    """Multi-stage Codex tasks with distinct per-stage models stay verified, not mixed."""
    expected = {
        "coding": ExecutionIdentity(provider="codex", model="gpt-6-luna", reasoning_effort="high"),
        "review": ExecutionIdentity(
            provider="codex", model="gpt-6.1-terra", reasoning_effort="medium"
        ),
    }
    usages = [
        {
            "worker_type": "codex",
            "stage": "coding",
            "model": "gpt-6-luna",
            "reasoning_effort": "high",
        },
        {
            "worker_type": "codex",
            "stage": "coding",
            "model": "gpt-6-luna",
            "reasoning_effort": "high",
        },
        {
            "worker_type": "codex",
            "stage": "review",
            "model": "gpt-6.1-terra",
            "reasoning_effort": "medium",
        },
    ]
    res = resolve_stage_execution_identities(usages, expected_stage_configs=expected)
    assert res.status == "verified"
    assert res.stage_identities["coding"].model == "gpt-6-luna"
    assert res.stage_identities["review"].model == "gpt-6.1-terra"

    # Mixed models WITHIN the same stage is still flagged
    mixed = [
        *usages,
        {
            "worker_type": "codex",
            "stage": "coding",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
        },
    ]
    res_mixed = resolve_stage_execution_identities(mixed, expected_stage_configs=expected)
    assert res_mixed.status == "mixed_execution_identity"

    # Stage policy mismatch is detected cleanly
    mismatch = [
        {
            "worker_type": "codex",
            "stage": "coding",
            "model": "gpt-6.1-terra",
            "reasoning_effort": "high",
        },
    ]
    res_mismatch = resolve_stage_execution_identities(mismatch, expected_stage_configs=expected)
    assert res_mismatch.status == "execution_identity_mismatch"
    assert res_mismatch.mismatched_stages == ("coding",)


def test_build_default_stage_configs_resolves_codex_verification_from_review_env() -> None:
    """Verification stage identity resolves via review env vars, not investigation env vars."""
    configs = build_default_stage_configs(
        env={
            "CODE_AGENT_CODEX_INVESTIGATION_MODEL": "inv-model",
            "CODE_AGENT_CODEX_INVESTIGATION_REASONING_EFFORT": "low",
            "CODE_AGENT_CODEX_REVIEW_MODEL": "rev-model",
            "CODE_AGENT_CODEX_REVIEW_REASONING_EFFORT": "high",
        }
    )
    codex = configs["codex"]
    assert codex[CanonicalStage.INVESTIGATION.value].model == "inv-model"
    assert codex[CanonicalStage.INVESTIGATION.value].reasoning_effort == "low"
    assert codex[CanonicalStage.VERIFICATION.value].model == "rev-model"
    assert codex[CanonicalStage.VERIFICATION.value].reasoning_effort == "high"
    assert codex[CanonicalStage.REVIEW.value].model == "rev-model"
    assert codex[CanonicalStage.REVIEW.value].reasoning_effort == "high"


def test_operational_aggregator_excludes_legacy_tasks_from_cost_denominator(
    tmp_path: Path,
) -> None:
    """Legacy incomplete-usage tasks must not dilute per-task credit cost averages."""
    factory = _sqlite_session_factory(tmp_path)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    with factory() as session:
        user = User(id="u-agg", external_user_id="http:uagg", display_name="Agg Tester")
        conv = ConversationSession(
            id="s-agg",
            user_id="u-agg",
            channel="http",
            external_thread_id="t-agg",
            status="active",
        )
        session.add_all([user, conv])
        session.flush()

        for i in range(90):
            session.add(
                Task(
                    id=f"legacy-{i}",
                    session_id="s-agg",
                    repo_url="https://example.com/repo.git",
                    branch="master",
                    task_text="Legacy task",
                    status=TaskStatus.COMPLETED,
                    chosen_worker="codex",
                    orchestration_runtime=OrchestrationRuntime.TEMPORAL,
                    created_at=now,
                    updated_at=now,
                )
            )
        for i in range(10):
            task_id = f"priced-{i}"
            session.add(
                Task(
                    id=task_id,
                    session_id="s-agg",
                    repo_url="https://example.com/repo.git",
                    branch="master",
                    task_text="Priced task",
                    status=TaskStatus.COMPLETED,
                    chosen_worker="codex",
                    orchestration_runtime=OrchestrationRuntime.TEMPORAL,
                    task_spec={"verification_commands": ["pytest"]},
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                WorkerAttemptUsage(
                    attempt_id=f"att-priced-{i}",
                    task_id=task_id,
                    worker_type="codex",
                    stage=CanonicalStage.CODING,
                    traffic_source=TrafficSource.LIVE,
                    usage_available=True,
                    cost_unit=CostUnit.STANDARD_CREDITS,
                    pricing_version=CODEX_PRICING_VERSION,
                    estimated_credits=1.0,
                )
            )
        session.commit()

        report = aggregate_operational_window(session, window_days=30, as_of=now)

    codex = report.providers["codex"]
    assert codex.attempted_tasks == 100
    assert codex.legacy_incomplete_usage_tasks == 90
    assert codex.cost.unknown_cost_count == 90
    assert codex.cost.priced_cost_attempts == 10
    assert codex.cost.cost_coverage_rate == pytest.approx(0.1)
    assert codex.cost.total_estimated_credits == pytest.approx(10.0)
    assert codex.cost.cost_per_attempted_task_credits == pytest.approx(1.0)


def _seed_task_with_usage(
    session: Any,
    *,
    task_id: str,
    session_id: str,
    now: datetime,
    status: TaskStatus,
    worker_type: str = "codex",
    constraints: dict[str, Any] | None = None,
    verified: bool = False,
    usages: list[WorkerAttemptUsage] | None = None,
) -> None:
    session.add(
        Task(
            id=task_id,
            session_id=session_id,
            repo_url="https://example.com/repo.git",
            branch="master",
            task_text=task_id,
            status=status,
            chosen_worker=worker_type,
            orchestration_runtime=OrchestrationRuntime.TEMPORAL,
            constraints=constraints or {},
            created_at=now,
            updated_at=now,
        )
    )
    if verified:
        session.add(
            WorkerRun(
                id=f"run-{task_id}",
                task_id=task_id,
                worker_type=worker_type,
                status="success",
                summary="Passed",
                verifier_outcome={"acceptance_verified": True},
                started_at=now,
                finished_at=now,
            )
        )
    if usages:
        session.add_all(usages)


def _credit_usage(
    attempt_id: str,
    task_id: str,
    credits: float | None,
    *,
    stage: CanonicalStage = CanonicalStage.CODING,
) -> WorkerAttemptUsage:
    priced = credits is not None
    return WorkerAttemptUsage(
        attempt_id=attempt_id,
        task_id=task_id,
        worker_type="codex",
        stage=stage,
        traffic_source=TrafficSource.LIVE,
        usage_available=priced,
        cost_unit=CostUnit.STANDARD_CREDITS if priced else CostUnit.UNKNOWN,
        pricing_version=CODEX_PRICING_VERSION if priced else None,
        estimated_credits=credits,
    )


def test_operational_aggregator_includes_failed_attempt_spend_in_verified_delivery_cost(
    tmp_path: Path,
) -> None:
    """Failed priced tasks remain in verified-delivery numerator; partial tasks stay excluded."""
    factory = _sqlite_session_factory(tmp_path)
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    with factory() as session:
        session.add_all(
            [
                User(id="u-fail", external_user_id="http:ufail", display_name="Fail Tester"),
                ConversationSession(
                    id="s-fail",
                    user_id="u-fail",
                    channel="http",
                    external_thread_id="t-fail",
                    status="active",
                ),
            ]
        )
        session.flush()
        _seed_task_with_usage(
            session,
            task_id="ok-priced",
            session_id="s-fail",
            now=now,
            status=TaskStatus.COMPLETED,
            constraints={"verification_commands": ["pytest"]},
            verified=True,
            usages=[_credit_usage("att-ok-1", "ok-priced", 2.0)],
        )
        _seed_task_with_usage(
            session,
            task_id="fail-priced",
            session_id="s-fail",
            now=now,
            status=TaskStatus.FAILED,
            usages=[_credit_usage("att-fail-1", "fail-priced", 3.0)],
        )
        _seed_task_with_usage(
            session,
            task_id="legacy-1",
            session_id="s-fail",
            now=now,
            status=TaskStatus.COMPLETED,
        )
        _seed_task_with_usage(
            session,
            task_id="partial-1",
            session_id="s-fail",
            now=now,
            status=TaskStatus.COMPLETED,
            usages=[
                _credit_usage("att-partial-1", "partial-1", 10.0),
                _credit_usage("att-partial-2", "partial-1", None, stage=CanonicalStage.REVIEW),
            ],
        )
        session.commit()
        report = aggregate_operational_window(session, window_days=30, as_of=now)

    codex = report.providers["codex"]
    assert codex.attempted_tasks == 4
    assert codex.verified_delivery_count == 1
    assert codex.legacy_incomplete_usage_tasks == 1
    assert codex.cost.unknown_cost_count == 2
    assert codex.cost.total_estimated_credits == pytest.approx(5.0)
    assert codex.cost.cost_per_attempted_task_credits == pytest.approx(2.5)
    assert codex.cost.cost_per_verified_delivery_credits == pytest.approx(5.0)
    assert codex.cost.spend_by_stage_credits == {"coding": 5.0}


def _token_usage(
    attempt_id: str,
    task_id: str,
    *,
    worker_type: str = "antigravity",
    input_tokens: int,
    cached: int,
    output_tokens: int,
    reasoning: int = 0,
    total: int | None = None,
) -> WorkerAttemptUsage:
    return WorkerAttemptUsage(
        attempt_id=attempt_id,
        task_id=task_id,
        worker_type=worker_type,
        stage=CanonicalStage.INVESTIGATION,
        traffic_source=TrafficSource.LIVE,
        usage_available=True,
        cost_unit=CostUnit.UNKNOWN,
        input_tokens=input_tokens,
        cached_input_tokens=cached,
        output_tokens=output_tokens,
        reasoning_output_tokens=reasoning or None,
        total_tokens=total,
    )


def test_operational_aggregator_computes_token_burn_and_cached_share(tmp_path: Path) -> None:
    """Token burn excludes legacy tasks and retains failed-attempt tokens in the numerator."""
    factory = _sqlite_session_factory(tmp_path)
    now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    with factory() as session:
        session.add_all(
            [
                User(id="u-tok", external_user_id="http:utok", display_name="Token Tester"),
                ConversationSession(
                    id="s-tok",
                    user_id="u-tok",
                    channel="http",
                    external_thread_id="t-tok",
                    status="active",
                ),
            ]
        )
        session.flush()
        _seed_task_with_usage(
            session,
            task_id="tok-ok",
            session_id="s-tok",
            now=now,
            status=TaskStatus.COMPLETED,
            worker_type="antigravity",
            constraints={"verification_commands": ["pytest"]},
            verified=True,
            usages=[
                _token_usage(
                    "att-tok-ok",
                    "tok-ok",
                    input_tokens=1000,
                    cached=400,
                    output_tokens=200,
                    reasoning=100,
                )
            ],
        )
        _seed_task_with_usage(
            session,
            task_id="tok-fail",
            session_id="s-tok",
            now=now,
            status=TaskStatus.FAILED,
            worker_type="antigravity",
            usages=[
                _token_usage(
                    "att-tok-fail",
                    "tok-fail",
                    input_tokens=500,
                    cached=200,
                    output_tokens=200,
                    total=700,
                )
            ],
        )
        _seed_task_with_usage(
            session,
            task_id="tok-legacy",
            session_id="s-tok",
            now=now,
            status=TaskStatus.COMPLETED,
            worker_type="antigravity",
        )
        _seed_task_with_usage(
            session,
            task_id="tok-codex",
            session_id="s-tok",
            now=now,
            status=TaskStatus.COMPLETED,
            worker_type="codex",
            constraints={"verification_commands": ["pytest"]},
            verified=True,
            usages=[
                _token_usage(
                    "att-tok-codex",
                    "tok-codex",
                    worker_type="codex",
                    input_tokens=1000,
                    cached=400,
                    output_tokens=200,
                    total=1200,
                )
            ],
        )
        session.commit()
        report = aggregate_operational_window(session, window_days=30, as_of=now)
    agy = report.providers["antigravity"]
    # tok-ok: 1000 + 200 + 100 = 1300; tok-fail: 700; tok-legacy excluded from token denominators.
    assert agy.attempted_tasks == 3
    assert agy.cost.total_tokens == 2000
    assert agy.cost.tokens_per_attempted_task == pytest.approx(1000.0)
    assert agy.cost.tokens_per_verified_delivery == pytest.approx(2000.0)
    # Antigravity input_tokens excludes cache_read_tokens: 1500 uncached + 600 cached = 2100.
    assert agy.cost.uncached_input_tokens == 1500
    assert agy.cost.cached_input_tokens == 600
    assert agy.cost.cached_input_share == pytest.approx(600 / 2100, abs=1e-4)

    codex = report.providers["codex"]
    # Codex input_tokens includes cached_input_tokens: 1000 total -> 600 uncached + 400 cached.
    assert codex.cost.total_tokens == 1200
    assert codex.cost.uncached_input_tokens == 600
    assert codex.cost.cached_input_tokens == 400
    assert codex.cost.cached_input_share == pytest.approx(0.4, abs=1e-4)


def test_antigravity_usage_extracts_nested_stream_json_and_envelope_aliases() -> None:
    """Real agy stream-json nests usage inside step_update/result with cache_read/thinking keys."""
    from workers.antigravity_usage import AntigravityUsageObserver

    stream_stdout = (
        '{"event":"init","conversation_id":"c1","init":{"model":"gemini-helium"}}\n'
        '{"event":"step_update","step_update":{"state":"DONE","step_type":"agent_response",'
        '"usage":{"input_tokens":1000,"output_tokens":50,"thinking_tokens":10,'
        '"cache_read_tokens":200,"total_tokens":1050}}}\n'
        '{"event":"result","result":{"conversation_id":"c1","status":"SUCCESS","response":"OK",'
        '"usage":{"input_tokens":29211,"output_tokens":2869,"thinking_tokens":442,'
        '"cache_read_tokens":62121,"total_tokens":32080}}}\n'
    )
    observer = AntigravityUsageObserver(
        WorkerRequest(task_id="t-agy", task_text="Investigate", read_only=True),
        model="gemini-helium",
        reasoning_effort="low",
    )
    record = observer.observe(stream_stdout, "completed", 0)
    assert record["usage_available"] is True
    assert record["cost_unit"] == CostUnit.UNKNOWN.value
    assert record["input_tokens"] == 29211
    assert record["cached_input_tokens"] == 62121
    assert record["output_tokens"] == 2869
    assert record["reasoning_output_tokens"] == 442
    assert record["total_tokens"] == 32080

    # Fallback when stdout omits final result event: keep latest step_update usage
    step_only = (
        '{"event":"step_update","step_update":{"state":"DONE","usage":{"input_tokens":1000,'
        '"output_tokens":50,"thinking_tokens":10,"cache_read_tokens":200,"total_tokens":1050}}}\n'
    )
    step_record = observer.observe(step_only, "timeout", 1)
    assert step_record["usage_available"] is True
    assert step_record["cached_input_tokens"] == 200
    assert step_record["reasoning_output_tokens"] == 10
    assert step_record["total_tokens"] == 1050

    # Multi-line pretty-printed JSON envelope fallback
    pretty = (
        '{\n  "conversation_id": "c2",\n  "status": "SUCCESS",\n  "response": "OK",\n'
        '  "usage": {"input_tokens": 300, "output_tokens": 40, "thinking_tokens": 5,\n'
        '            "cache_read_tokens": 100, "total_tokens": 340}\n}'
    )
    pretty_record = observer.observe(pretty, "completed", 0)
    assert pretty_record["usage_available"] is True
    assert pretty_record["cached_input_tokens"] == 100
    assert pretty_record["reasoning_output_tokens"] == 5
    assert pretty_record["total_tokens"] == 340
