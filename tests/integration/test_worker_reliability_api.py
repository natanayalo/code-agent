"""Auth and manual refresh contracts at the operator API."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from apps.api.routes.schedules import get_schedule_client
from orchestrator.temporal.worker_reliability_refresh import RELIABILITY_SCHEDULE_ID


def test_metrics_and_decisions_require_auth(client):
    client.headers.clear()
    prefix = "/metrics/worker-reliability"
    assert client.get(prefix).status_code == 401
    assert client.get(f"{prefix}/snapshots").status_code == 401
    assert client.get(f"{prefix}/snapshots/{uuid4()}").status_code == 401
    assert client.post(f"{prefix}/refresh").status_code == 401
    assert client.post(f"/proposals/{uuid4()}/accept").status_code == 401


def test_manual_refresh_requests_paused_schedule(client):
    trigger = AsyncMock()

    def get_handle(identity):
        assert identity == RELIABILITY_SCHEDULE_ID
        return SimpleNamespace(trigger=trigger)

    client.app.dependency_overrides[get_schedule_client] = lambda: SimpleNamespace(
        get_schedule_handle=get_handle
    )
    assert client.post("/metrics/worker-reliability/refresh").status_code == 202
    trigger.assert_awaited_once()
