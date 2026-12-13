# ruff: noqa: F403, F405
"""Execution-flow orchestrator review unit tests."""

from __future__ import annotations

from tests.unit.orchestrator_review_support import *  # noqa: F403


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("constraints", "repair_expected"),
    [
        ({}, True),
        ({"independent_review_enable_repair_handoff": False}, False),
        (
            {
                "independent_review_max_repair_passes": 1,
                "independent_review_repair_passes_used": 1,
            },
            False,
        ),
    ],
    ids=("medium-repairs-by-default", "medium-repair-disabled", "medium-budget-exhausted"),
)
async def test_medium_finding_uses_bounded_repair_or_manual_handoff(constraints, repair_expected):
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "fix the feature", "constraints": constraints},
            "verification": {"status": "passed", "items": []},
            "result": {"status": "success", "summary": "done", "files_changed": ["main.py"]},
            "dispatch": {"worker_type": "antigravity"},
        }
    )
    review_payload = {
        "summary": "Actionable issue found",
        "confidence": 0.9,
        "outcome": "findings",
        "findings": [
            {
                "title": "Incorrect behavior",
                "category": "logic",
                "confidence": 0.9,
                "file_path": "main.py",
                "line_start": 1,
                "severity": "medium",
                "why_it_matters": "The feature behaves incorrectly.",
            }
        ],
    }
    mock_reviewer = AsyncMock()
    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary=json.dumps(review_payload),
    )

    result = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert result["repair_handoff_requested"] is repair_expected
    task_constraints = result["task"]["constraints"]
    if repair_expected:
        assert task_constraints["independent_review_repair_passes_used"] == 1
        assert task_constraints["independent_review_repair_request"]
        assert result.get("result", {}).get("failure_kind") != "incomplete_delivery"
    else:
        assert result["result"]["failure_kind"] == "incomplete_delivery"
        assert task_constraints.get("independent_review_repair_request") is None


@pytest.mark.anyio
async def test_review_result_skips_when_not_successful():
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo"},
            "verification": {"status": "failed", "items": []},
            "result": {"status": "success", "files_changed": ["main.py"]},
        }
    )

    res = await review_result(state)

    assert res["current_step"] == "review_result"
    assert "review" not in res


@pytest.mark.anyio
async def test_review_result_skips_when_explicitly_disabled():
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo", "constraints": {"skip_independent_review": True}},
            "verification": {"status": "passed", "items": []},
            "result": {"status": "success", "summary": "done", "files_changed": ["main.py"]},
        }
    )

    res = await review_result(state)

    assert res["current_step"] == "review_result"
    assert "review" not in res


@pytest.mark.anyio
async def test_review_result_runs_and_parses_findings():
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "add a feature"},
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "added feature",
                "files_changed": ["feature.py"],
                "diff_text": "+++ feature.py\n+new line",
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_reviewer = AsyncMock()
    review_payload = {
        "summary": "Review complete",
        "confidence": 0.9,
        "outcome": "findings",
        "findings": [
            {
                "title": "Missing docstring",
                "category": "documentation",
                "confidence": 0.8,
                "file_path": "feature.py",
                "line_start": 1,
                "line_end": 1,
                "severity": "low",
                "why_it_matters": "Documentation is good",
            }
        ],
    }

    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary=f"Here is the review:\n```json\n{json.dumps(review_payload)}\n```",
    )

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert res["review"]["outcome"] == "findings"
    assert res["review"]["findings"][0]["title"] == "Missing docstring"
    assert res["review"]["reviewer_kind"] == "independent_reviewer"

    _, kwargs = mock_reviewer.run.call_args
    assert "system_prompt" in kwargs
    assert "## Review Task" in kwargs["system_prompt"]
    assert "Reviewer kind: independent_reviewer" in kwargs["system_prompt"]


