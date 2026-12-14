"""Unit tests for M32-3 attributed bridge command contracts, digests, and conflicts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.pool import StaticPool

from apps.api.bridge_commands import (
    BridgeSubmitTaskRequest,
    compute_bridge_submission_digest,
    raise_http_for_bridge_submit_error,
    replay_bridge_task,
    submit_bridge_task,
)
from apps.api.bridge_observation import BridgeTaskNotFoundError
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from db.base import Base
from db.enums import TaskStatus
from db.models import Session as ConversationSession
from db.models import Task, User
from orchestrator.execution import (
    DeliveryPayloadConflictError,
    TaskReplayResult,
    TaskSubmissionValidationError,
    TemporalUnavailableError,
)
from repositories import create_engine_from_url, create_session_factory, session_scope


def _principal(*repos: str) -> ClientPrincipal:
    return ClientPrincipal(
        token_id="tok-cmd",
        client_id="hermes-assistant",
        scopes=frozenset({"tasks:submit", "tasks:cancel", "tasks:read"}),
        repo_keys=frozenset(repos),
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )


def _system_config() -> SystemConfig:
    return SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={"dummy": "https://github.com/org/dummy.git"},
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repo_url", "https://evil.example.com/repo.git"),
        ("worker_override", "codex"),
        ("worker_profile_override", "unrestricted"),
        ("constraints", {"read_only": False}),
        ("budget", {"max_minutes": 999}),
        ("secrets", {"API_KEY": "raw"}),
        ("secret_refs", [{"name": "GH_TOKEN"}]),
        ("callback_url", "https://attacker.example.com/cb"),
        ("session", {"channel": "http", "external_user_id": "admin"}),
        ("external_user_id", "http:anonymous"),
        ("created_by_client_id", "other-client"),
        ("tools", ["shell"]),
        ("priority", 100),
        ("repair_for_task_id", "t-1"),
        ("post_terminal_quality_evaluation", True),
    ],
)
def test_bridge_submit_request_rejects_disallowed_fields(field: str, value: object) -> None:
    """Strict submission contract rejects arbitrary URLs, overrides, secrets, and budgets."""
    payload: dict[str, object] = {
        "repo_key": "dummy",
        "task_text": "Check README",
        "idempotency_key": "idem-1",
        field: value,
    }
    with pytest.raises(ValidationError):
        BridgeSubmitTaskRequest.model_validate(payload)


def test_bridge_submit_request_normalization_and_digest_stability() -> None:
    """Valid normalization keeps retry digests identical while changed inputs diverge."""
    req1 = BridgeSubmitTaskRequest(
        repo_key="  dummy ",
        branch="  ",
        task_text="  Inspect tests  ",
        mode="coding",
        conversation_key="   ",
        idempotency_key=" req-1 ",
    )
    req2 = BridgeSubmitTaskRequest(
        repo_key="dummy",
        branch=None,
        task_text="Inspect tests",
        mode="coding",
        conversation_key=None,
        idempotency_key="req-1",
    )
    assert req1.branch is None
    assert req1.conversation_key is None
    assert compute_bridge_submission_digest(req1) == compute_bridge_submission_digest(req2)

    req_scout = req2.model_copy(update={"mode": "scout"})
    assert compute_bridge_submission_digest(req2) != compute_bridge_submission_digest(req_scout)

    for bad in (
        {"repo_key": "   ", "task_text": "ok", "idempotency_key": "k"},
        {"repo_key": "dummy", "task_text": "   ", "idempotency_key": "k"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "has space"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "k", "branch": "-flag"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "k", "branch": "a..b"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "k", "conversation_key": "a b"},
    ):
        with pytest.raises(ValidationError):
            BridgeSubmitTaskRequest.model_validate(bad)


def test_submit_bridge_task_error_translation_and_repo_guard() -> None:
    """Domain submit exceptions map to semantic HTTP errors and blank repo URL fails closed."""
    for exc, expected_status, expected_code in (
        (DeliveryPayloadConflictError("conflict"), 409, "idempotency_conflict"),
        (TaskSubmissionValidationError("invalid"), 422, "validation_error"),
        (TemporalUnavailableError("down"), 503, "temporal_unavailable"),
    ):
        with pytest.raises(HTTPException) as http_exc:
            raise_http_for_bridge_submit_error(exc)
        assert http_exc.value.status_code == expected_status
        assert isinstance(http_exc.value.detail, dict)
        assert http_exc.value.detail["code"] == expected_code

    with pytest.raises(RuntimeError):
        raise_http_for_bridge_submit_error(RuntimeError("unexpected"))

    blank_cfg = SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={"dummy": "   "},
    )
    with pytest.raises(HTTPException) as denied:
        submit_bridge_task(
            BridgeSubmitTaskRequest(
                repo_key="dummy",
                task_text="Run check",
                idempotency_key="k1",
            ),
            principal=_principal("dummy"),
            system_config=blank_cfg,
            task_service=MagicMock(),
        )
    assert denied.value.status_code == 403


def _sqlite_session_factory():
    engine = create_engine_from_url(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


def _seed_task(
    session_factory,
    *,
    task_id: str = "task-src-1",
    repo_url: str = "https://github.com/org/dummy.git",
    status: TaskStatus = TaskStatus.FAILED,
) -> None:
    with session_scope(session_factory) as session:
        user = User(external_user_id=f"bridge_client:hermes-{task_id}", display_name="hermes")
        session.add(user)
        session.flush()
        conv = ConversationSession(
            user_id=user.id,
            channel="bridge",
            external_thread_id=f"thread-{task_id}",
        )
        session.add(conv)
        session.flush()
        session.add(
            Task(
                id=task_id,
                session_id=conv.id,
                task_text="Seeded task",
                repo_url=repo_url,
                status=status,
            )
        )
        session.commit()


def test_submit_bridge_task_sets_interactive_defaults_for_coding_and_scout() -> None:
    """Bridge submissions apply interactive 600s timeouts and draft-PR coding defaults."""
    sf = _sqlite_session_factory()
    _seed_task(sf, task_id="task-created")
    captured: list[object] = []

    def _create_outcome(submission, delivery_key=None):
        captured.append(submission)
        return SimpleNamespace(
            task_snapshot=SimpleNamespace(task_id="task-created"),
            duplicate=False,
        )

    svc = MagicMock(session_factory=sf)
    svc.create_task_outcome.side_effect = _create_outcome

    res_coding = submit_bridge_task(
        BridgeSubmitTaskRequest(
            repo_key="dummy",
            task_text="Fix CI bug",
            mode="coding",
            idempotency_key="k-code",
        ),
        principal=_principal("dummy"),
        system_config=_system_config(),
        task_service=svc,
    )
    assert res_coding.task_id == "task-created"
    assert captured[0].constraints == {
        "delivery_mode": "draft_pr",
        "independent_review_min_severity": "medium",
    }
    assert captured[0].budget == {
        "execution_mode": "interactive",
        "worker_timeout_seconds": 600,
        "max_task_wall_time_seconds": 1200,
        "max_repair_passes": 4,
        "max_worker_calls": 8,
    }

    submit_bridge_task(
        BridgeSubmitTaskRequest(
            repo_key="dummy",
            task_text="Audit repo",
            mode="scout",
            idempotency_key="k-scout",
        ),
        principal=_principal("dummy"),
        system_config=_system_config(),
        task_service=svc,
    )
    assert captured[1].budget == {
        "execution_mode": "interactive",
        "worker_timeout_seconds": 600,
        "max_task_wall_time_seconds": 1200,
    }


def test_replay_bridge_task_checks_repo_scope_and_maps_outcomes() -> None:
    """replay_bridge_task enforces repo authorization and maps replay outcomes."""
    sf = _sqlite_session_factory()
    _seed_task(sf, task_id="task-failed-dummy", repo_url="https://github.com/org/dummy.git")
    _seed_task(sf, task_id="task-replayed-dummy", repo_url="https://github.com/org/dummy.git")
    _seed_task(sf, task_id="task-other-repo", repo_url="https://github.com/org/other.git")

    svc = MagicMock(session_factory=sf)
    svc.replay_task.return_value = TaskReplayResult(
        status="created",
        task_snapshot=SimpleNamespace(task_id="task-replayed-dummy"),  # type: ignore[arg-type]
        source_task_id="task-failed-dummy",
    )

    detail = replay_bridge_task(
        "task-failed-dummy",
        principal=_principal("dummy"),
        system_config=_system_config(),
        task_service=svc,
        idempotency_key="retry-1",
    )
    assert detail.task_id == "task-replayed-dummy"
    assert detail.repo_key == "dummy"
    call_kwargs = svc.replay_task.call_args.kwargs
    assert call_kwargs["source_task_id"] == "task-failed-dummy"
    assert call_kwargs["delivery_key"].delivery_id == "hermes-assistant:replay:retry-1"

    with pytest.raises(BridgeTaskNotFoundError):
        replay_bridge_task(
            "task-other-repo",
            principal=_principal("dummy"),
            system_config=_system_config(),
            task_service=svc,
        )

    svc.replay_task.return_value = TaskReplayResult(
        status="not_replayable", source_task_id="task-failed-dummy", detail="still active"
    )
    with pytest.raises(HTTPException) as exc_409:
        replay_bridge_task(
            "task-failed-dummy",
            principal=_principal("dummy"),
            system_config=_system_config(),
            task_service=svc,
        )
    assert exc_409.value.status_code == 409

    svc.replay_task.return_value = TaskReplayResult(
        status="validation_error", source_task_id="task-failed-dummy", detail="legacy creds"
    )
    with pytest.raises(HTTPException) as exc_422:
        replay_bridge_task(
            "task-failed-dummy",
            principal=_principal("dummy"),
            system_config=_system_config(),
            task_service=svc,
        )
    assert exc_422.value.status_code == 422
