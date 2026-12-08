"""Integration tests for M32-3 attributed bridge submission, dedupe, and cancellation."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from apps.api.auth import ApiAuthConfig
from apps.api.client_tokens import mint_client_token, rotate_client_token
from apps.api.config import SystemConfig
from apps.api.dependencies import get_system_config
from apps.api.main import create_app
from db.base import Base
from db.enums import TaskStatus, TimelineEventType
from db.models import InboundDelivery, Task, TaskTimelineEvent, TemporalCommand
from db.models import Session as ConversationSession
from orchestrator.execution import (
    DeliveryKey,
    DeliveryPayloadConflictError,
    SubmissionSession,
    TaskExecutionService,
    TaskSubmission,
    TemporalUnavailableError,
)
from repositories import (
    InboundDeliveryRepository,
    SessionRepository,
    TaskRepository,
    UserRepository,
    create_engine_from_url,
    create_session_factory,
    session_scope,
)
from tests.integration.task_endpoints_support import DEFAULT_SHARED_SECRET, StaticWorker
from workers import WorkerResult


def _build_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = create_engine_from_url(
        f"sqlite:///{tmp_path / 'bridge_commands.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sf = create_session_factory(engine)
    monkeypatch.setenv(
        "CODE_AGENT_ALLOWED_REPOS",
        "dummy:https://github.com/org/dummy.git,other:https://github.com/org/other.git",
    )
    cfg = SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={
            "dummy": "https://github.com/org/dummy.git",
            "other": "https://github.com/org/other.git",
        },
    )
    worker = StaticWorker(
        WorkerResult(
            status="success",
            summary="ok",
            budget_usage={},
            commands_run=[],
            files_changed=[],
            artifacts=[],
            next_action_hint=None,
        )
    )
    service = TaskExecutionService(session_factory=sf, worker=worker)
    app = create_app(
        task_service=service,
        auth_config=ApiAuthConfig(
            shared_secret=DEFAULT_SHARED_SECRET,
            allowed_origins=["http://localhost:3000"],
        ),
    )
    app.dependency_overrides[get_system_config] = lambda: cfg
    return sf, cfg, service, app


def _mint_tokens(sf, cfg: SystemConfig) -> dict[str, object]:
    return {
        "a": mint_client_token(
            sf,
            client_id="hermes-a",
            scopes=["tasks:read", "tasks:submit", "tasks:cancel"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
        "b": mint_client_token(
            sf,
            client_id="hermes-b",
            scopes=["tasks:read", "tasks:submit", "tasks:cancel"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
        "ro": mint_client_token(
            sf,
            client_id="hermes-ro",
            scopes=["tasks:read"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
        "a_other": mint_client_token(
            sf,
            client_id="hermes-a",
            scopes=["tasks:read", "tasks:submit", "tasks:cancel"],
            repo_keys=["other"],
            system_config=cfg,
        ),
    }


@pytest.fixture()
def cmd_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create an isolated SQLite DB, app, and scoped tokens for M32-3 command tests."""
    sf, cfg, service, app = _build_env(tmp_path, monkeypatch)
    with session_scope(sf) as session:
        user = UserRepository(session).create(external_user_id="http:op", display_name="Operator")
        conv = SessionRepository(session).create(
            user_id=user.id,
            channel="http",
            external_thread_id="shared-conv",
        )
        op_task = TaskRepository(session).create(
            session_id=conv.id,
            task_text="Operator task",
            repo_url="https://github.com/org/dummy.git",
        )
        op_task_id, op_session_id = op_task.id, conv.id
    tokens = _mint_tokens(sf, cfg)
    with TestClient(app) as client:
        yield {
            "client": client,
            "sf": sf,
            "cfg": cfg,
            "service": service,
            "op_task_id": op_task_id,
            "op_session_id": op_session_id,
            "tokens": tokens,
        }


