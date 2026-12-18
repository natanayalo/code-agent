"""Durable refresh failure reporting and paused schedule installation."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from apps.api.config import SystemConfig
from evaluation.worker_reliability_policy import WorkerReliabilityPolicy
from orchestrator.temporal.worker_reliability_refresh import (
    RELIABILITY_SCHEDULE_ID,
    WorkerReliabilityRefreshActivities,
    WorkerReliabilityRefreshWorkflow,
    install_worker_reliability_schedule,
    refresh_worker_reliability,
)
from tests.integration.test_temporal_compatibility import _connect
from tests.integration.test_temporal_schedules_compatibility import _wait_for_scheduled_result


def test_failed_refresh_serves_last_good_snapshot(client, monkeypatch):
    service = client.app.state.task_service
    policy = WorkerReliabilityPolicy()
    now = datetime.now(UTC)
    good = refresh_worker_reliability(service, policy, as_of=now)
    assert good
    assert refresh_worker_reliability(service, policy, as_of=now) == good

    def unavailable(*args, **kwargs):
        raise RuntimeError("private infrastructure details")

    monkeypatch.setattr(
        "orchestrator.temporal.worker_reliability_refresh.build_operational_trends", unavailable
    )
    assert refresh_worker_reliability(service, policy, as_of=now + timedelta(seconds=1)) is None
    response = client.get("/metrics/worker-reliability").json()
    assert response["stale"]
    assert response["latest_good"]["snapshot_id"] == good
    assert response["latest_refresh"]["status"] == "failed"
    assert "private" not in response["latest_refresh"]["error_message"]
    assert len(client.get("/metrics/worker-reliability/snapshots").json()) == 2


@pytest.mark.anyio
async def test_schedule_is_installed_paused():
    client = AsyncMock()
    assert await install_worker_reliability_schedule(client, "test-queue") == "created"
    identity, schedule = client.create_schedule.call_args.args
    assert identity == RELIABILITY_SCHEDULE_ID
    assert schedule.state.paused
    assert schedule.spec.time_zone_name == "Asia/Jerusalem"
    assert schedule.spec.cron_expressions == ["0 6 * * *"]
    assert schedule.action.task_queue == "test-queue"


@pytest.mark.anyio
async def test_manual_temporal_trigger_executes_while_schedule_is_paused(client):
    temporal = await _connect()
    queue = f"worker-reliability-smoke-{uuid4().hex}"
    config = SystemConfig(default_image="test", workspace_root="test")
    activities = WorkerReliabilityRefreshActivities(client.app.state.task_service, config)
    assert await install_worker_reliability_schedule(temporal, queue) == "created"
    schedule = temporal.get_schedule_handle(RELIABILITY_SCHEDULE_ID)
    try:
        async with Worker(
            temporal,
            task_queue=queue,
            workflows=[WorkerReliabilityRefreshWorkflow],
            activities=[activities.refresh, activities.advance_review],
            workflow_runner=UnsandboxedWorkflowRunner(),
        ):
            await schedule.trigger()
            result = await _wait_for_scheduled_result(temporal, schedule)
        assert result["status"] == "ready"
        assert (await schedule.describe()).schedule.state.paused
        assert await install_worker_reliability_schedule(temporal, queue) == "existing"
        response = client.get("/metrics/worker-reliability").json()
        assert response["latest_good"]["snapshot_id"] == result["snapshot_id"]
    finally:
        await schedule.delete()
