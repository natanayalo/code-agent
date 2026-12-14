import asyncio
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.pool import StaticPool

from db.base import Base
from db.enums import HumanInteractionStatus, HumanInteractionType, TaskStatus
from db.models import HumanInteraction, TemporalCommand
from orchestrator.execution import TaskExecutionService
from orchestrator.state import ApprovalCheckpoint, OrchestratorState, TaskRequest
from orchestrator.temporal.activities import TaskExecutionActivities
from repositories import (
    TaskRepository,
    create_engine_from_url,
    create_session_factory,
    session_scope,
)
from workers import Worker, WorkerRequest, WorkerResult


@pytest.fixture
def session_factory():
    """Create a SQLite-backed session factory for task endpoint tests."""
    engine = create_engine_from_url(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


class SlowWorker(Worker):
    """Worker that sleeps to simulate long-running tasks."""

    def __init__(self, result: WorkerResult, delay: float = 1.0) -> None:
        self.result = result
        self.delay = delay
        self.started = asyncio.Event()
        self.cancelled = False

    async def run(self, request: WorkerRequest) -> WorkerResult:
        self.started.set()
        try:
            await asyncio.sleep(self.delay)
            return self.result
        except asyncio.CancelledError:
            self.cancelled = True
            raise


@pytest.fixture
def slow_worker():
    return SlowWorker(
        WorkerResult(
            status="success",
            summary="Completed slowly",
            commands_run=[],
            files_changed=[],
            artifacts=[],
        ),
        delay=2.0,
    )


@pytest.fixture
def client(session_factory, slow_worker) -> TestClient:
    from apps.api.auth import ApiAuthConfig
    from apps.api.main import create_app

    app = create_app(
        task_service=TaskExecutionService(
            session_factory=session_factory,
            worker=slow_worker,
        ),
        auth_config=ApiAuthConfig(shared_secret=("a" * 32)),  # gitleaks:allow
    )
    with TestClient(app) as test_client:
        test_client.headers["X-Webhook-Token"] = (
            "a" * 32  # gitleaks:allow
        )
        yield test_client


def test_cancel_temporal_task_queues_workflow_cancellation(
    client: TestClient,
):
    """Temporal-backed cancellation should enqueue a durable cancel command."""
    response = client.post("/tasks", json={"task_text": "Temporal cancellation"})
    task_id = response.json()["task_id"]

    cancel_response = client.post(f"/tasks/{task_id}/cancel")

    assert cancel_response.status_code == 200
    assert cancel_response.json()["status"] == "cancelled"
    with session_scope(client.app.state.task_service.session_factory) as session:
        command = session.query(TemporalCommand).filter_by(command_type="cancel").one()
        assert command.task_id == task_id


def test_cancel_terminal_task_is_ignored(client: TestClient, session_factory):
    """Cancelling an already terminal task should return the task unchanged."""
    response = client.post("/tasks", json={"task_text": "Terminal test"})
    task_id = response.json()["task_id"]

    # Mark as completed manually
    with session_scope(session_factory) as session:
        task = TaskRepository(session).get(task_id)
        task.status = TaskStatus.COMPLETED
        session.flush()

    cancel_response = client.post(f"/tasks/{task_id}/cancel")
    assert cancel_response.status_code == 200
    assert cancel_response.json()["status"] == "completed"


def test_cancelled_task_is_terminal(client: TestClient, session_factory):
    """Once cancelled, a task cannot transition back to pending or in_progress."""
    response = client.post("/tasks", json={"task_text": "Terminal test"})
    task_id = response.json()["task_id"]

    client.post(f"/tasks/{task_id}/cancel")

    # Try to approve it if it was waiting (it shouldn't be, but let's test the state machine)
    # Re-using the conflict logic in apply_task_approval_decision
    approve_response = client.post(f"/tasks/{task_id}/approval", json={"approved": True})
    assert approve_response.status_code == 409


def test_cancel_task_clears_pending_approval_and_blocks_decision(
    client: TestClient,
    session_factory,
) -> None:
    """Cancelling a task with pending approval should resolve approval_status to cancelled."""
    response = client.post("/tasks", json={"task_text": "Approval cancel test"})
    assert response.status_code == 202
    task_id = response.json()["task_id"]

    with session_factory() as session:
        task = TaskRepository(session).get(task_id)
        assert task is not None
        task.constraints = {
            "requires_approval": True,
            "approval": {
                "status": "pending",
                "approval_type": "manual_approval",
                "reason": "Requires manual approval",
            },
        }
        flag_modified(task, "constraints")
        session.add(
            HumanInteraction(
                task_id=task_id,
                interaction_type=HumanInteractionType.PERMISSION,
                status=HumanInteractionStatus.PENDING,
                summary="Approve execution",
            )
        )
        session.commit()

    cancel_response = client.post(f"/tasks/{task_id}/cancel")
    assert cancel_response.status_code == 200
    payload = cancel_response.json()
    assert payload["status"] == "cancelled"
    assert payload["approval_status"] == "cancelled"
    assert payload["constraints"]["requires_approval"] is False
    assert payload["constraints"]["approval"]["status"] == "cancelled"
    assert payload["constraints"]["approval"]["source"] == "cancel"
    assert payload["pending_interaction_count"] == 0
    assert payload["pending_interactions"] == []

    with session_factory() as session:
        task = TaskRepository(session).get(task_id)
        assert task is not None
        assert task.status == TaskStatus.CANCELLED
        assert task.constraints["requires_approval"] is False
        assert task.constraints["approval"]["status"] == "cancelled"
        interaction = session.query(HumanInteraction).filter_by(task_id=task_id).one()
        assert interaction.status == HumanInteractionStatus.CANCELLED

    for approved in (True, False):
        decision_response = client.post(
            f"/tasks/{task_id}/approval",
            json={"approved": approved},
        )
        assert decision_response.status_code == 409

    refreshed = client.get(f"/tasks/{task_id}")
    assert refreshed.status_code == 200
    assert refreshed.json()["status"] == "cancelled"
    assert refreshed.json()["approval_status"] == "cancelled"


def test_persist_state_cancelled_does_not_overwrite_with_pending_approval(
    client: TestClient,
    session_factory,
) -> None:
    """Persisting cancelled state must not write pending approval back into constraints."""
    response = client.post("/tasks", json={"task_text": "Cancelled state persistence"})
    assert response.status_code == 202
    task_id = response.json()["task_id"]

    with session_factory() as session:
        task = TaskRepository(session).get(task_id)
        assert task is not None
        task.constraints = {
            "requires_approval": True,
            "approval": {
                "status": "pending",
                "approval_type": "manual_approval",
                "reason": "Needs approval",
            },
        }
        flag_modified(task, "constraints")
        session.commit()

    cancel_response = client.post(f"/tasks/{task_id}/cancel")
    assert cancel_response.status_code == 200

    activities = TaskExecutionActivities(service=client.app.state.task_service)
    now = datetime.now(UTC)
    stale_state = OrchestratorState(
        task=TaskRequest(task_id=task_id, task_text="Cancelled state persistence"),
        approval=ApprovalCheckpoint(
            required=True,
            status="pending",
            approval_type="manual_approval",
            reason="Needs approval",
        ),
    )
    activities._persist_state(  # noqa: SLF001
        task_id=task_id,
        state=stale_state,
        started_at=now,
        finished_at=now,
        force_status=TaskStatus.CANCELLED,
    )

    refreshed = client.get(f"/tasks/{task_id}")
    assert refreshed.status_code == 200
    assert refreshed.json()["status"] == "cancelled"
    assert refreshed.json()["approval_status"] == "cancelled"
    assert refreshed.json()["constraints"]["requires_approval"] is False
