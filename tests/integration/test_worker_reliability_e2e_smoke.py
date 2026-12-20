"""Seeded benchmark and live evidence through review and operator decision."""

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from apps.api.config import SystemConfig
from db.enums import TaskStatus, WorkerRunStatus, WorkerRuntimeMode, WorkerType
from db.models import Task, WorkerRun
from evaluation.read_only_investigation_contract import (
    BenchmarkPublication,
    SanitizedBenchmarkPair,
    import_verified_publication,
)
from evaluation.worker_reliability_policy import ReliabilityThresholds, WorkerReliabilityPolicy
from orchestrator.execution_types import TaskSubmission
from orchestrator.temporal.worker_reliability_refresh import refresh_worker_reliability
from orchestrator.worker_reliability_proposals import (
    WorkerReliabilityRecommendation,
    advance_reliability_review,
)
from repositories import WorkerReliabilityRepository, session_scope
from workers import WorkerProfile


def _publish(session, policy):
    publication = BenchmarkPublication(
        cohort=policy,
        evaluator_provider="qwen",
        evaluator_model="frozen-model",
        pairs=tuple(
            SanitizedBenchmarkPair(
                pair_group=f"{index:06d}-pair",
                prompt_sha256="a" * 64,
                is_valid_pair=True,
                baseline_verified_delivery=index % 2 == 0,
                candidate_verified_delivery=True,
            )
            for index in range(40)
        ),
    )
    artifact = publication.model_dump_json().encode()
    with pytest.raises(ValueError, match="SHA-256"):
        import_verified_publication(session, artifact, expected_sha256="b" * 64)
    expected = hashlib.sha256(artifact).hexdigest()
    assert import_verified_publication(session, artifact, expected_sha256=expected) == 40
    assert import_verified_publication(session, artifact, expected_sha256=expected) == 40


def _review_config(service):
    profile = WorkerProfile(
        name="reliability-read-only",
        worker_type="codex",
        runtime_mode=WorkerRuntimeMode.NATIVE_AGENT,
        permission_profile="read_only",
        mutation_policy="read_only",
        supported_delivery_modes=["summary"],
    )
    service.worker_profiles[profile.name] = profile
    service.enable_worker_profiles = True
    return SystemConfig(
        default_image="test",
        workspace_root="test",
        allowed_repos={"repo": "https://example.com/repo"},
        worker_reliability_review_enabled=True,
        worker_reliability_review_profile=profile.name,
        worker_reliability_review_repo_key="repo",
    )


def _finish_review(session, policy, snapshot_id, *, failed=False):
    review = WorkerReliabilityRepository(session).get_review_for_cohort(
        policy.comparison_version, 40
    )
    assert review is not None and review.snapshot_id == snapshot_id
    task = session.get(Task, review.task_id)
    assert task.constraints["read_only"]
    assert task.constraints["worker_profile_override"] == "reliability-read-only"
    task.status = TaskStatus.FAILED if failed else TaskStatus.COMPLETED
    if not failed:
        recommendation = WorkerReliabilityRecommendation(
            snapshot_id=snapshot_id,
            recommendation="adopt_candidate",
            rationale="Verified delivery improved.",
            limitations=["Cost coverage is incomplete."],
        )
        session.add(
            WorkerRun(
                task_id=task.id,
                worker_type=WorkerType.CODEX,
                status=WorkerRunStatus.SUCCESS,
                started_at=datetime.now(UTC),
                summary=recommendation.model_dump_json(),
            )
        )


