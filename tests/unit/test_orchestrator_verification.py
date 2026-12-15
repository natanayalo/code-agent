"""Unit tests for independent verifier helpers."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

import orchestrator.verification as verification_module
from db.enums import WorkerRuntimeMode
from orchestrator.state import OrchestratorState
from workers import WorkerResult


def _state() -> OrchestratorState:
    return OrchestratorState.model_validate(
        {
            "session": {
                "session_id": "session-1",
                "user_id": "user-1",
                "channel": "http",
                "external_thread_id": "thread-1",
            },
            "task": {
                "task_text": "Fix verifier behavior",
                "repo_url": "https://example.com/repo.git",
                "branch": "main",
                "constraints": {},
                "budget": {"independent_verifier_timeout_seconds": 90},
            },
            "task_spec": {
                "goal": "Fix verifier behavior",
                "verification_commands": [
                    ".venv/bin/pytest tests/unit/test_orchestrator_graph_unit.py"
                ],
            },
            "memory": {"personal": [], "project": [], "session": {}},
            "dispatch": {"worker_type": "codex"},
            "result": {
                "status": "success",
                "summary": "Worker completed and updated verification logic.",
                "files_changed": ["orchestrator/verification.py"],
            },
        }
    )


def test_normalize_verification_commands_preserves_line_continuations() -> None:
    commands = verification_module._normalize_verification_commands(  # noqa: SLF001
        "pytest \\\n -v tests/unit/test_orchestrator_verification.py\n\nruff check"
    )

    assert commands == [
        "pytest -v tests/unit/test_orchestrator_verification.py",
        "ruff check",
    ]


@pytest.mark.anyio
async def test_run_independent_verifier_uses_native_read_only_request() -> None:
    state = _state()
    mock_worker = AsyncMock()
    mock_worker.run.return_value = WorkerResult(
        status="success",
        summary='{"status":"passed","summary":"all checks passed"}',
    )

    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={"codex": mock_worker},
    )

    assert status == "passed"
    assert summary == "all checks passed"
    assert reason_code is None

    args, kwargs = mock_worker.run.call_args
    request = args[0]
    assert request.read_only is True
    assert request.constraints["read_only"] is True
    assert request.runtime_mode == WorkerRuntimeMode.NATIVE_AGENT
    assert request.budget["worker_timeout_seconds"] == 90
    assert "read-only mode" in request.task_text.lower()
    assert "Baseline Evidence" in kwargs["system_prompt"]


@pytest.mark.anyio
async def test_verifier_receives_code_check_evidence_and_uses_its_own_model_settings() -> None:
    state = _state()
    state.task.constraints.update(
        codex_model="gpt-6.2-sol",
        codex_reasoning_effort="medium",
        independent_verifier_codex_model="gpt-6-luna",
        independent_verifier_codex_reasoning_effort="high",
    )
    state.task.constraints["operator_post_worker_verification_commands"] = [
        "private fixture command"
    ]
    worker = AsyncMock()
    worker.run.return_value = WorkerResult(
        status="success", summary='{"status":"warning","summary":"A case is still missing."}'
    )

    result = await verification_module.run_independent_verifier(
        state,
        worker_factory={"codex": worker},
        deterministic_verification={
            "commands": ["ruff check changed.py", "private fixture command"],
            "status": "passed",
            "exit_code": 0,
            "stdout_preview": "untrusted checker output",
        },
    )

    request = worker.run.call_args.args[0]
    assert '"exit_code": 0' in request.task_text
    assert '"ruff check changed.py"' in request.task_text
    assert "untrusted checker output" not in request.task_text
    assert "private fixture command" not in request.task_text
    assert "operator_post_worker_verification_commands" not in request.constraints
    assert "Suggested Verification Commands" not in request.task_text
    assert request.constraints["codex_model"] == "gpt-6-luna"
    assert request.constraints["codex_reasoning_effort"] == "high"
    assert state.task.constraints["codex_model"] == "gpt-6.2-sol"
    assert state.task.constraints["codex_reasoning_effort"] == "medium"
    assert result == ("warning", "A case is still missing.", "verifier_findings")


@pytest.mark.anyio
async def test_documentation_verifier_uses_the_patch_and_completed_checks() -> None:
    state = _state()
    state.result = WorkerResult(
        status="success",
        summary="Updated the pilot note.",
        files_changed=["docs/status.md"],
        diff_text="diff --git a/docs/status.md b/docs/status.md\n+Pilot note.",
    )
    mock_worker = AsyncMock()
    mock_worker.run.return_value = WorkerResult(
        status="success", summary='{"status":"failed","summary":"Pilot note is incomplete."}'
    )

    result = await verification_module.run_independent_verifier(
        state,
        worker_factory={"codex": mock_worker},
        deterministic_verification={
            "commands": ["git diff --check"],
            "status": "passed",
            "exit_code": 0,
            "stdout_preview": "untrusted output omitted from the review packet",
        },
    )

    args, kwargs = mock_worker.run.call_args
    request = args[0]
    assert request.read_only is True
    assert request.budget["worker_timeout_seconds"] == 90
    assert "Verify the requested content, accuracy, and file scope" in kwargs["system_prompt"]
    assert "Mandatory Baseline" not in request.task_text
    assert "- docs/status.md" in request.task_text
    assert "+Pilot note." in request.task_text
    assert '"status": "passed"' in request.task_text
    assert '"git diff --check"' in request.task_text
    assert "untrusted output omitted" not in request.task_text
    assert result == ("failed", "Pilot note is incomplete.", None)


@pytest.mark.anyio
async def test_run_independent_verifier_parses_fenced_json_summary() -> None:
    state = _state()
    mock_worker = AsyncMock()
    mock_worker.run.return_value = WorkerResult(
        status="success",
        summary='```json\n{"status":"warning","summary":"could not run full suite"}\n```',
    )

    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={"antigravity": mock_worker},
    )

    assert status == "warning"
    assert summary == "could not run full suite"
    assert reason_code == "verifier_findings"


@pytest.mark.anyio
async def test_run_independent_verifier_parses_multiple_fenced_blocks() -> None:
    state = _state()
    mock_worker = AsyncMock()
    mock_worker.run.return_value = WorkerResult(
        status="success",
        summary=(
            "```text\nlogs...\n```\n"
            '```json\n{"status":"passed","summary":"structured payload"}\n```'
        ),
    )

    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={"antigravity": mock_worker},
    )

    assert status == "passed"
    assert summary == "structured payload"
    assert reason_code is None


@pytest.mark.anyio
async def test_run_independent_verifier_infrastructure_exception_is_warning() -> None:
    state = _state()
    mock_worker = AsyncMock()
    mock_worker.run.side_effect = RuntimeError("boom")

    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={"codex": mock_worker},
    )

    assert status == "warning"
    assert "infrastructure error" in summary
    assert reason_code == "infra_verifier_unavailable"


@pytest.mark.anyio
async def test_run_independent_verifier_reports_warning_when_worker_missing() -> None:
    state = _state()

    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={},
    )

    assert status == "warning"
    assert "no verifier worker configured" in summary
    assert reason_code == "no_verifier_worker"


@pytest.mark.anyio
async def test_run_independent_verifier_no_result_returns_warning() -> None:
    state = _state()
    state.result = None
    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={"codex": AsyncMock()},
    )
    assert status == "warning"
    assert "no worker result available" in summary
    assert reason_code == "no_result"


@pytest.mark.anyio
async def test_run_independent_verifier_non_success_timeout_failure_kind_maps_to_warning() -> None:
    state = _state()
    mock_worker = AsyncMock()
    mock_worker.run.return_value = WorkerResult(
        status="failure",
        failure_kind="timeout",
        summary="timed out",
    )
    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={"codex": mock_worker},
    )
    assert status == "warning"
    assert "could not complete" in summary
    assert reason_code == "infra_verifier_unavailable"


def test_parse_verifier_result_falls_back_to_text_summary() -> None:
    status, summary = verification_module._parse_verifier_result(  # noqa: SLF001
        WorkerResult(status="success", summary="looks good overall")
    )
    assert status in {"passed", "warning"}
    assert "unstructured output" in summary


@pytest.mark.anyio
async def test_verifier_receives_per_command_advisory_results_without_raw_output() -> None:
    state = _state()
    state.task_spec.verification_commands = [".venv/bin/pytest -q", ".venv/bin/ruff check ."]
    worker = AsyncMock()
    worker.run.return_value = WorkerResult(
        status="success", summary='{"status":"passed","summary":"Verified with PATH ruff."}'
    )

    status, summary, reason_code = await verification_module.run_independent_verifier(
        state,
        worker_factory={"codex": worker},
        deterministic_verification={
            "commands": [".venv/bin/pytest -q", ".venv/bin/ruff check ."],
            "passed_commands": [".venv/bin/pytest -q"],
            "failed_commands": [".venv/bin/ruff check ."],
            "status": "failed",
            "reason_code": "verification_tool_missing",
            "exit_code": 127,
            "command_results": [
                {
                    "command": ".venv/bin/pytest -q",
                    "status": "passed",
                    "exit_code": 0,
                    "stdout_preview": "untrusted stdout secret",
                },
                {
                    "command": ".venv/bin/ruff check .",
                    "status": "failed",
                    "exit_code": 127,
                    "reason_code": "verification_tool_missing",
                    "stderr_preview": "untrusted stderr secret",
                },
            ],
        },
    )

    assert (status, summary, reason_code) == ("passed", "Verified with PATH ruff.", None)
    request = worker.run.call_args.args[0]
    assert '"passed_commands"' in request.task_text
    assert '"failed_commands"' in request.task_text
    assert '"command_results"' in request.task_text
    assert '"reason_code": "verification_tool_missing"' in request.task_text
    assert "untrusted stdout secret" not in request.task_text
    assert "untrusted stderr secret" not in request.task_text
    assert "advisory baseline evidence" in worker.run.call_args.kwargs["system_prompt"]
