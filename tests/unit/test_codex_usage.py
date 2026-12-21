import json
import logging
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from db.enums import CanonicalStage, WorkerRuntimeMode
from sandbox.codex_lease import MANAGED_CODEX_HOME_ENV
from sandbox.native_agent_executor import NativeAgentExecution, native_executor_workspace_handle
from workers import CodexCliWorker
from workers.base import WorkerRequest, WorkerUsageContext
from workers.cli_runtime import CliRuntimeSettings
from workers.codex_exec_adapter import CodexExecCliRuntimeAdapter
from workers.codex_usage import CodexUsageObserver


def _stream(usage: dict[str, int]) -> str:
    return "\n".join(
        (
            "{truncated-line",
            json.dumps(None),
            json.dumps({"type": "item.completed", "item": {"type": "reasoning", "text": "trace"}}),
            json.dumps(
                {"type": "item.completed", "item": {"type": "agent_message", "text": "Done"}}
            ),
            json.dumps({"type": "turn.completed", "usage": usage}),
        )
    )


def test_records_available_usage_per_attempt_without_retaining_events(caplog):
    observer = CodexUsageObserver(
        WorkerRequest(
            task_text="Check results",
            usage_context=WorkerUsageContext(stage=CanonicalStage.REVIEW, task_id="task-1"),
        ),
        model="gpt-6.1-terra",
        reasoning_effort="high",
        keep_events=False,
    )
    with caplog.at_level(logging.INFO, logger="workers.codex_usage"):
        assert observer.observe('{"type":"error","message":"connection lost"}', "completed", 1) == (
            "connection lost"
        )
        assert (
            observer.observe(
                _stream(
                    {
                        "input_tokens": 2000,
                        "cached_input_tokens": 1500,
                        "output_tokens": 100,
                        "reasoning_output_tokens": 40,
                    }
                ),
                "completed",
                0,
            )
            == "Done"
        )

    first, second = observer.attempts
    assert first["attempt"] == 1 and not first["usage_available"]
    assert second["attempt"] == 2 and second["usage_available"]
    assert first["invocation_id"] == second["invocation_id"]
    assert second["task_id"] == "task-1"
    assert second["stage"] == "review"
    assert second["cached_input_share"] == 0.75
    assert second["reasoning_output_tokens"] == 40
    assert second["total_tokens"] == 2100
    assert second["estimated_standard_credits"] == pytest.approx(0.026875)
    assert [json.loads(line.message.removeprefix("codex_usage ")) for line in caplog.records] == [
        first,
        second,
    ]
    assert "trace" not in caplog.text


@pytest.mark.parametrize(
    ("model", "usage", "expected"),
    [
        ("gpt-6-luna", {"input_tokens": 0, "cached_input_tokens": 0}, {"cached_input_tokens": 0}),
        ("gpt-6-luna", {"input_tokens": 50, "output_tokens": 4}, {"output_tokens": 4}),
        ("gpt-6-luna", {"input_tokens": 3, "cached_input_tokens": 4}, {"input_tokens": 3}),
        ("gpt-6-luna", {"input_tokens": True, "cached_input_tokens": -1}, {}),
        (
            "unknown-model",
            {"input_tokens": 8, "cached_input_tokens": 0, "output_tokens": 2},
            {"cached_input_tokens": 0, "cached_input_share": 0},
        ),
    ],
)
def test_missing_or_unsupported_usage_does_not_invent_cost(model, usage, expected):
    observer = CodexUsageObserver(
        WorkerRequest(task_text="Read", read_only=True, task_id="task-2"),
        model=model,
        reasoning_effort=None,
        keep_events=True,
    )
    stream = _stream(usage)
    assert observer.observe(stream, "timeout", None) == stream
    record = observer.attempts[0]
    assert record["task_id"] == "task-2"
    assert record["stage"] == "investigation"
    assert record["attempt_id"].endswith(":1")
    assert record["billed_usd"] is None
    assert record["termination_reason"] == "timeout"
    assert "estimated_standard_credits" not in record
    assert (
        "cached_input_share" in record
        if "cached_input_share" in expected
        else ("cached_input_share" not in record)
    )
    assert {key: record[key] for key in expected} == expected


def test_missing_terminal_usage_and_tool_only_output_remain_empty():
    observer = CodexUsageObserver(
        WorkerRequest(task_text="Scout", task_spec={"task_type": "scout"}),
        model="gpt-6.2-sol",
        reasoning_effort="high",
        keep_events=False,
    )
    stdout = '{"type":"item.completed","item":{"type":"command_execution","text":"tool text"}}'
    assert observer.observe(stdout, "cancelled", 130) == ""
    assert observer.attempts[0]["stage"] == "scout"
    assert not observer.attempts[0]["usage_available"]


def test_managed_codex_run_stores_usage_without_event_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = native_executor_workspace_handle(
        workspace_path=tmp_path, repo_path=tmp_path, task_id="task-usage"
    )
    monkeypatch.setenv(MANAGED_CODEX_HOME_ENV, str(tmp_path / "synthetic-login"))
    worker = CodexCliWorker(
        runtime_adapter=CodexExecCliRuntimeAdapter(model="gpt-6-luna", env={}),
        workspace_root=tmp_path,
        native_event_capture_enabled=False,
    )
    events = _stream({"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 5})
    with patch("workers.native_agent_runner.DockerNativeAgentExecutor") as executor:
        executor.return_value.run.return_value = NativeAgentExecution(
            subprocess.CompletedProcess(["codex"], 0, events, ""),
            "completed",
            tmp_path / "manifest.json",
        )
        result = worker._execute_native_runtime(
            WorkerRequest(task_id="task-usage", task_text="Return Done"),
            workspace=workspace,
            runtime_settings=CliRuntimeSettings(),
            runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
            system_prompt_override="sys",
            cancel_token=None,
        )
    assert "--json" in executor.return_value.run.call_args.kwargs["command"]
    assert result.status == "success"
    assert result.stdout == "Done"
    assert all("agent-events-v1.jsonl" not in a.uri for a in result.artifacts)
    native_usage = result.budget_usage["native_agent"]
    assert not native_usage["event_capture_enabled"]
    [usage] = native_usage["usage_attempts"]
    assert usage["task_id"] == "task-usage"
    assert usage["stage"] == "coding"
    assert usage["pricing_version"] == "codex-standard-credits-v1"
    assert usage["cost_unit"] == "standard_credits"
    assert usage["billed_usd"] is None
    assert usage["cached_input_share"] == 0.4
    assert usage["total_tokens"] == 15


def test_codex_extracts_reasoning_tokens_from_output_tokens_details() -> None:
    observer = CodexUsageObserver(
        WorkerRequest(task_text="Think", read_only=True, task_id="task-r"),
        model="gpt-6-luna",
        reasoning_effort="low",
        keep_events=False,
    )
    stream = _stream(
        {
            "input_tokens": 100,
            "cached_input_tokens": 20,
            "output_tokens": 30,
            "total_tokens": 130,
            "output_tokens_details": {"reasoning_tokens": 12},
        }
    )
    observer.observe(stream, "completed", 0)
    record = observer.attempts[0]
    assert record["reasoning_output_tokens"] == 12
    assert record["total_tokens"] == 130