@pytest.mark.anyio
async def test_review_result_uses_json_payload_when_summary_is_stripped():
    """Verify that if the LLM output was stripped to just a summary string by native runtime,
    the structured payload is still used."""
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "add a feature"},
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "added feature",
                "files_changed": ["feature.py"],
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_reviewer = AsyncMock()
    review_payload = {
        "summary": "I am just a string summary without any json formatting",
        "confidence": 0.9,
        "outcome": "findings",
        "findings": [
            {
                "title": "Bug in the code",
                "category": "logic",
                "confidence": 0.8,
                "file_path": "feature.py",
                "severity": "high",
                "why_it_matters": "It breaks things",
            }
        ],
    }

    # Simulate native agent extracting the summary string but preserving the full JSON
    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary=review_payload["summary"],
        json_payload=review_payload,
    )

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert "review" in res
    assert res["review"]["outcome"] == "findings"
    assert res["review"]["findings"][0]["title"] == "Bug in the code"


@pytest.mark.anyio
async def test_review_result_handles_worker_failure_gracefully():
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo"},
            "verification": {"status": "passed", "items": []},
            "result": {"status": "success", "summary": "done", "files_changed": ["main.py"]},
            "review": {
                "reviewer_kind": "independent_reviewer",
                "summary": "stale findings from prior review",
                "confidence": 0.85,
                "outcome": "findings",
                "findings": [
                    {
                        "title": "Stale finding",
                        "category": "logic",
                        "confidence": 0.8,
                        "file_path": "main.py",
                        "severity": "high",
                        "why_it_matters": "No longer applicable after repair",
                    }
                ],
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_reviewer = AsyncMock()
    mock_reviewer.run.side_effect = Exception("API error")

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert "review" not in res


@pytest.mark.anyio
async def test_review_result_resolves_windows_style_workspace_uri_for_prompt(monkeypatch):
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "add a feature"},
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "added feature",
                "files_changed": ["feature.py"],
                "diff_text": "+++ feature.py\n+new line",
                "artifacts": [
                    {
                        "name": "workspace",
                        "uri": "file:///C:/repo/code-agent",
                        "artifact_type": "workspace_archive",
                    }
                ],
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    captured_workspace_path: dict[str, Path] = {}

    def fake_build_review_prompt(
        *,
        workspace_path: Path,
        review_context_packet: str,  # noqa: ARG001
        reviewer_kind: str,  # noqa: ARG001
        task_text: str,  # noqa: ARG001
    ) -> str:
        captured_workspace_path["path"] = workspace_path
        return "prompt"

    monkeypatch.setattr(review_module, "build_review_prompt", fake_build_review_prompt)

    mock_reviewer = AsyncMock()
    review_payload = {
        "summary": "ok",
        "confidence": 1.0,
        "outcome": "no_findings",
        "findings": [],
    }
    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary=(f"```json\n{json.dumps(review_payload)}\n```"),
    )

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert captured_workspace_path["path"] == Path("C:/repo/code-agent")


@pytest.mark.anyio
async def test_review_result_logs_warning_when_workspace_path_missing(caplog):
    caplog.set_level("WARNING", logger="orchestrator.review")
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo"},
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "done",
                "artifacts": [],
                "files_changed": ["main.py"],
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_reviewer = AsyncMock()
    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary='{"reviewer_kind":"independent_reviewer","summary":"ok","confidence":1.0,"outcome":"no_findings","findings":[]}',
    )

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert (
        "Independent review workspace path unavailable; falling back to current directory."
        in caplog.text
    )