@pytest.mark.parametrize("decision", ["accept", "reject"])
def test_evidence_to_record_only_decision(client, session_factory, decision):
    service = client.app.state.task_service
    policy = WorkerReliabilityPolicy(thresholds=ReliabilityThresholds(bootstrap_resamples=100))
    config = _review_config(service)
    current = datetime.now(UTC)
    live = service.create_task_outcome(
        TaskSubmission(
            task_text="Investigate without changing files",
            constraints={"read_only": True},
            worker_override=WorkerType.CODEX,
        )
    )
    benchmark = service.create_task_outcome(
        TaskSubmission(
            task_text="Benchmark investigation",
            constraints={"read_only": True},
            worker_override=WorkerType.CODEX,
        )
    )
    with session_scope(session_factory) as session:
        task = session.get(Task, live.task_snapshot.task_id)
        task.status = TaskStatus.COMPLETED
        task.created_at = current - timedelta(minutes=5)
        benchmark_task = session.get(Task, benchmark.task_snapshot.task_id)
        benchmark_task.status = TaskStatus.COMPLETED
        benchmark_task.created_at = task.created_at
        WorkerReliabilityRepository(session).record_attempt_usage(
            attempt_id="benchmark-attempt",
            worker_type="codex",
            traffic_source="benchmark",
            task_id=benchmark_task.id,
        )
        _publish(session, policy)
    snapshot_id = refresh_worker_reliability(service, policy, as_of=current)
    assert snapshot_id is not None
    snapshot = client.get(f"/metrics/worker-reliability/snapshots/{snapshot_id}").json()
    assert (
        snapshot["payload"]["operational"]["30d"]["providers"]["codex"][
            "missing_verification_count"
        ]
        == 1
    )
    assert snapshot["payload"]["comparison"]["decision_checkpoint"] == 40
    assert advance_reliability_review(service, config, snapshot_id)
    assert advance_reliability_review(service, config, snapshot_id)
    with session_scope(session_factory) as session:
        assert session.scalar(select(func.count()).select_from(Task)) == 3
        _finish_review(session, policy, snapshot_id, failed=True)
    assert not advance_reliability_review(service, config, snapshot_id)
    following = refresh_worker_reliability(service, policy, as_of=current + timedelta(days=1))
    assert following is not None and following != snapshot_id
    assert advance_reliability_review(service, config, following)
    with session_scope(session_factory) as session:
        _finish_review(session, policy, snapshot_id)
    assert not advance_reliability_review(service, config, following)
    proposals = client.get("/proposals?proposal_type=worker_reliability").json()
    assert len(proposals) == 1
    assert proposals[0]["metadata_payload"]["snapshot_id"] == snapshot_id
    endpoint = f"/proposals/{proposals[0]['proposal_id']}/{decision}"
    response = client.post(endpoint)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == ("accepted" if decision == "accept" else "rejected")
    if decision == "accept":
        assert body["metadata_payload"]["decision_mode"] == "record_only"
        assert client.post(endpoint).json()["metadata_payload"] == body["metadata_payload"]
    assert not advance_reliability_review(service, config, following)
    with session_scope(session_factory) as session:
        assert session.scalar(select(func.count()).select_from(Task)) == 4
    assert len(client.get("/proposals?proposal_type=worker_reliability").json()) == 1


def _seed_ready_snapshot(client, session_factory):
    service = client.app.state.task_service
    policy = WorkerReliabilityPolicy(thresholds=ReliabilityThresholds(bootstrap_resamples=100))
    config = _review_config(service)
    with session_scope(session_factory) as session:
        _publish(session, policy)
    snapshot_id = refresh_worker_reliability(service, policy, as_of=datetime.now(UTC))
    assert snapshot_id is not None
    return service, policy, config, snapshot_id


