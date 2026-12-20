"""Read-only review submission and record-only recommendation creation."""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from apps.api.config import SystemConfig
from db.enums import ProposalType, TaskStatus, WorkerRunStatus
from db.models import Task, WorkerReliabilityReview, WorkerRun
from evaluation.worker_reliability_comparison import PairedComparisonResult
from orchestrator.execution_types import DeliveryKey, SubmissionSession, TaskSubmission
from privacy.redaction import sanitize_untrusted_prose
from repositories import ProposalRepository, WorkerReliabilityRepository, session_scope

if TYPE_CHECKING:
    from orchestrator.execution import TaskExecutionService

logger = logging.getLogger(__name__)
Decision = Literal["adopt_candidate", "retain_baseline"]
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", flags=re.IGNORECASE | re.DOTALL)


def _extract_json_object(raw: str) -> str:
    """Strip optional markdown code fences and extract the JSON object payload."""
    text = (raw or "").strip()
    if not text:
        return ""
    fenced = re.fullmatch(r"```(?:json)?\s*(.*)\s*```", text, flags=re.IGNORECASE | re.DOTALL)
    if fenced is not None:
        text = fenced.group(1).strip()
    else:
        match = _CODE_FENCE_RE.search(text)
        if match is not None:
            text = match.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return text[start : end + 1]
    return text


