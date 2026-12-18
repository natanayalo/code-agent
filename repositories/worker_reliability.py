"""Repository helpers for worker reliability usage, snapshots, reviews, and benchmarks."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from db.base import utc_now
from db.enums import CanonicalStage, CostUnit, TrafficSource
from db.worker_reliability_models import (
    BenchmarkPairOutcome,
    WorkerAttemptUsage,
    WorkerReliabilityReview,
    WorkerReliabilitySnapshot,
)


def _utc_aware(value: datetime) -> datetime:
    return value.replace(tzinfo=value.tzinfo or UTC)


class WorkerReliabilityRepository:
    """Persistence operations for worker attempt usage, reliability snapshots, and reviews."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def record_attempt_usage(
        self,
        *,
        attempt_id: str,
        worker_type: str,
        stage: CanonicalStage | str = CanonicalStage.OTHER,
        traffic_source: TrafficSource | str = TrafficSource.LIVE,
        task_id: str | None = None,
        worker_run_id: str | None = None,
        invocation_id: str | None = None,
        attempt_number: int = 1,
        model: str | None = None,
        reasoning_effort: str | None = None,
        termination_reason: str | None = None,
        exit_code: int | None = None,
        duration_seconds: float | None = None,
        usage_available: bool = False,
        cost_unit: CostUnit | str = CostUnit.UNKNOWN,
        pricing_version: str | None = None,
        billed_usd: float | None = None,
        estimated_credits: float | None = None,
        input_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        output_tokens: int | None = None,
        reasoning_output_tokens: int | None = None,
        total_tokens: int | None = None,
        recorded_at: datetime | None = None,
        metadata_payload: dict[str, Any] | None = None,
    ) -> WorkerAttemptUsage:
        """Persist one attempt usage record idempotently using attempt_id."""
        existing = self.get_attempt_usage_by_attempt_id(attempt_id)
        if existing is not None:
            return self._merge_existing_usage(
                existing, task_id=task_id, worker_run_id=worker_run_id
            )

        record = WorkerAttemptUsage(
            attempt_id=attempt_id,
            task_id=task_id,
            worker_run_id=worker_run_id,
            invocation_id=invocation_id,
            attempt_number=attempt_number,
            worker_type=worker_type,
            stage=CanonicalStage(stage),
            traffic_source=TrafficSource(traffic_source),
            model=model,
            reasoning_effort=reasoning_effort,
            termination_reason=termination_reason,
            exit_code=exit_code,
            duration_seconds=duration_seconds,
            usage_available=usage_available,
            cost_unit=CostUnit(cost_unit),
            pricing_version=pricing_version,
            billed_usd=billed_usd,
            estimated_credits=estimated_credits,
            input_tokens=input_tokens,
            cached_input_tokens=cached_input_tokens,
            output_tokens=output_tokens,
            reasoning_output_tokens=reasoning_output_tokens,
            total_tokens=total_tokens,
            recorded_at=recorded_at or utc_now(),
            metadata_payload=dict(metadata_payload or {}),
        )
        try:
            with self.session.begin_nested():
                self.session.add(record)
                self.session.flush()
            return record
        except IntegrityError:
            fetched = self.get_attempt_usage_by_attempt_id(attempt_id)
            if fetched is None:
                raise
            return self._merge_existing_usage(fetched, task_id=task_id, worker_run_id=worker_run_id)

    def _merge_existing_usage(
        self,
        existing: WorkerAttemptUsage,
        *,
        task_id: str | None,
        worker_run_id: str | None,
    ) -> WorkerAttemptUsage:
        if existing.task_id is None and task_id is not None:
            existing.task_id = task_id
        if existing.worker_run_id is None and worker_run_id is not None:
            existing.worker_run_id = worker_run_id
        self.session.flush()
        return existing

    def record_attempt_usages_bulk(
        self,
        items: Iterable[dict[str, Any]],
        *,
        default_task_id: str | None = None,
        default_worker_run_id: str | None = None,
    ) -> list[WorkerAttemptUsage]:
        """Idempotently persist an iterable of raw attempt-usage dictionaries."""
        saved: list[WorkerAttemptUsage] = []
        for item in items:
            attempt_id = str(item.get("attempt_id") or "").strip()
            worker_type = str(item.get("worker_type") or "").strip()
            if not attempt_id or not worker_type:
                continue
            saved.append(
                self.record_attempt_usage(
                    attempt_id=attempt_id,
                    worker_type=worker_type,
                    stage=str(item.get("stage") or CanonicalStage.OTHER.value),
                    traffic_source=str(item.get("traffic_source") or TrafficSource.LIVE.value),
                    task_id=item.get("task_id") or default_task_id,
                    worker_run_id=item.get("worker_run_id") or default_worker_run_id,
                    invocation_id=item.get("invocation_id"),
                    attempt_number=int(item.get("attempt_number") or item.get("attempt") or 1),
                    model=item.get("model"),
                    reasoning_effort=item.get("reasoning_effort"),
                    termination_reason=item.get("termination_reason"),
                    exit_code=item.get("exit_code"),
                    duration_seconds=item.get("duration_seconds"),
                    usage_available=bool(item.get("usage_available", False)),
                    cost_unit=str(item.get("cost_unit") or CostUnit.UNKNOWN.value),
                    pricing_version=item.get("pricing_version"),
                    billed_usd=item.get("billed_usd"),
                    estimated_credits=item.get("estimated_credits"),
                    input_tokens=item.get("input_tokens"),
                    cached_input_tokens=item.get("cached_input_tokens"),
                    output_tokens=item.get("output_tokens"),
                    reasoning_output_tokens=item.get("reasoning_output_tokens"),
                    total_tokens=item.get("total_tokens"),
                    recorded_at=item.get("recorded_at"),
                    metadata_payload=item.get("metadata_payload"),
                )
            )
        return saved

    def get_attempt_usage_by_attempt_id(self, attempt_id: str) -> WorkerAttemptUsage | None:
        stmt = select(WorkerAttemptUsage).where(WorkerAttemptUsage.attempt_id == attempt_id)
        return self.session.scalar(stmt)

    def list_attempt_usages(
        self,
        *,
        traffic_source: TrafficSource | None = None,
        task_ids: Sequence[str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[WorkerAttemptUsage]:
        stmt = select(WorkerAttemptUsage)
        if traffic_source is not None:
            stmt = stmt.where(WorkerAttemptUsage.traffic_source == traffic_source)
        if task_ids is not None:
            if not task_ids:
                return []
            stmt = stmt.where(WorkerAttemptUsage.task_id.in_(list(task_ids)))
        if since is not None:
            stmt = stmt.where(WorkerAttemptUsage.recorded_at >= _utc_aware(since))
        if until is not None:
            stmt = stmt.where(WorkerAttemptUsage.recorded_at <= _utc_aware(until))
        stmt = stmt.order_by(WorkerAttemptUsage.recorded_at.asc(), WorkerAttemptUsage.id.asc())
        return list(self.session.scalars(stmt).all())

    def save_snapshot(
        self,
        *,
        comparison_version: str,
        policy_version: str,
        status: str,
        checkpoint: int | None,
        decision_status: str,
        evidence_digest: str,
        window_start: datetime | None,
        window_end: datetime | None,
        computed_at: datetime | None = None,
        error_message: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> WorkerReliabilitySnapshot:
        """Persist a snapshot; successful snapshots advance latest_good pointer."""
        is_ready = status == "ready"
        if is_ready:
            self.session.execute(
                update(WorkerReliabilitySnapshot)
                .where(WorkerReliabilitySnapshot.is_latest_good.is_(True))
                .values(is_latest_good=False)
            )
        snapshot = WorkerReliabilitySnapshot(
            comparison_version=comparison_version,
            policy_version=policy_version,
            status=status,
            checkpoint=checkpoint,
            decision_status=decision_status,
            evidence_digest=evidence_digest,
            window_start=window_start,
            window_end=window_end,
            computed_at=computed_at or utc_now(),
            is_latest_good=is_ready,
            error_message=error_message,
            payload=dict(payload or {}),
        )
        self.session.add(snapshot)
        self.session.flush()
        return snapshot

    def get_snapshot(self, snapshot_id: str) -> WorkerReliabilitySnapshot | None:
        return self.session.get(WorkerReliabilitySnapshot, snapshot_id)

    def get_latest_good_snapshot(
        self, *, comparison_version: str | None = None
    ) -> WorkerReliabilitySnapshot | None:
        stmt = select(WorkerReliabilitySnapshot).where(WorkerReliabilitySnapshot.status == "ready")
        if comparison_version is not None:
            stmt = stmt.where(WorkerReliabilitySnapshot.comparison_version == comparison_version)
        stmt = stmt.order_by(
            WorkerReliabilitySnapshot.computed_at.desc(),
            WorkerReliabilitySnapshot.created_at.desc(),
            WorkerReliabilitySnapshot.id.desc(),
        ).limit(1)
        return self.session.scalar(stmt)

    def get_latest_snapshot_status(
        self, *, comparison_version: str | None = None
    ) -> WorkerReliabilitySnapshot | None:
        stmt = select(WorkerReliabilitySnapshot)
        if comparison_version is not None:
            stmt = stmt.where(WorkerReliabilitySnapshot.comparison_version == comparison_version)
        stmt = stmt.order_by(
            WorkerReliabilitySnapshot.computed_at.desc(),
            WorkerReliabilitySnapshot.created_at.desc(),
            WorkerReliabilitySnapshot.id.desc(),
        ).limit(1)
        return self.session.scalar(stmt)

    def list_snapshots(
        self,
        *,
        comparison_version: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkerReliabilitySnapshot]:
        stmt = select(WorkerReliabilitySnapshot)
        if comparison_version is not None:
            stmt = stmt.where(WorkerReliabilitySnapshot.comparison_version == comparison_version)
        stmt = (
            stmt.order_by(
                WorkerReliabilitySnapshot.computed_at.desc(),
                WorkerReliabilitySnapshot.created_at.desc(),
            )
            .offset(max(0, offset))
            .limit(max(1, limit))
        )
        return list(self.session.scalars(stmt).all())

    def get_review_for_cohort(
        self, comparison_version: str, checkpoint: int
    ) -> WorkerReliabilityReview | None:
        stmt = select(WorkerReliabilityReview).where(
            WorkerReliabilityReview.comparison_version == comparison_version,
            WorkerReliabilityReview.checkpoint == checkpoint,
        )
        return self.session.scalar(stmt)

    def claim_review_checkpoint(
        self,
        *,
        comparison_version: str,
        checkpoint: int,
        snapshot_id: str,
        max_retries: int = 3,
    ) -> tuple[WorkerReliabilityReview, bool]:
        """Atomically claim a (comparison_version, checkpoint) slot for bounded review execution."""
        existing = self.get_review_for_cohort(comparison_version, checkpoint)
        if existing is not None:
            return self._try_reclaim_existing_review(existing, max_retries=max_retries)

        review = WorkerReliabilityReview(
            comparison_version=comparison_version,
            checkpoint=checkpoint,
            snapshot_id=snapshot_id,
            status="claimed",
            retry_count=0,
            claimed_at=utc_now(),
        )
        try:
            with self.session.begin_nested():
                self.session.add(review)
                self.session.flush()
            return review, True
        except IntegrityError:
            fetched = self.get_review_for_cohort(comparison_version, checkpoint)
            if fetched is None:
                raise
            return self._try_reclaim_existing_review(fetched, max_retries=max_retries)

    def _try_reclaim_existing_review(
        self,
        review: WorkerReliabilityReview,
        *,
        max_retries: int,
    ) -> tuple[WorkerReliabilityReview, bool]:
        retry = self.session.scalar(
            update(WorkerReliabilityReview)
            .where(
                WorkerReliabilityReview.id == review.id,
                WorkerReliabilityReview.status == "failed",
                WorkerReliabilityReview.retry_count < max_retries,
            )
            .values(
                status="claimed",
                retry_count=WorkerReliabilityReview.retry_count + 1,
                task_id=None,
                claimed_at=utc_now(),
            )
            .returning(WorkerReliabilityReview)
            .execution_options(populate_existing=True)
        )
        return (retry, True) if retry is not None else (review, False)

    def mark_review_completed(
        self,
        review_id: str,
        *,
        task_id: str | None = None,
        proposal_id: str | None = None,
        recommendation_payload: dict[str, Any] | None = None,
        status: str = "completed",
    ) -> WorkerReliabilityReview | None:
        review = self.session.get(WorkerReliabilityReview, review_id)
        if review is None:
            return None
        review.status = status
        if task_id is not None:
            review.task_id = task_id
        if proposal_id is not None:
            review.proposal_id = proposal_id
        if recommendation_payload is not None:
            review.recommendation_payload = recommendation_payload
        review.last_error = None
        review.completed_at = utc_now()
        self.session.flush()
        return review

    def mark_review_failed(
        self, review_id: str, error_message: str
    ) -> WorkerReliabilityReview | None:
        review = self.session.get(WorkerReliabilityReview, review_id)
        if review is None:
            return None
        review.status = "failed"
        review.last_error = error_message[:2000]
        self.session.flush()
        return review

    def list_reviews(
        self, *, comparison_version: str | None = None
    ) -> list[WorkerReliabilityReview]:
        stmt = select(WorkerReliabilityReview)
        if comparison_version is not None:
            stmt = stmt.where(WorkerReliabilityReview.comparison_version == comparison_version)
        stmt = stmt.order_by(WorkerReliabilityReview.checkpoint.asc())
        return list(self.session.scalars(stmt).all())

    def upsert_benchmark_pair_outcomes(
        self, outcomes: Sequence[dict[str, Any]]
    ) -> list[BenchmarkPairOutcome]:
        """Insert or return sanitized matched-pair benchmark outcomes idempotently."""
        saved: list[BenchmarkPairOutcome] = []
        for item in outcomes:
            batch_id = str(item["batch_id"])
            pair_group = str(item["pair_group"])
            lookup = select(BenchmarkPairOutcome).where(
                BenchmarkPairOutcome.batch_id == batch_id,
                BenchmarkPairOutcome.pair_group == pair_group,
            )
            existing = self.session.scalar(lookup)
            if existing is not None:
                saved.append(existing)
                continue
            record = BenchmarkPairOutcome(
                batch_id=batch_id,
                pair_group=pair_group,
                comparison_version=str(item["comparison_version"]),
                policy_version=str(item["policy_version"]),
                task_type=str(item["task_type"]),
                mode=str(item["mode"]),
                prompt_sha256=str(item["prompt_sha256"]),
                baseline_worker=str(item["baseline_worker"]),
                candidate_worker=str(item["candidate_worker"]),
                is_valid_pair=bool(item.get("is_valid_pair", True)),
                exclusion_reason=item.get("exclusion_reason"),
                baseline_verified_delivery=bool(item.get("baseline_verified_delivery", False)),
                candidate_verified_delivery=bool(item.get("candidate_verified_delivery", False)),
                baseline_failure_reason=item.get("baseline_failure_reason"),
                candidate_failure_reason=item.get("candidate_failure_reason"),
                baseline_latency_seconds=item.get("baseline_latency_seconds"),
                candidate_latency_seconds=item.get("candidate_latency_seconds"),
                baseline_cost_value=item.get("baseline_cost_value"),
                candidate_cost_value=item.get("candidate_cost_value"),
                baseline_cost_unit=CostUnit(
                    str(item.get("baseline_cost_unit") or CostUnit.UNKNOWN.value)
                ),
                candidate_cost_unit=CostUnit(
                    str(item.get("candidate_cost_unit") or CostUnit.UNKNOWN.value)
                ),
                baseline_usage_available=bool(item.get("baseline_usage_available", False)),
                candidate_usage_available=bool(item.get("candidate_usage_available", False)),
                evaluator_provider=item.get("evaluator_provider"),
                evaluator_model=item.get("evaluator_model"),
                evidence_digest=str(item["evidence_digest"]),
                recorded_at=item.get("recorded_at") or utc_now(),
                metadata_payload=dict(item.get("metadata_payload") or {}),
            )
            try:
                with self.session.begin_nested():
                    self.session.add(record)
                    self.session.flush()
            except IntegrityError:
                existing = self.session.scalar(lookup)
                if existing is None:
                    raise
                record = existing
            saved.append(record)
        return saved

    def list_benchmark_pair_outcomes(
        self,
        *,
        comparison_version: str | None = None,
        task_type: str | None = None,
        mode: str | None = None,
    ) -> list[BenchmarkPairOutcome]:
        stmt = select(BenchmarkPairOutcome)
        if comparison_version is not None:
            stmt = stmt.where(BenchmarkPairOutcome.comparison_version == comparison_version)
        if task_type is not None:
            stmt = stmt.where(BenchmarkPairOutcome.task_type == task_type)
        if mode is not None:
            stmt = stmt.where(BenchmarkPairOutcome.mode == mode)
        stmt = stmt.order_by(
            BenchmarkPairOutcome.recorded_at.asc(),
            BenchmarkPairOutcome.pair_group.asc(),
        )
        return list(self.session.scalars(stmt).all())
