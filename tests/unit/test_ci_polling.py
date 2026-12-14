"""Unit tests for CI polling repair helpers."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from apps.api.ci_polling import CIPollingScheduler
from apps.api.config import SystemConfig


def _config() -> SystemConfig:
    return SystemConfig(
        default_image="test-image",
        workspace_root="/tmp/code-agent-test",
        ci_polling_enabled=True,
        ci_polling_log_limit_bytes=10,
        ci_polling_llm_profile="none",
    )


def test_fetch_logs_caps_failed_log_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fetched logs should be capped before repair-task parsing."""
    scheduler = CIPollingScheduler(
        task_service=SimpleNamespace(session_factory=None),
        config=_config(),
    )
    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.read.return_value = b"0123456789abcdef"
    monkeypatch.setattr("apps.api.ci_polling_github.build_opener", lambda *_args: opener)

    logs = scheduler._fetch_logs(  # noqa: SLF001
        "natanayalo/code-agent",
        "abc123",
        {"name": "tests", "link": "https://github.com/r/actions/job/123"},
        {"GH_TOKEN": "synthetic-token"},
    )

    assert logs == "6789abcdef"
    opener.open.assert_called_once()


def test_submit_repair_task_uses_idempotency_key_and_repair_link(monkeypatch) -> None:
    """Repair submissions should carry both dedupe and source-task links."""
    recorded: dict[str, object] = {}

    def create_task_outcome(submission, *, delivery_key):  # noqa: ANN001, ANN202
        recorded["submission"] = submission
        recorded["delivery_key"] = delivery_key
        return SimpleNamespace(
            duplicate=False,
            task_snapshot=SimpleNamespace(task_id="repair-task-1"),
        )

    scheduler = CIPollingScheduler(
        task_service=SimpleNamespace(
            session_factory=None,
            create_task_outcome=create_task_outcome,
            worker=None,
        ),
        config=_config(),
    )
    monkeypatch.setattr(scheduler, "_fetch_logs", lambda *_args, **_kwargs: None)

    scheduler._submit_repair_task(  # noqa: SLF001
        "source-task",
        "https://github.com/natanayalo/code-agent",
        "natanayalo/code-agent",
        "task/source-task",
        "abc123",
        {"name": "tests", "link": "https://github.com/r/actions/runs/123"},
        {},
    )

    submission = recorded["submission"]
    delivery_key = recorded["delivery_key"]
    assert submission.repair_for_task_id == "source-task"
    assert submission.repo_url == "https://github.com/natanayalo/code-agent"
    assert submission.constraints == {
        "delivery_mode": "draft_pr",
        "delivery_branch": "task/source-task",
    }
    assert delivery_key.delivery_id == "ci_repair:source-task:abc123:tests"


def test_submit_repair_task_increments_attempts_only_for_new_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only newly accepted repair submissions increment the stored run counter."""
    metadata = {"delivery_mode": "draft_pr", "other": "preserved"}
    db_run = SimpleNamespace(delivery_metadata=metadata)
    session = MagicMock()
    session.get.return_value = db_run
    scope = MagicMock()
    scope.__enter__.return_value = session
    monkeypatch.setattr("apps.api.ci_polling.session_scope", lambda _factory: scope)
    flag = MagicMock()
    monkeypatch.setattr("apps.api.ci_polling.flag_modified", flag)
    scheduler = CIPollingScheduler(
        task_service=SimpleNamespace(
            session_factory=object(),
            create_task_outcome=lambda *_args, **_kwargs: SimpleNamespace(
                duplicate=False, task_snapshot=SimpleNamespace(task_id="repair-1")
            ),
        ),
        config=_config(),
    )
    monkeypatch.setattr(scheduler, "_fetch_logs", lambda *_args, **_kwargs: None)

    scheduler._submit_repair_task(  # noqa: SLF001
        "source-task",
        "https://github.com/org/repo",
        "org/repo",
        "feature",
        "abc123",
        {"name": "tests"},
        {},
        run_id="run-1",
        repair_attempts=0,
    )

    assert db_run.delivery_metadata == {
        "delivery_mode": "draft_pr",
        "other": "preserved",
        "ci_repair_attempts": 1,
    }
    session.get.assert_called_once()
    flag.assert_called_once_with(db_run, "delivery_metadata")


def test_submit_repair_task_skips_at_attempt_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The per-run attempt cap prevents another repair task from spawning."""
    create_task_outcome = MagicMock()
    scheduler = CIPollingScheduler(
        task_service=SimpleNamespace(session_factory=None, create_task_outcome=create_task_outcome),
        config=_config(),
    )

    scheduler._submit_repair_task(  # noqa: SLF001
        "source-task",
        "https://github.com/org/repo",
        "org/repo",
        "feature",
        "abc123",
        {"name": "tests"},
        {},
        run_id="run-1",
        repair_attempts=2,
    )

    create_task_outcome.assert_not_called()


def test_duplicate_repair_submission_does_not_increment_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duplicate deliveries leave the persisted repair count untouched."""
    session = MagicMock()
    scope = MagicMock()
    scope.__enter__.return_value = session
    monkeypatch.setattr("apps.api.ci_polling.session_scope", lambda _factory: scope)
    scheduler = CIPollingScheduler(
        task_service=SimpleNamespace(
            session_factory=object(),
            create_task_outcome=lambda *_args, **_kwargs: SimpleNamespace(duplicate=True),
        ),
        config=_config(),
    )
    monkeypatch.setattr(scheduler, "_fetch_logs", lambda *_args, **_kwargs: None)

    scheduler._submit_repair_task(  # noqa: SLF001
        "source-task",
        "https://github.com/org/repo",
        "org/repo",
        "feature",
        "abc123",
        {"name": "tests"},
        {},
        run_id="run-1",
    )

    session.get.assert_not_called()


@pytest.mark.anyio
async def test_parse_logs_with_llm_async_uses_facade() -> None:
    """LLM parsing should resolve worker from facade when profile is enabled."""
    worker_mock = AsyncMock()
    worker_mock.run.return_value = SimpleNamespace(status="success", summary="parsed fail")

    facade_mock = SimpleNamespace(
        get_worker=lambda worker_type: worker_mock if worker_type == "antigravity" else None
    )

    scheduler = CIPollingScheduler(
        task_service=SimpleNamespace(worker=facade_mock),
        config=SystemConfig(
            default_image="test",
            workspace_root="/tmp",
            ci_polling_enabled=True,
            ci_polling_llm_profile="default",
        ),
    )

    result = await scheduler._parse_logs_with_llm_async("raw logs", "test_job")
    assert result == "parsed fail"

    worker_mock.run.assert_called_once()
    req = worker_mock.run.call_args[0][0]
    assert req.worker_profile == "default"
    assert " raw logs" in req.task_text or "raw logs" in req.task_text