def test_submission_error_marks_review_failed_and_respects_max_retries(
    client, session_factory, monkeypatch
):
    service, policy, config, snapshot_id = _seed_ready_snapshot(client, session_factory)
    calls = 0

    def fail_submit(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise RuntimeError("submission backend unavailable")

    monkeypatch.setattr(service, "create_task_outcome", fail_submit)

    for expected_retry in (0, 1, 2):
        assert not advance_reliability_review(service, config, snapshot_id)
        with session_scope(session_factory) as session:
            review = WorkerReliabilityRepository(session).get_review_for_cohort(
                policy.comparison_version, 40
            )
            assert review is not None
            assert review.status == "failed"
            assert review.retry_count == expected_retry
            assert review.last_error == "submission backend unavailable"

    assert not advance_reliability_review(service, config, snapshot_id)
    assert calls == 3
    with session_scope(session_factory) as session:
        review = WorkerReliabilityRepository(session).get_review_for_cohort(
            policy.comparison_version, 40
        )
        assert review is not None
        assert review.status == "failed"
        assert review.retry_count == 2


def test_fenced_json_summary_creates_proposal(client, session_factory):
    service, policy, config, snapshot_id = _seed_ready_snapshot(client, session_factory)
    assert advance_reliability_review(service, config, snapshot_id)
    with session_scope(session_factory) as session:
        review = WorkerReliabilityRepository(session).get_review_for_cohort(
            policy.comparison_version, 40
        )
        task = session.get(Task, review.task_id)
        task.status = TaskStatus.COMPLETED
        recommendation = WorkerReliabilityRecommendation(
            snapshot_id=snapshot_id,
            recommendation="adopt_candidate",
            rationale="Verified delivery improved clearly.",
            limitations=["Cost coverage is incomplete."],
        )
        session.add(
            WorkerRun(
                task_id=task.id,
                worker_type=WorkerType.CODEX,
                status=WorkerRunStatus.SUCCESS,
                started_at=datetime.now(UTC),
                summary=f"```json\n{recommendation.model_dump_json()}\n```",
            )
        )

    assert not advance_reliability_review(service, config, snapshot_id)
    with session_scope(session_factory) as session:
        review = WorkerReliabilityRepository(session).get_review_for_cohort(
            policy.comparison_version, 40
        )
        assert review is not None and review.status == "completed"
    proposals = client.get("/proposals?proposal_type=worker_reliability").json()
    assert len(proposals) == 1
    assert proposals[0]["metadata_payload"]["snapshot_id"] == snapshot_id


@pytest.mark.parametrize(
    "bad_summary",
    [
        "not valid json at all",
        '{"snapshot_id": "00000000-0000-0000-0000-000000000000", '
        '"recommendation": "adopt_candidate", "rationale": "x", "limitations": []}',
    ],
)
def test_invalid_or_empty_limitations_review_transitions_to_failed_and_retries(
    client, session_factory, bad_summary
):
    service, policy, config, snapshot_id = _seed_ready_snapshot(client, session_factory)
    assert advance_reliability_review(service, config, snapshot_id)
    with session_scope(session_factory) as session:
        review = WorkerReliabilityRepository(session).get_review_for_cohort(
            policy.comparison_version, 40
        )
        task = session.get(Task, review.task_id)
        task.status = TaskStatus.COMPLETED
        session.add(
            WorkerRun(
                task_id=task.id,
                worker_type=WorkerType.CODEX,
                status=WorkerRunStatus.SUCCESS,
                started_at=datetime.now(UTC),
                summary=bad_summary,
            )
        )

    assert not advance_reliability_review(service, config, snapshot_id)
    with session_scope(session_factory) as session:
        review = WorkerReliabilityRepository(session).get_review_for_cohort(
            policy.comparison_version, 40
        )
        assert review is not None
        assert review.status == "failed"
        assert review.retry_count == 0

    assert advance_reliability_review(service, config, snapshot_id)
    with session_scope(session_factory) as session:
        review = WorkerReliabilityRepository(session).get_review_for_cohort(
            policy.comparison_version, 40
        )
        assert review is not None
        assert review.status == "submitted"
        assert review.retry_count == 1
        _finish_review(session, policy, snapshot_id)

    assert not advance_reliability_review(service, config, snapshot_id)
    with session_scope(session_factory) as session:
        review = WorkerReliabilityRepository(session).get_review_for_cohort(
            policy.comparison_version, 40
        )
        assert review is not None and review.status == "completed"


def test_recommendation_rejects_empty_limitations():
    with pytest.raises(ValidationError):
        WorkerReliabilityRecommendation(
            snapshot_id="a" * 36,
            recommendation="adopt_candidate",
            rationale="Improved delivery.",
            limitations=[],
        )