@pytest.mark.anyio
async def test_review_result_logs_warning_when_using_same_worker_type(caplog):
    caplog.set_level("WARNING", logger="orchestrator.review")
    state = OrchestratorState.model_validate(
        {
            "task": {
                "task_text": "demo",
                "constraints": {
                    "codex_reasoning_effort": "medium",
                    "independent_review_codex_reasoning_effort": "high",
                },
                "budget": {"independent_review_timeout_seconds": 111},
            },
            "verification": {"status": "passed", "items": []},
            "result": {"status": "success", "summary": "done", "files_changed": ["main.py"]},
            "dispatch": {"worker_type": "codex"},
        }
    )

    mock_reviewer = AsyncMock()
    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary='{"reviewer_kind":"independent_reviewer","summary":"ok","confidence":1.0,"outcome":"no_findings","findings":[]}',
        model_execution={
            "provider": "codex",
            "model": "gpt-6-luna",
            "reasoning_effort": "high",
            "model_source": "environment",
            "reasoning_effort_source": "task_override",
        },
    )

    res = await review_result(state, worker_factory={"codex": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert "Independent review is using the same worker type as execution (codex)." in caplog.text
    assert mock_reviewer.run.call_args.args[0].constraints["codex_reasoning_effort"] == "high"
    execution = res["review"]["execution"]
    assert execution["provider"] == "codex"
    assert execution["model"] == "gpt-6-luna"
    assert execution["reasoning_effort"] == "high"
    assert execution["timeout_seconds"] == 111


@pytest.mark.anyio
async def test_review_result_logs_warnings_for_non_success_and_unparseable_output(caplog):
    caplog.set_level("WARNING", logger="orchestrator.review")
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo"},
            "verification": {"status": "passed", "items": []},
            "result": {"status": "success", "summary": "done", "files_changed": ["main.py"]},
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_reviewer = AsyncMock()
    mock_reviewer.run.return_value = WorkerResult(status="error", summary="not-json")

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert "Independent review worker returned non-success status: error" in caplog.text
    assert "Independent review output could not be parsed into ReviewResult." in caplog.text


@pytest.mark.anyio
async def test_review_result_includes_fallback_session_state_in_review_context(monkeypatch):
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo task"},
            "normalized_task_text": "normalized demo task",
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "done",
                "files_changed": ["a.py", "b.py"],
                "diff_text": "+++ a.py\n+print('x')",
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    captured_session_state: dict[str, object] = {}

    def fake_pack_reviewer_context(
        *,
        task_text: str,  # noqa: ARG001
        worker_summary: str,  # noqa: ARG001
        files_changed: list[str],  # noqa: ARG001
        diff_text: str,  # noqa: ARG001
        commands_run: list[object],  # noqa: ARG001
        verifier_report: dict[str, object] | None,  # noqa: ARG001
        session_state: dict[str, object] | None,
        max_characters: int = 12000,  # noqa: ARG001
    ) -> str:
        captured_session_state["value"] = session_state
        return "ctx"

    monkeypatch.setattr(review_module, "pack_reviewer_context", fake_pack_reviewer_context)
    monkeypatch.setattr(review_module, "build_review_prompt", lambda **kwargs: "prompt")

    mock_reviewer = AsyncMock()
    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary='{"reviewer_kind":"independent_reviewer","summary":"ok","confidence":1.0,"outcome":"no_findings","findings":[]}',
    )

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert captured_session_state["value"] == {
        "active_goal": "normalized demo task",
        "files_touched": ["a.py", "b.py"],
    }


@pytest.mark.anyio
async def test_review_result_times_out_worker_run(monkeypatch, caplog):
    caplog.set_level("WARNING", logger="orchestrator.review")
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo task"},
            "verification": {"status": "passed", "items": []},
            "result": {"status": "success", "summary": "done", "files_changed": ["main.py"]},
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    monkeypatch.setattr(review_module, "_resolve_review_timeout_seconds", lambda _state: 1)
    cancellation_observed: dict[str, bool] = {"value": False}

    async def slow_run(*args, **kwargs):  # noqa: ANN002, ANN003
        try:
            await asyncio.sleep(2)
            return WorkerResult(status="success", summary="{}")
        except asyncio.CancelledError:
            cancellation_observed["value"] = True
            raise

    mock_reviewer = AsyncMock()
    mock_reviewer.run.side_effect = slow_run

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"
    assert "Independent review pass timed out and was skipped." in caplog.text
    assert cancellation_observed["value"] is True


@pytest.mark.anyio
async def test_review_result_propagates_cancellation():
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo task"},
            "verification": {"status": "passed", "items": []},
            "result": {"status": "success", "summary": "done", "files_changed": ["main.py"]},
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_reviewer = AsyncMock()
    mock_reviewer.run.side_effect = asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await review_result(state, worker_factory={"antigravity": mock_reviewer})


@pytest.mark.anyio
async def test_review_result_preserves_workspace_id():
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "demo task"},
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "done",
                "workspace_id": "ws-123",
                "files_changed": ["main.py"],
            },
            "dispatch": {"worker_type": "antigravity", "workspace_id": "ws-dispatch-123"},
        }
    )

    mock_reviewer = AsyncMock()
    review_payload = {
        "summary": "ok",
        "confidence": 1.0,
        "outcome": "no_findings",
        "findings": [],
    }
    mock_reviewer.run.return_value = WorkerResult(
        status="success",
        summary=f"```json\\n{json.dumps(review_payload)}\\n```",
    )

    res = await review_result(state, worker_factory={"antigravity": mock_reviewer})

    assert res["current_step"] == "review_result"

    args, _ = mock_reviewer.run.call_args
    worker_request = args[0]
    assert worker_request.workspace_id == "ws-dispatch-123"