class WorkerReliabilityRecommendation(BaseModel):
    """Strict answer contract for the worker reviewing frozen aggregate evidence."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    snapshot_id: str = Field(min_length=36, max_length=36)
    recommendation: Decision
    rationale: str = Field(min_length=1, max_length=1200)
    limitations: list[str] = Field(min_length=1, max_length=5)


def _review_submission(
    comparison: PairedComparisonResult,
    snapshot_id: str,
    config: SystemConfig,
    service: TaskExecutionService,
) -> TaskSubmission:
    repo_url = config.resolve_repo_key(config.worker_reliability_review_repo_key)
    if not repo_url or not config.worker_reliability_review_profile:
        raise ValueError("Review needs an allowlisted repository and a read-only worker profile.")
    profile = service.worker_profiles.get(config.worker_reliability_review_profile)
    if (
        not service.enable_worker_profiles
        or profile is None
        or profile.permission_profile != "read_only"
        or profile.mutation_policy != "read_only"
        or "summary" not in profile.supported_delivery_modes
    ):
        raise ValueError("The configured review worker profile must have read-only permissions.")
    evidence = comparison.model_dump(
        mode="json",
        include={
            "comparison_version",
            "decision_checkpoint",
            "trigger_reason",
            "recommended_action",
            "baseline",
            "candidate",
            "verified_delivery_diff",
            "cost_ratio",
            "cost_suppression_reason",
            "exclusion_reasons",
        },
    )
    evidence["snapshot_id"] = snapshot_id
    schema = WorkerReliabilityRecommendation.model_json_schema()
    return TaskSubmission(
        task_text=(
            "Review this frozen Worker Reliability comparison for the operator. "
            "Explain the statistically supported recommendation and its limitations. "
            "Do not modify files, routing, or configuration. Return only a JSON object "
            "matching this schema. Use the supplied snapshot_id and recommended_action.\n"
            + json.dumps({"schema": schema, "evidence": evidence}, sort_keys=True)
        ),
        repo_url=repo_url,
        worker_profile_override=config.worker_reliability_review_profile,
        constraints={
            "read_only": True,
            "delivery_mode": "summary",
            "worker_reliability_review": True,
            "exclude_from_provider_reliability": True,
            "enable_independent_verifier": False,
        },
        budget={"worker_timeout_seconds": 180, "orchestrator_timeout_seconds": 300},
        session=SubmissionSession(
            channel="schedule",
            external_user_id="system:worker-reliability",
            external_thread_id=f"worker-reliability:{comparison.comparison_version}",
        ),
    )


def _record_review_result(
    session: Session, review: WorkerReliabilityReview, expected: PairedComparisonResult
) -> bool:
    """Return whether the submitted task is still running."""
    repo = WorkerReliabilityRepository(session)
    task = session.get(Task, review.task_id) if review.task_id else None
    if task is None or task.status == TaskStatus.CANCELLED:
        repo.mark_review_completed(review.id, status="stopped")
        return False
    if task.status in {TaskStatus.PENDING, TaskStatus.IN_PROGRESS}:
        return True
    if task.status != TaskStatus.COMPLETED:
        repo.mark_review_failed(review.id, "Review task ended without a recommendation.")
        return False
    summary = session.scalar(
        select(WorkerRun.summary)
        .where(WorkerRun.task_id == task.id, WorkerRun.status == WorkerRunStatus.SUCCESS)
        .order_by(WorkerRun.started_at.desc(), WorkerRun.id.desc())
        .limit(1)
    )
    try:
        recommendation = WorkerReliabilityRecommendation.model_validate_json(
            _extract_json_object(summary or "")
        )
        if (
            recommendation.snapshot_id != review.snapshot_id
            or recommendation.recommendation != expected.recommended_action
            or any(not value.strip() or len(value) > 240 for value in recommendation.limitations)
        ):
            raise ValueError("Recommendation conflicts with the frozen snapshot or schema.")
    except ValueError:
        repo.mark_review_failed(review.id, "Worker reliability review returned invalid JSON.")
        logger.warning(
            "Worker reliability review returned invalid JSON", extra={"task_id": task.id}
        )
        return False

    metadata: dict[str, Any] = recommendation.model_dump(mode="json")
    metadata["rationale"] = sanitize_untrusted_prose(recommendation.rationale, max_chars=1200)
    metadata["limitations"] = [
        sanitize_untrusted_prose(value, max_chars=240) for value in recommendation.limitations
    ]
    title = (
        "Adopt the candidate worker profile"
        if recommendation.recommendation == "adopt_candidate"
        else "Retain the baseline worker profile"
    )
    proposal = ProposalRepository(session).create_proposal(
        session_id=task.session_id,
        task_id=task.id,
        title=title,
        summary=metadata["rationale"] or title,
        proposal_type=ProposalType.WORKER_RELIABILITY,
        metadata_payload={
            "snapshot_id": review.snapshot_id,
            "recommendation": metadata,
            "comparison_version": expected.comparison_version,
            "checkpoint": review.checkpoint,
        },
    )
    repo.mark_review_completed(review.id, proposal_id=proposal.id, recommendation_payload=metadata)
    logger.info("Worker reliability proposal created", extra={"proposal_id": proposal.id})
    return False


def advance_reliability_review(
    service: TaskExecutionService, config: SystemConfig, snapshot_id: str
) -> bool:
    """Advance one checkpoint through idempotent submission and proposal creation."""
    if not config.worker_reliability_review_enabled:
        return False
    with session_scope(service.session_factory) as session:
        repo = WorkerReliabilityRepository(session)
        snapshot = repo.get_snapshot(snapshot_id)
        if snapshot is None or snapshot.status != "ready":
            return False
        comparison = PairedComparisonResult.model_validate(snapshot.payload["comparison"])
        if not comparison.qualifies_for_review or comparison.decision_checkpoint is None:
            return False
        review, _ = repo.claim_review_checkpoint(
            comparison_version=comparison.comparison_version,
            checkpoint=comparison.decision_checkpoint,
            snapshot_id=snapshot_id,
            max_retries=2,
        )
        if review.status not in {"claimed", "submitted"} or not review.snapshot_id:
            return False
        # Lock through proposal insertion so two polls cannot create separate proposals.
        review = session.execute(
            select(WorkerReliabilityReview)
            .where(WorkerReliabilityReview.id == review.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one()
        pinned = repo.get_snapshot(review.snapshot_id) if review.snapshot_id else None
        if pinned is None:
            repo.mark_review_failed(review.id, "The pinned snapshot is missing.")
            return False
        expected = PairedComparisonResult.model_validate(pinned.payload["comparison"])
        if review.status == "submitted":
            return _record_review_result(session, review, expected)
        if review.status != "claimed":
            return False
        review_id, attempt, pinned_id = review.id, review.retry_count, pinned.id

    try:
        submission = _review_submission(expected, pinned_id, config, service)
        outcome = service.create_task_outcome(
            submission,
            delivery_key=DeliveryKey(
                channel="schedule", delivery_id=f"reliability-{review_id}-{attempt}"
            ),
        )
    except Exception as exc:
        with session_scope(service.session_factory) as session:
            WorkerReliabilityRepository(session).mark_review_failed(review_id, str(exc))
        logger.warning(
            "Worker reliability review submission failed",
            extra={"review_id": review_id, "snapshot_id": pinned_id},
            exc_info=True,
        )
        return False
    with session_scope(service.session_factory) as session:
        claimed = session.get(WorkerReliabilityReview, review_id, with_for_update=True)
        if claimed and claimed.status == "claimed" and claimed.retry_count == attempt:
            claimed.task_id = outcome.task_snapshot.task_id
            claimed.status = "submitted"
    return True
