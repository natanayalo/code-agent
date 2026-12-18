"""Unit tests for worker attempt usage capture, persistence, and stage identity resolution."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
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
from db.models import Task, User
from db.worker_reliability_models import WorkerAttemptUsage
from evaluation.provider_reliability_identity import resolve_stage_execution_identities
from evaluation.provider_reliability_models import ExecutionIdentity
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