@pytest.mark.anyio
async def test_review_result_applies_review_stage_env_for_codex(monkeypatch):
    monkeypatch.setenv("CODE_AGENT_CODEX_REVIEW_MODEL", "gpt-5.4")
    monkeypatch.setenv("CODE_AGENT_CODEX_REVIEW_REASONING_EFFORT", "medium")
    monkeypatch.setenv("CODE_AGENT_CODEX_MODEL", "gpt-6-luna")
    state = OrchestratorState.model_validate(
        {
            "task": {"task_text": "add a feature"},
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "added feature",
                "files_changed": ["feature.py"],
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_codex = AsyncMock()
    review_payload = {
        "summary": "ok",
        "confidence": 1.0,
        "outcome": "no_findings",
        "findings": [],
    }
    mock_codex.run.return_value = WorkerResult(
        status="success",
        summary="ok",
        json_payload=review_payload,
    )

    res = await review_result(state, worker_factory={"codex": mock_codex})
    assert res["current_step"] == "review_result"
    worker_request = mock_codex.run.call_args.args[0]
    assert worker_request.constraints["codex_stage"] == "review"
    assert worker_request.model_execution is not None
    assert worker_request.model_execution.model == "gpt-5.4"
    assert worker_request.model_execution.reasoning_effort == "medium"
    assert worker_request.model_execution.model_source == "environment"


@pytest.mark.anyio
async def test_review_result_preserves_task_override_over_review_stage_env(monkeypatch):
    monkeypatch.setenv("CODE_AGENT_CODEX_REVIEW_MODEL", "gpt-5.4")
    state = OrchestratorState.model_validate(
        {
            "task": {
                "task_text": "add a feature",
                "constraints": {"codex_model": "gpt-6-override"},
            },
            "verification": {"status": "passed", "items": []},
            "result": {
                "status": "success",
                "summary": "added feature",
                "files_changed": ["feature.py"],
            },
            "dispatch": {"worker_type": "antigravity"},
        }
    )

    mock_codex = AsyncMock()
    mock_codex.run.return_value = WorkerResult(
        status="success",
        summary="ok",
        json_payload={
            "summary": "ok",
            "confidence": 1.0,
            "outcome": "no_findings",
            "findings": [],
        },
    )

    await review_result(state, worker_factory={"codex": mock_codex})
    worker_request = mock_codex.run.call_args.args[0]
    assert worker_request.model_execution is not None
    assert worker_request.model_execution.model == "gpt-6-override"
    assert worker_request.model_execution.model_source == "task_override"
