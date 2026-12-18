"""Operational metrics route for the code-agent service."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from temporalio.client import Client, ScheduleOverlapPolicy
from temporalio.service import RPCError

from apps.api.dependencies import get_task_service, require_any_valid_auth
from apps.api.routes.schedules import get_schedule_client
from orchestrator.execution import OperationalMetrics, TaskExecutionService
from orchestrator.temporal.worker_reliability_refresh import RELIABILITY_SCHEDULE_ID
from repositories import WorkerReliabilityRepository, session_scope

router = APIRouter(
    prefix="/metrics", tags=["metrics"], dependencies=[Depends(require_any_valid_auth)]
)


@router.get("", response_model=OperationalMetrics)
def get_metrics(
    task_service: TaskExecutionService = Depends(get_task_service),
    window_hours: int | None = 24,
) -> OperationalMetrics:
    """Return aggregated operational metrics for the service."""
    return task_service.get_operational_metrics(window_hours=window_hours)


class ReliabilitySnapshot(BaseModel):
    snapshot_id: str
    comparison_version: str
    policy_version: str
    status: str
    checkpoint: int | None
    decision_status: str
    evidence_digest: str
    computed_at: datetime
    error_message: str | None
    payload: dict[str, Any]


class ReliabilityView(BaseModel):
    latest_good: ReliabilitySnapshot | None
    latest_refresh: ReliabilitySnapshot | None
    stale: bool


def _snapshot_view(row: Any) -> ReliabilitySnapshot:
    return ReliabilitySnapshot(
        snapshot_id=row.id,
        comparison_version=row.comparison_version,
        policy_version=row.policy_version,
        status=row.status,
        checkpoint=row.checkpoint,
        decision_status=row.decision_status,
        evidence_digest=row.evidence_digest,
        computed_at=row.computed_at.replace(tzinfo=row.computed_at.tzinfo or UTC),
        error_message=row.error_message,
        payload=row.payload,
    )


@router.get("/worker-reliability")
def get_worker_reliability(
    comparison_version: str | None = None,
    task_service: TaskExecutionService = Depends(get_task_service),
) -> ReliabilityView:
    with session_scope(task_service.session_factory) as session:
        repo = WorkerReliabilityRepository(session)
        latest = repo.get_latest_snapshot_status(comparison_version=comparison_version)
        good = repo.get_latest_good_snapshot(comparison_version=comparison_version)
        good_view = _snapshot_view(good) if good is not None else None
        latest_view = _snapshot_view(latest) if latest is not None else None
    return ReliabilityView(
        latest_good=good_view,
        latest_refresh=latest_view,
        stale=good_view is None
        or (latest_view is not None and latest_view.status == "failed")
        or datetime.now(UTC) - good_view.computed_at > timedelta(hours=30),
    )


@router.get("/worker-reliability/snapshots")
def list_worker_reliability_snapshots(
    comparison_version: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    task_service: TaskExecutionService = Depends(get_task_service),
) -> list[ReliabilitySnapshot]:
    with session_scope(task_service.session_factory) as session:
        rows = WorkerReliabilityRepository(session).list_snapshots(
            comparison_version=comparison_version, limit=limit, offset=offset
        )
        return [_snapshot_view(row) for row in rows]


@router.get("/worker-reliability/snapshots/{snapshot_id}")
def get_worker_reliability_snapshot(
    snapshot_id: UUID, task_service: TaskExecutionService = Depends(get_task_service)
) -> ReliabilitySnapshot:
    with session_scope(task_service.session_factory) as session:
        row = WorkerReliabilityRepository(session).get_snapshot(str(snapshot_id))
        if row is None:
            raise HTTPException(status_code=404, detail="Reliability snapshot not found")
        return _snapshot_view(row)


@router.post("/worker-reliability/refresh", status_code=202)
async def trigger_worker_reliability_refresh(
    client: Client = Depends(get_schedule_client),
) -> dict[str, str]:
    try:
        await client.get_schedule_handle(RELIABILITY_SCHEDULE_ID).trigger(
            overlap=ScheduleOverlapPolicy.SKIP
        )
    except RPCError as exc:
        raise HTTPException(status_code=503, detail="Reliability refresh is unavailable") from exc
    return {"status": "requested"}
