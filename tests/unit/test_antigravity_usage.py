"""Unit tests for Antigravity stream-json and envelope token usage extraction."""

from __future__ import annotations

from db.enums import CostUnit
from workers import WorkerRequest
from workers.antigravity_usage import AntigravityUsageObserver


def test_antigravity_usage_extracts_nested_stream_json_and_envelope_aliases() -> None:
    """Real agy stream-json nests usage inside step_update/result with cache_read/thinking keys."""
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