def test_submit_validation_scope_and_temporal_fail_closed(cmd_env) -> None:
    """Forbidden fields, missing scopes/repos, and 503 Temporal outage leave no partial state."""
    client: TestClient = cmd_env["client"]
    sf, service = cmd_env["sf"], cmd_env["service"]
    headers_a = {"Authorization": f"Bearer {cmd_env['tokens']['a'].token}"}
    headers_ro = {"Authorization": f"Bearer {cmd_env['tokens']['ro'].token}"}

    bad = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Hack",
            "idempotency_key": "k-bad",
            "worker_override": "codex",
        },
        headers=headers_a,
    )
    assert bad.status_code == 422
    assert (
        client.post(
            "/bridge/tasks",
            json={"repo_key": "dummy", "task_text": "Read", "idempotency_key": "k-ro"},
            headers=headers_ro,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/bridge/tasks",
            json={"repo_key": "other", "task_text": "Wrong repo", "idempotency_key": "k-other"},
            headers=headers_a,
        ).status_code
        == 403
    )

    with (
        patch.object(service, "enforce_temporal_availability", True),
        patch.object(
            service,
            "ensure_temporal_available",
            side_effect=TemporalUnavailableError("temporal down"),
        ),
    ):
        down = client.post(
            "/bridge/tasks",
            json={"repo_key": "dummy", "task_text": "Should fail", "idempotency_key": "down-1"},
            headers=headers_a,
        )
    assert down.status_code == 503
    assert down.json()["detail"]["code"] == "temporal_unavailable"
    with session_scope(sf) as session:
        assert session.scalar(select(func.count(InboundDelivery.id))) == 0
        assert session.scalar(select(func.count(TemporalCommand.id))) == 0


def test_submit_attribution_scout_mode_and_session_isolation(cmd_env) -> None:
    """Coding/scout submit attributes client_id, clamps scout budgets, and isolates sessions."""
    client: TestClient = cmd_env["client"]
    sf = cmd_env["sf"]
    headers_a = {"Authorization": f"Bearer {cmd_env['tokens']['a'].token}"}
    headers_b = {"Authorization": f"Bearer {cmd_env['tokens']['b'].token}"}

    sub_a = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "branch": "feat/x",
            "task_text": "Fix flaky check",
            "mode": "coding",
            "conversation_key": "shared-conv",
            "idempotency_key": "coding-1",
        },
        headers=headers_a,
    )
    assert sub_a.status_code == 202
    body_a = sub_a.json()
    assert body_a["deduplicated"] is False
    assert body_a["task"]["created_by_client_id"] == "hermes-a"

    scout_b = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Scan repo",
            "mode": "scout",
            "conversation_key": "shared-conv",
            "idempotency_key": "scout-1",
        },
        headers=headers_b,
    )
    assert scout_b.status_code == 202
    scout_task_id = scout_b.json()["task_id"]

    with session_scope(sf) as session:
        task_a = session.get(Task, body_a["task_id"])
        task_b = session.get(Task, scout_task_id)
        op_task = session.get(Task, cmd_env["op_task_id"])
        assert task_a is not None and task_b is not None and op_task is not None
        assert op_task.created_by_client_id is None
        assert task_a.created_by_client_id == "hermes-a"
        assert task_b.created_by_client_id == "hermes-b"
        assert len({cmd_env["op_session_id"], task_a.session_id, task_b.session_id}) == 3
        assert task_b.constraints.get("task_type") == "scout"
        assert task_b.constraints.get("read_only") is True
        assert task_b.budget.get("execution_mode") == "unattended"
        assert task_b.queue_lane == "scout"
        sess_a = session.get(ConversationSession, task_a.session_id)
        assert sess_a is not None and sess_a.channel == "bridge"


def test_submit_idempotency_conflict_and_token_rotation(cmd_env) -> None:
    """Identical retries survive token rotation while changed payloads return 409 Conflict."""
    client: TestClient = cmd_env["client"]
    sf, cfg = cmd_env["sf"], cmd_env["cfg"]
    headers_a = {"Authorization": f"Bearer {cmd_env['tokens']['a'].token}"}
    headers_b = {"Authorization": f"Bearer {cmd_env['tokens']['b'].token}"}

    first = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Idempotent job",
            "mode": "coding",
            "idempotency_key": "idem-shared",
        },
        headers=headers_a,
    )
    assert first.status_code == 202
    first_task_id = first.json()["task_id"]

    rotated = rotate_client_token(
        sf, token_id=cmd_env["tokens"]["a"].metadata.token_id, system_config=cfg
    )
    rotated_headers = {"Authorization": f"Bearer {rotated.token}"}
    retry_same = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "branch": "   ",
            "task_text": "  Idempotent job ",
            "mode": "coding",
            "idempotency_key": "idem-shared",
        },
        headers=rotated_headers,
    )
    assert retry_same.status_code == 202
    assert retry_same.json()["deduplicated"] is True
    assert retry_same.json()["task_id"] == first_task_id

    conflict = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Different task text",
            "mode": "coding",
            "idempotency_key": "idem-shared",
        },
        headers=rotated_headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "idempotency_conflict"

    other_client = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Client B job",
            "mode": "coding",
            "idempotency_key": "idem-shared",
        },
        headers=headers_b,
    )
    assert other_client.status_code == 202
    assert other_client.json()["deduplicated"] is False
    assert other_client.json()["task_id"] != first_task_id

    with session_scope(sf) as session:
        assert session.scalar(select(func.count(Task.id))) == 3
        assert session.scalar(select(func.count(TemporalCommand.id))) == 2


