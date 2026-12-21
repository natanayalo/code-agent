"""Refresh live metrics and paired evidence on the paused-by-default daily schedule."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from temporalio import activity, workflow
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
)
from temporalio.common import RetryPolicy

from apps.api.config import SystemConfig
from db.base import utc_now
from evaluation.worker_reliability_aggregator import build_operational_trends
from evaluation.worker_reliability_comparison import evaluate_paired_comparison
from evaluation.worker_reliability_policy import WorkerReliabilityPolicy
from orchestrator.worker_reliability_proposals import advance_reliability_review
from repositories import WorkerReliabilityRepository, session_scope
from workers.provider_quota import collect_provider_quotas

if TYPE_CHECKING:
    from orchestrator.execution import TaskExecutionService

logger = logging.getLogger(__name__)
RELIABILITY_SCHEDULE_ID = "worker-reliability:daily-refresh"


@workflow.defn
class WorkerReliabilityRefreshWorkflow:
    """Persist one snapshot, then advance any qualifying review."""

    @workflow.run
    async def run(self) -> dict[str, str | None]:
        snapshot_id = await workflow.execute_activity(
            "refresh_worker_reliability",
            workflow.now().isoformat(),
            start_to_close_timeout=timedelta(minutes=3),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        if snapshot_id is None:
            return {"status": "failed", "snapshot_id": None}
        for _ in range(15):
            review = await workflow.execute_activity(
                "advance_worker_reliability_review",
                snapshot_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            if not review:
                break
            await workflow.sleep(timedelta(minutes=1))
        return {"status": "ready", "snapshot_id": snapshot_id}


def refresh_worker_reliability(
    service: TaskExecutionService, policy: WorkerReliabilityPolicy, *, as_of: datetime | None = None
) -> str | None:
    """Save a durable snapshot or a failure marker while preserving prior evidence."""
    computed_at = as_of or utc_now()
    computed_at = computed_at.replace(tzinfo=computed_at.tzinfo or UTC).astimezone(UTC)
    version = policy.comparison_version
    try:
        with session_scope(service.session_factory) as session:
            repo = WorkerReliabilityRepository(session)
            latest = repo.get_latest_good_snapshot(comparison_version=version)
            if latest is not None:
                prior_time = latest.computed_at
                if prior_time.replace(tzinfo=prior_time.tzinfo or UTC) == computed_at:
                    return latest.id
            operational = build_operational_trends(session, as_of=computed_at)
            pairs = repo.list_benchmark_pair_outcomes(
                comparison_version=version, task_type=policy.task_type, mode=policy.mode
            )
            comparison = evaluate_paired_comparison(pairs, policy=policy)
            quotas = collect_provider_quotas()
            digest = hashlib.sha256(
                (
                    comparison.evidence_digest
                    + operational["30d"].evidence_digest
                    + operational["90d"].evidence_digest
                ).encode()
            ).hexdigest()
            result = repo.save_snapshot(
                comparison_version=version,
                policy_version=policy.policy_version,
                status="ready",
                checkpoint=comparison.decision_checkpoint or comparison.current_checkpoint,
                decision_status=comparison.decision_status,
                evidence_digest=digest,
                window_start=operational["90d"].window_start,
                window_end=computed_at,
                computed_at=computed_at,
                payload={
                    "operational": {
                        name: report.model_dump(mode="json") for name, report in operational.items()
                    },
                    "comparison": comparison.model_dump(mode="json"),
                    "quotas": quotas,
                },
            )
            snapshot_id = result.id
        logger.info("Worker reliability refreshed", extra={"snapshot_id": snapshot_id})
        return snapshot_id
    except Exception:
        logger.exception("Worker reliability refresh failed", extra={"comparison_version": version})
        with session_scope(service.session_factory) as session:
            WorkerReliabilityRepository(session).save_snapshot(
                comparison_version=version,
                policy_version=policy.policy_version,
                status="failed",
                checkpoint=None,
                decision_status="unavailable",
                evidence_digest="",
                window_start=None,
                window_end=None,
                computed_at=computed_at,
                error_message="Refresh failed. See worker logs for details.",
            )
        return None


class WorkerReliabilityRefreshActivities:
    def __init__(self, service: TaskExecutionService, config: SystemConfig) -> None:
        self.service = service
        self.config = config

    @activity.defn(name="refresh_worker_reliability")
    async def refresh(self, as_of: str) -> str | None:
        return await asyncio.to_thread(
            refresh_worker_reliability,
            self.service,
            WorkerReliabilityPolicy.from_env(),
            as_of=datetime.fromisoformat(as_of),
        )

    @activity.defn(name="advance_worker_reliability_review")
    async def advance_review(self, snapshot_id: str) -> bool:
        return await asyncio.to_thread(
            advance_reliability_review, self.service, self.config, snapshot_id
        )


async def install_worker_reliability_schedule(
    client: Client, task_queue: str
) -> Literal["created", "existing"]:
    """Install the daily schedule without changing an existing operator pause state."""
    schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            WorkerReliabilityRefreshWorkflow.run,
            id=RELIABILITY_SCHEDULE_ID,
            task_queue=task_queue,
        ),
        spec=ScheduleSpec(cron_expressions=["0 6 * * *"], time_zone_name="Asia/Jerusalem"),
        policy=SchedulePolicy(
            overlap=ScheduleOverlapPolicy.SKIP, catchup_window=timedelta(hours=1)
        ),
        state=ScheduleState(paused=True),
    )
    try:
        await client.create_schedule(RELIABILITY_SCHEDULE_ID, schedule)
    except ScheduleAlreadyRunningError:
        return "existing"
    logger.info("Installed paused worker reliability refresh schedule")
    return "created"
