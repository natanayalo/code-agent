"""Unit tests for CIPollingScheduler in apps/api/ci_polling.py."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.pool import StaticPool

from apps.api.ci_polling import CIPollingScheduler
from apps.api.config import SystemConfig
from db.base import Base
from db.enums import WorkerRunStatus
from db.models import Session as ConversationSession
from db.models import Task, User, WorkerRun
from repositories import create_engine_from_url, create_session_factory


@pytest.fixture
def session_factory():
    engine = create_engine_from_url(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


@pytest.fixture
def sample_user_and_session(session_factory):
    with session_factory() as session:
        user = User(external_user_id="usr-1", display_name="Test User")
        session.add(user)
        session.flush()
        conv = ConversationSession(user_id=user.id, channel="telegram", external_thread_id="th-1")
        session.add(conv)
        session.commit()
        return user, conv


def test_ci_polling_scheduler_start_stop(monkeypatch):
    task_service = MagicMock()
    config_disabled = SystemConfig(
        default_image="img", workspace_root="/tmp", ci_polling_enabled=False
    )
    scheduler = CIPollingScheduler(task_service, config_disabled)

    # Disabled
    scheduler.start()
    assert scheduler._running is False

    # Enabled but no session_factory
    config_enabled = SystemConfig(
        default_image="img", workspace_root="/tmp", ci_polling_enabled=True
    )
    scheduler_enabled = CIPollingScheduler(task_service, config_enabled)
    scheduler_enabled.start()
    assert scheduler_enabled._running is False

    # session_factory set but no event loop
    scheduler_enabled.session_factory = MagicMock()
    scheduler_enabled.start()
    assert scheduler_enabled._running is False

    # In async loop
    async def run_test():
        monkeypatch.setenv("GH_TOKEN", "dummy_token")  # gitleaks:allow

        scheduler_enabled.start()
        assert scheduler_enabled._running is True
        await scheduler_enabled.stop()
        assert scheduler_enabled._running is False
        assert scheduler_enabled._task is None

    asyncio.run(run_test())


def test_get_pending_runs(session_factory, sample_user_and_session):
    user, conv = sample_user_and_session
    task_service = MagicMock()
    task_service.session_factory = session_factory
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)

    with session_factory() as session:
        t = Task(
            session_id=conv.id,
            task_text="Task text",
            repo_url="https://github.com/org/repo",
            secret_refs=[{"name": "ephem_github"}],
        )
        session.add(t)
        session.flush()

        run = WorkerRun(
            task_id=t.id,
            session_id=conv.id,
            worker_type="codex",
            started_at=datetime.now(UTC) - timedelta(hours=1),
            status=WorkerRunStatus.SUCCESS,
            delivery_metadata={
                "delivery_mode": "draft_pr",
                "branch_name": "feat-1",
                "ci_status": None,
            },
        )
        session.add(run)

        run_no_meta = WorkerRun(
            task_id=t.id,
            session_id=conv.id,
            worker_type="codex",
            started_at=datetime.now(UTC) - timedelta(hours=1),
            status=WorkerRunStatus.SUCCESS,
            delivery_metadata=None,
        )
        session.add(run_no_meta)

        run_summary = WorkerRun(
            task_id=t.id,
            session_id=conv.id,
            worker_type="codex",
            started_at=datetime.now(UTC) - timedelta(hours=1),
            status=WorkerRunStatus.SUCCESS,
            delivery_metadata={"delivery_mode": "summary"},
        )
        session.add(run_summary)
        session.commit()

    pending = scheduler._get_pending_runs()
    assert len(pending) == 1
    assert pending[0]["delivery_metadata"]["branch_name"] == "feat-1"
    assert pending[0]["secret_refs"] == [{"name": "ephem_github"}]
    reviews = scheduler._get_review_comment_runs()
    assert reviews[0]["secret_refs"] == [{"name": "ephem_github"}]


def test_get_pr_checks():
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)

    with patch(
        "apps.api.ci_polling.fetch_pr_checks_rest", return_value=([{"name": "test"}], False)
    ):
        assert scheduler._get_pr_checks("branch-1", "org/repo", "r1", {"GH_TOKEN": "token"}) == [
            {"name": "test"}
        ]
    with (
        patch("apps.api.ci_polling.fetch_pr_checks_rest", return_value=(None, True)),
        patch("apps.api.ci_polling.fetch_pr_state_rest", return_value=(None, True)),
    ):
        with patch.object(scheduler, "_update_run_ci_metadata") as update:
            assert (
                scheduler._get_pr_checks("branch-1", "org/repo", "r1", {"GITHUB_TOKEN": "token"})
                is None
            )
            update.assert_called_once_with("r1", "not_found", [])


def test_poll_run():
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)

    run_info = {
        "run_id": "r1",
        "task_id": "t1",
        "repo_url": "https://github.com/org/repo",
        "delivery_metadata": {"branch_name": "feat-1", "head_sha": "abc1234"},
        "secrets": {"GH_TOKEN": "dummy_token"},  # gitleaks:allow
    }

    with (
        patch.object(scheduler, "_get_pr_checks") as mock_checks,
        patch.object(scheduler, "_update_run_ci_metadata") as mock_update,
        patch.object(scheduler, "_submit_repair_task") as mock_repair,
    ):
        mock_checks.return_value = [{"name": "build", "state": "FAILURE", "link": "http://build"}]
        scheduler._poll_run(run_info)

        mock_update.assert_called_once_with(
            "r1", "failed", [{"name": "build", "state": "FAILURE", "link": "http://build"}]
        )
        mock_repair.assert_called_once()


def test_update_run_ci_metadata(session_factory, sample_user_and_session):
    user, conv = sample_user_and_session
    task_service = MagicMock()
    task_service.session_factory = session_factory
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)

    # Missing run
    scheduler._update_run_ci_metadata("non-existent-run-id", "passed", [])

    with session_factory() as session:
        t = Task(session_id=conv.id, task_text="Task text")
        session.add(t)
        session.flush()

        run = WorkerRun(
            task_id=t.id,
            session_id=conv.id,
            worker_type="codex",
            started_at=datetime.now(UTC),
            status=WorkerRunStatus.SUCCESS,
            delivery_metadata=None,
        )
        session.add(run)
        session.commit()
        run_no_meta_id = run.id

    # Run with no delivery_metadata
    scheduler._update_run_ci_metadata(run_no_meta_id, "passed", [])

    with session_factory() as session:
        t = Task(session_id=conv.id, task_text="Task text")
        session.add(t)
        session.flush()
        run = WorkerRun(
            task_id=t.id,
            session_id=conv.id,
            worker_type="codex",
            started_at=datetime.now(UTC),
            status=WorkerRunStatus.SUCCESS,
            delivery_metadata={"ci_status": None},
        )
        session.add(run)
        session.commit()
        run_id = run.id

    scheduler._update_run_ci_metadata(run_id, "failed", [{"name": "lint"}])

    with session_factory() as session:
        db_run = session.get(WorkerRun, run_id)
        assert db_run.delivery_metadata["ci_status"] == "failed"
        assert db_run.delivery_metadata["ci_failed_jobs"] == ["lint"]


def test_submit_repair_task():
    task_service = MagicMock()
    outcome = MagicMock()
    outcome.duplicate = False
    outcome.task_snapshot.task_id = "repaired-t1"
    task_service.create_task_outcome.return_value = outcome

    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)

    with patch.object(scheduler, "_fetch_logs", return_value="Log data failure"):
        scheduler._submit_repair_task(
            task_id="t1",
            repo_url="https://github.com/org/repo",
            repo_spec="org/repo",
            branch_name="feat-1",
            head_sha="sha123",
            check={"name": "test", "link": "http://link"},
            env={},
        )
        task_service.create_task_outcome.assert_called_once()


@pytest.mark.asyncio
async def test_parse_logs_with_llm_async_branches():
    task_service = MagicMock()
    config_none = SystemConfig(
        default_image="img",
        workspace_root="/tmp",
        ci_polling_enabled=True,
        ci_polling_llm_profile="none",
    )
    scheduler_none = CIPollingScheduler(task_service, config_none)
    assert await scheduler_none._parse_logs_with_llm_async("logs", "check") == "logs"

    config = SystemConfig(
        default_image="img",
        workspace_root="/tmp",
        ci_polling_enabled=True,
        ci_polling_llm_profile="default",
    )
    scheduler = CIPollingScheduler(task_service, config)

    # Worker facade is None
    task_service.worker = None
    assert await scheduler._parse_logs_with_llm_async("logs", "check") == "logs"

    # Worker error
    worker = MagicMock()
    worker.run = AsyncMock(side_effect=RuntimeError("Worker error"))
    task_service.worker = worker
    assert await scheduler._parse_logs_with_llm_async("logs", "check") == "logs"


def test_fetch_logs():
    task_service = MagicMock()
    config = SystemConfig(
        default_image="img",
        workspace_root="/tmp",
        ci_polling_enabled=True,
        ci_polling_log_limit_bytes=100,
    )
    scheduler = CIPollingScheduler(task_service, config)
    with patch("apps.api.ci_polling.fetch_failed_job_logs_rest", return_value="A" * 100) as fetch:
        logs = scheduler._fetch_logs(
            "org/repo", "sha123", {"link": "/job/999"}, {"GH_TOKEN": "token"}
        )
    assert len(logs) == 100
    fetch.assert_called_once_with("org/repo", "sha123", {"link": "/job/999"}, "token", 100)


def test_ci_polling_start_already_running(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    scheduler._running = True
    scheduler.start()
    assert scheduler._running is True


def test_ci_polling_start_no_gh_cli(monkeypatch):
    task_service = MagicMock()
    task_service.session_factory = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    async def run_test():
        scheduler.start()
        assert scheduler._running is True
        await scheduler.stop()

    asyncio.run(run_test())


def test_get_pending_runs_none_session_factory():
    task_service = MagicMock()
    task_service.session_factory = None
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    assert scheduler._get_pending_runs() == []
    scheduler.tick()  # early return when ci_polling_enabled is false or no pending runs


def test_poll_run_missing_gh_token(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    run_info = {
        "run_id": "r1",
        "task_id": "t1",
        "repo_url": "https://github.com/org/repo",
        "secrets": {},
        "delivery_metadata": {
            "branch_name": "main",
            "head_sha": "sha123",
        },
    }
    scheduler._poll_run(run_info)


def test_ci_and_review_polling_use_broker_only_github_reference(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    task_service = MagicMock()
    task_service.session_factory = MagicMock()
    scheduler = CIPollingScheduler(
        task_service,
        SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True),
    )
    from sandbox.secrets import EphemeralSecretRecord, SecretExposurePolicy, SecretScope

    record = EphemeralSecretRecord(
        handle_id="ephem_token",
        task_id="task-1",
        value="broker-token",
        required_scope=SecretScope.GIT_PUSH,
        exposure_policy=SecretExposurePolicy.BROKER_ONLY,
    )
    store = MagicMock()
    store.get_record.return_value = record
    run_info = {
        "run_id": "run-1",
        "task_id": "task-1",
        "repo_url": "https://github.com/org/repo",
        "secret_refs": [{"name": "ephem_token"}],
        "secrets": {},
        "delivery_metadata": {"branch_name": "feature", "head_sha": "sha", "pr_number": 7},
    }
    with (
        patch(
            "sandbox.ephemeral_store_postgres.SessionFactoryEphemeralSecretStore",
            return_value=store,
        ),
        patch.object(scheduler, "_get_pr_checks", return_value=[]) as checks,
        patch.object(scheduler, "_update_run_ci_metadata"),
        patch("apps.api.ci_polling.fetch_pr_state_rest", return_value=(None, False)),
        patch("apps.api.ci_polling.fetch_repo_owner", return_value="owner"),
        patch("apps.api.ci_polling.poll_review_comments") as review,
        patch("apps.api.ci_polling.process_review_comment_replies"),
    ):
        scheduler._poll_ci_run(run_info)
        scheduler._poll_review_comments_for_run(run_info, owner_cache={})

    assert checks.call_args.args[3]["GH_TOKEN"] == "broker-token"
    assert review.call_args.args[5] == "broker-token"
    assert store.get_record.call_count == 2


def test_ci_and_review_polling_forward_configured_secret_registry(monkeypatch):
    from sandbox.secrets import (
        EphemeralSecretRecord,
        RegisteredSecretDefinition,
        SecretExposurePolicy,
        SecretRegistry,
        SecretScope,
        SecretSource,
    )

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    task_service = MagicMock()
    task_service.session_factory = MagicMock()
    task_service.secret_registry = SecretRegistry(
        [
            RegisteredSecretDefinition(
                name="custom_repo_pat",
                source=SecretSource.SECRET_STORE,
                source_key="CUSTOM_REPO_PAT_KEY",
                required_scope=SecretScope.GIT_PUSH,
                exposure_policy=SecretExposurePolicy.BROKER_ONLY,
            )
        ]
    )
    scheduler = CIPollingScheduler(
        task_service,
        SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True),
    )

    record = EphemeralSecretRecord(
        handle_id="CUSTOM_REPO_PAT_KEY",
        task_id="task-1",
        value="registry-source-key-token",
        required_scope=SecretScope.GIT_PUSH,
        exposure_policy=SecretExposurePolicy.BROKER_ONLY,
    )
    store = MagicMock()
    store.get_record.side_effect = lambda key, *, task_id=None: (
        record if key == "CUSTOM_REPO_PAT_KEY" and task_id == "task-1" else None
    )
    run_info = {
        "run_id": "run-1",
        "task_id": "task-1",
        "repo_url": "https://github.com/org/repo",
        "secret_refs": [{"name": "custom_repo_pat"}],
        "secrets": {},
        "delivery_metadata": {"branch_name": "feature", "head_sha": "sha", "pr_number": 7},
    }
    with (
        patch(
            "sandbox.ephemeral_store_postgres.SessionFactoryEphemeralSecretStore",
            return_value=store,
        ),
        patch.object(scheduler, "_get_pr_checks", return_value=[]) as checks,
        patch.object(scheduler, "_update_run_ci_metadata"),
        patch("apps.api.ci_polling.fetch_pr_state_rest", return_value=(None, False)),
        patch("apps.api.ci_polling.fetch_repo_owner", return_value="owner"),
        patch("apps.api.ci_polling.poll_review_comments") as review,
        patch("apps.api.ci_polling.process_review_comment_replies"),
    ):
        scheduler._poll_ci_run(run_info)
        scheduler._poll_review_comments_for_run(run_info, owner_cache={})

    assert checks.call_args.args[3]["GH_TOKEN"] == "registry-source-key-token"
    assert review.call_args.args[5] == "registry-source-key-token"
    assert [c.args[0] for c in store.get_record.call_args_list] == [
        "CUSTOM_REPO_PAT_KEY",
        "CUSTOM_REPO_PAT_KEY",
    ]


def test_poll_run_invalid_fields_or_repo_spec(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    monkeypatch.setenv("GH_TOKEN", "token")

    # Missing branch_name
    scheduler._poll_run(
        {
            "run_id": "r1",
            "task_id": "t1",
            "repo_url": "https://github.com/org/repo",
            "delivery_metadata": {},
        }
    )

    # Invalid repo url
    scheduler._poll_run(
        {
            "run_id": "r1",
            "task_id": "t1",
            "repo_url": "not-a-url",
            "delivery_metadata": {"branch_name": "b", "head_sha": "s"},
        }
    )


def test_poll_run_checks_failed_submits_repair(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    monkeypatch.setenv("GH_TOKEN", "token")

    failed_check = {
        "name": "test-check",
        "state": "FAILURE",
        "link": "https://github.com/org/repo/runs/1",
    }
    monkeypatch.setattr(
        scheduler,
        "_get_pr_checks",
        lambda b, r, rid, env: ["non-dict", failed_check],
    )
    monkeypatch.setattr(scheduler, "_update_run_ci_metadata", lambda rid, st, fc: None)
    monkeypatch.setattr(
        scheduler,
        "_submit_repair_task",
        lambda tid, url, spec, b, sha, c, env: None,
    )
    monkeypatch.setattr("orchestrator.github_reviews.poll_review_comments", lambda *args: None)
    monkeypatch.setattr(
        "orchestrator.github_reviews.process_review_comment_replies",
        lambda *args: None,
    )

    scheduler._poll_run(
        {
            "run_id": "r1",
            "task_id": "t1",
            "repo_url": "https://github.com/org/repo",
            "delivery_metadata": {"branch_name": "b1", "head_sha": "sha1"},
        }
    )


def test_fetch_logs_limit_zero_or_negative():
    task_service = MagicMock()
    config = SystemConfig(
        default_image="img",
        workspace_root="/tmp",
        ci_polling_enabled=True,
        ci_polling_log_limit_bytes=0,
    )
    scheduler = CIPollingScheduler(task_service, config)
    with patch("apps.api.ci_polling.fetch_failed_job_logs_rest", return_value="") as fetch:
        res = scheduler._fetch_logs("org/repo", "sha", {"link": "/runs/123"}, {"GH_TOKEN": "token"})
        assert res == ""
        assert fetch.call_args.args[-1] == 0


def test_submit_repair_task_no_running_event_loop(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    scheduler._loop_ref = None

    monkeypatch.setattr(
        scheduler,
        "_fetch_logs",
        lambda repo_spec, sha, check, env: "Log error output",
    )
    task_service.create_task_outcome.return_value = MagicMock(
        duplicate=False,
        task_snapshot=MagicMock(task_id="r100"),
    )

    scheduler._submit_repair_task(
        "t1",
        "https://github.com/org/repo",
        "org/repo",
        "main",
        "sha",
        {"name": "test-check"},
        {},
    )
    task_service.create_task_outcome.assert_called_once()


def test_poll_run_failed_check_parsing(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    monkeypatch.setenv("GH_TOKEN", "token")

    failed_check = {
        "name": "test-check",
        "state": "FAILURE",
        "link": "https://github.com/org/repo/runs/1",
    }
    monkeypatch.setattr(
        scheduler,
        "_get_pr_checks",
        lambda b, r, rid, env: [failed_check, {"state": "SUCCESS"}],
    )
    monkeypatch.setattr(scheduler, "_update_run_ci_metadata", lambda rid, st, fc: None)
    monkeypatch.setattr(
        scheduler,
        "_submit_repair_task",
        lambda tid, url, spec, b, sha, c, env: None,
    )
    monkeypatch.setattr(
        "orchestrator.github_reviews.poll_review_comments",
        lambda *args: None,
    )
    monkeypatch.setattr(
        "orchestrator.github_reviews.process_review_comment_replies",
        lambda *args: None,
    )

    scheduler._poll_run(
        {
            "run_id": "r1",
            "task_id": "t1",
            "repo_url": "https://github.com/org/repo",
            "delivery_metadata": {"branch_name": "b1", "head_sha": "sha1"},
        }
    )


def test_submit_repair_task_with_llm_parsing_async(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)

    async def run_test():
        scheduler._loop_ref = asyncio.get_running_loop()
        monkeypatch.setattr(
            scheduler,
            "_fetch_logs",
            lambda repo_spec, sha, check, env: "Error logs output",
        )
        monkeypatch.setattr(
            scheduler,
            "_parse_logs_with_llm_async",
            AsyncMock(return_value="Parsed summary"),
        )

        task_service.create_task_outcome.return_value = MagicMock(
            duplicate=False,
            task_snapshot=MagicMock(task_id="child_1"),
        )


def test_get_pr_checks_no_pull_requests(monkeypatch):
    task_service = MagicMock()
    config = SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True)
    scheduler = CIPollingScheduler(task_service, config)
    monkeypatch.setattr(scheduler, "_update_run_ci_metadata", MagicMock())

    with (
        patch("apps.api.ci_polling.fetch_pr_checks_rest", return_value=(None, True)),
        patch("apps.api.ci_polling.fetch_pr_state_rest", return_value=(None, True)),
    ):
        res = scheduler._get_pr_checks("main", "org/repo", "run1", {"GH_TOKEN": "token"})
        assert res is None
        scheduler._update_run_ci_metadata.assert_called_once_with("run1", "not_found", [])


def test_fetch_logs_fallback_workflow():
    task_service = MagicMock()
    config = SystemConfig(
        default_image="img",
        workspace_root="/tmp",
        ci_polling_enabled=True,
        ci_polling_log_limit_bytes=50,
    )
    scheduler = CIPollingScheduler(task_service, config)

    with patch("apps.api.ci_polling.fetch_failed_job_logs_rest", return_value="A" * 50):
        logs = scheduler._fetch_logs("org/repo", "sha123", {"name": "test"}, {"GH_TOKEN": "token"})
        assert len(logs) == 50


def _seed_pr_runs(session_factory, conv, metadatas):
    with session_factory() as session:
        t = Task(session_id=conv.id, task_text="Task text", repo_url="https://github.com/org/repo")
        session.add(t)
        session.flush()
        run_ids = []
        for meta in metadatas:
            run = WorkerRun(
                task_id=t.id,
                session_id=conv.id,
                worker_type="codex",
                started_at=datetime.now(UTC) - timedelta(hours=1),
                status=WorkerRunStatus.SUCCESS,
                delivery_metadata=meta,
            )
            session.add(run)
            session.flush()
            run_ids.append(run.id)
        session.commit()
    scheduler = CIPollingScheduler(
        MagicMock(session_factory=session_factory),
        SystemConfig(default_image="img", workspace_root="/tmp", ci_polling_enabled=True),
    )
    run_info = {
        "run_id": run_ids[0],
        "task_id": t.id,
        "repo_url": "https://github.com/org/repo",
        "delivery_metadata": dict(metadatas[0]),
    }
    return scheduler, run_ids[0], run_info


def test_get_runs_excludes_merged_and_closed_prs(session_factory, sample_user_and_session):
    _user, conv = sample_user_and_session
    states = (("feat-open", "open"), ("feat-merged", "merged"), ("feat-closed", "closed"))
    metas = [{"delivery_mode": "draft_pr", "branch_name": b, "pr_state": s} for b, s in states]
    scheduler, _run_id, _info = _seed_pr_runs(session_factory, conv, metas)
    pending = [r["delivery_metadata"]["branch_name"] for r in scheduler._get_pending_runs()]
    reviews = [r["delivery_metadata"]["branch_name"] for r in scheduler._get_review_comment_runs()]
    assert pending == ["feat-open"]
    assert reviews == ["feat-open"]


def test_poll_ci_run_persists_merged_pr_state_instead_of_not_found(
    session_factory, sample_user_and_session, monkeypatch
):
    _user, conv = sample_user_and_session
    meta = {
        "delivery_mode": "draft_pr",
        "branch_name": "feat-merged",
        "head_sha": "sha1",
        "pr_number": 12,
        "ci_status": None,
    }
    scheduler, run_id, run_info = _seed_pr_runs(session_factory, conv, [meta])
    monkeypatch.setenv("GH_TOKEN", "token")
    merged = ({"pr_state": "merged", "pr_draft": False, "pr_number": 12, "head_sha": "sha1"}, False)
    with (
        patch("apps.api.ci_polling.fetch_pr_checks_rest", return_value=(None, True)),
        patch("apps.api.ci_polling.fetch_pr_state_rest", return_value=merged) as fetch_state,
    ):
        scheduler._poll_ci_run(run_info)
    fetch_state.assert_called_once_with(
        "org/repo", "token", pr_number=12, branch_name="feat-merged"
    )
    with session_factory() as session:
        db_meta = session.get(WorkerRun, run_id).delivery_metadata
        assert db_meta["pr_state"] == "merged"
        assert db_meta["pr_draft"] is False
        assert db_meta["ci_status"] is None
        assert db_meta.get("ci_last_checked_at") is not None


def test_poll_review_comments_skips_merged_pr_and_persists_pr_state(
    session_factory, sample_user_and_session, monkeypatch
):
    _user, conv = sample_user_and_session
    meta = {
        "delivery_mode": "draft_pr",
        "branch_name": "feat-done",
        "head_sha": "sha2",
        "pr_number": 99,
        "ci_status": "passed",
    }
    scheduler, run_id, run_info = _seed_pr_runs(session_factory, conv, [meta])
    monkeypatch.setenv("GH_TOKEN", "token")
    merged = ({"pr_state": "merged", "pr_draft": False, "pr_number": 99, "head_sha": "sha2"}, False)
    with (
        patch("apps.api.ci_polling.fetch_pr_state_rest", return_value=merged),
        patch("apps.api.ci_polling.poll_review_comments") as poll_reviews,
        patch("apps.api.ci_polling.process_review_comment_replies") as process_replies,
    ):
        scheduler._poll_review_comments_for_run(run_info, owner_cache={})
    poll_reviews.assert_not_called()
    process_replies.assert_not_called()
    assert run_info["delivery_metadata"]["pr_state"] == "merged"
    with session_factory() as session:
        db_meta = session.get(WorkerRun, run_id).delivery_metadata
        assert db_meta["pr_state"] == "merged"
        assert db_meta["pr_draft"] is False