def test_submit_concurrent_integrity_race_and_unassigned_claim_guard(cmd_env) -> None:
    """Concurrent IntegrityError returns duplicate for matching digest and rolls back conflicts."""
    client: TestClient = cmd_env["client"]
    sf, service = cmd_env["sf"], cmd_env["service"]
    headers_a = {"Authorization": f"Bearer {cmd_env['tokens']['a'].token}"}

    first = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Concurrent job",
            "mode": "coding",
            "idempotency_key": "idem-race",
        },
        headers=headers_a,
    )
    assert first.status_code == 202
    first_task_id = first.json()["task_id"]

    orig_get = InboundDeliveryRepository.get_by_channel_delivery
    calls = {"n": 0}

    def _racy_get(self, *, channel: str, delivery_id: str):
        calls["n"] += 1
        # Calls 1/3 simulate missing a concurrent commit; calls 2/4 resolve inside IntegrityError.
        if calls["n"] in (1, 3):
            return None
        return orig_get(self, channel=channel, delivery_id=delivery_id)

    with patch.object(InboundDeliveryRepository, "get_by_channel_delivery", _racy_get):
        race_dup = client.post(
            "/bridge/tasks",
            json={
                "repo_key": "dummy",
                "task_text": "Concurrent job",
                "mode": "coding",
                "idempotency_key": "idem-race",
            },
            headers=headers_a,
        )
        assert race_dup.status_code == 202
        assert race_dup.json()["deduplicated"] is True
        assert race_dup.json()["task_id"] == first_task_id

        with pytest.raises(DeliveryPayloadConflictError):
            service.create_task_outcome(
                TaskSubmission(
                    task_text="Mutated in race",
                    repo_url="https://github.com/org/dummy.git",
                    session=SubmissionSession(
                        channel="bridge",
                        external_user_id="bridge_client:hermes-a",
                        external_thread_id="bridge:hermes-a:race",
                    ),
                    created_by_client_id="hermes-a",
                ),
                delivery_key=DeliveryKey(
                    channel="bridge",
                    delivery_id="hermes-a:idem-race",
                    payload_digest="f" * 64,
                ),
            )

    with session_scope(sf) as session:
        assert session.scalar(select(func.count(Task.id))) == 2
        assert session.scalar(select(func.count(TemporalCommand.id))) == 1


def test_unassigned_delivery_claim_rejects_mismatched_digest(cmd_env) -> None:
    """Attaching a task to an unclaimed delivery fails closed on mismatched payload digest."""
    client: TestClient = cmd_env["client"]
    sf = cmd_env["sf"]
    headers_a = {"Authorization": f"Bearer {cmd_env['tokens']['a'].token}"}
    task_id = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Claim target",
            "mode": "coding",
            "idempotency_key": "claim-target",
        },
        headers=headers_a,
    ).json()["task_id"]

    with session_scope(sf) as session:
        repo = InboundDeliveryRepository(session)
        repo.create(channel="bridge", delivery_id="hermes-a:unassigned", payload_digest="0" * 64)
        assert (
            repo.attach_task_if_unassigned(
                channel="bridge",
                delivery_id="hermes-a:unassigned",
                task_id=task_id,
                payload_digest="1" * 64,
            )
            is None
        )
        assert (
            repo.attach_task_if_unassigned(
                channel="bridge",
                delivery_id="hermes-a:unassigned",
                task_id=task_id,
                payload_digest="0" * 64,
            )
            is not None
        )


def test_cancel_denials_leave_zero_side_effects(cmd_env) -> None:
    """Wrong client, null attribution, missing scope, and out-of-grant repo make zero edits."""
    client: TestClient = cmd_env["client"]
    sf = cmd_env["sf"]
    headers_a = {"Authorization": f"Bearer {cmd_env['tokens']['a'].token}"}
    headers_b = {"Authorization": f"Bearer {cmd_env['tokens']['b'].token}"}
    headers_ro = {"Authorization": f"Bearer {cmd_env['tokens']['ro'].token}"}
    headers_a_other = {"Authorization": f"Bearer {cmd_env['tokens']['a_other'].token}"}

    sub_a = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Protected task",
            "mode": "coding",
            "idempotency_key": "cancel-deny",
        },
        headers=headers_a,
    )
    task_a_id = sub_a.json()["task_id"]

    assert client.post(f"/bridge/tasks/{task_a_id}/cancel", headers=headers_b).status_code == 403
    assert (
        client.post(f"/bridge/tasks/{cmd_env['op_task_id']}/cancel", headers=headers_a).status_code
        == 403
    )
    assert client.post(f"/bridge/tasks/{task_a_id}/cancel", headers=headers_ro).status_code == 403
    out_of_grant = client.post(f"/bridge/tasks/{task_a_id}/cancel", headers=headers_a_other)
    missing = client.post("/bridge/tasks/missing-id/cancel", headers=headers_a)
    assert out_of_grant.status_code == 404
    assert out_of_grant.json() == missing.json()

    with session_scope(sf) as session:
        t_a = session.get(Task, task_a_id)
        t_op = session.get(Task, cmd_env["op_task_id"])
        assert t_a is not None and t_a.status == TaskStatus.PENDING
        assert t_op is not None and t_op.status == TaskStatus.PENDING
        assert (
            session.scalar(
                select(func.count(TemporalCommand.id)).where(
                    TemporalCommand.task_id == task_a_id,
                    TemporalCommand.command_type == "cancel",
                )
            )
            == 0
        )


def test_cancel_queued_running_repeated_and_rotated_token(cmd_env) -> None:
    """Authorized client cancels queued/running tasks across token rotation idempotently."""
    client: TestClient = cmd_env["client"]
    sf, cfg = cmd_env["sf"], cmd_env["cfg"]
    headers_a = {"Authorization": f"Bearer {cmd_env['tokens']['a'].token}"}

    queued = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Queued task",
            "mode": "coding",
            "idempotency_key": "cancel-q",
        },
        headers=headers_a,
    ).json()["task_id"]

    rotated = rotate_client_token(
        sf, token_id=cmd_env["tokens"]["a"].metadata.token_id, system_config=cfg
    )
    rotated_headers = {"Authorization": f"Bearer {rotated.token}"}

    c1 = client.post(f"/bridge/tasks/{queued}/cancel", headers=rotated_headers)
    assert c1.status_code == 200
    assert c1.json()["status"] == "cancelled"
    assert c1.json()["created_by_client_id"] == "hermes-a"
    c2 = client.post(f"/bridge/tasks/{queued}/cancel", headers=rotated_headers)
    assert c2.status_code == 200
    assert c2.json()["status"] == "cancelled"

    with session_scope(sf) as session:
        start_cmd = session.scalar(
            select(TemporalCommand).where(
                TemporalCommand.task_id == queued, TemporalCommand.command_type == "start"
            )
        )
        assert start_cmd is not None and start_cmd.superseded_at is not None
        assert (
            session.scalar(
                select(func.count(TaskTimelineEvent.id)).where(
                    TaskTimelineEvent.task_id == queued,
                    TaskTimelineEvent.event_type == TimelineEventType.TASK_CANCELLED,
                )
            )
            == 1
        )

    running = client.post(
        "/bridge/tasks",
        json={
            "repo_key": "dummy",
            "task_text": "Running task",
            "mode": "coding",
            "idempotency_key": "cancel-r",
        },
        headers=rotated_headers,
    ).json()["task_id"]
    with session_scope(sf) as session:
        t_run = session.get(Task, running)
        assert t_run is not None
        t_run.status = TaskStatus.IN_PROGRESS
    c_run = client.post(f"/bridge/tasks/{running}/cancel", headers=rotated_headers)
    assert c_run.status_code == 200
    assert c_run.json()["status"] == "cancelled"
