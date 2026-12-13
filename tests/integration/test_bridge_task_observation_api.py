"""Integration tests for M32-2 safe bridge task observation routes and repositories."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.auth import ApiAuthConfig
from apps.api.bridge_observation import BridgeTaskNotFoundError, get_safe_task, list_safe_tasks
from apps.api.client_tokens import ClientPrincipal, mint_client_token
from apps.api.config import SystemConfig
from apps.api.dependencies import get_system_config
from apps.api.main import create_app
from db.base import Base, generate_uuid
from db.enums import (
    ArtifactType,
    ExecutionPlanNodeStatus,
    HumanInteractionStatus,
    HumanInteractionType,
    TaskStatus,
    TimelineEventType,
    WorkerRunStatus,
    WorkerType,
)
from db.models import (
    Artifact,
    ExecutionPlan,
    ExecutionPlanNode,
    HumanInteraction,
    Task,
    TaskTimelineEvent,
    WorkerRun,
)
from orchestrator.execution import TaskExecutionService
from repositories import (
    BridgeTaskObservationRepository,
    SessionRepository,
    UserRepository,
    create_engine_from_url,
    create_session_factory,
    session_scope,
)
from tests.integration.task_endpoints_support import DEFAULT_SHARED_SECRET, StaticWorker
from workers import WorkerResult

_SENTINEL_LOG = "RAW_COMMAND_LOG_SHOULD_NEVER_APPEAR"
_SENTINEL_DIFF = "diff --git a/secret.py b/secret.py\n+SECRET_KEY='xyz'"
_SENTINEL_INTERACTION = "SENSITIVE_INTERACTION_PAYLOAD_DO_NOT_LEAK"
_SENTINEL_TRACE = "https://phoenix.internal.local/trace/999"
_SENTINEL_WORKSPACE = "/var/lib/code-agent/workspaces/ws-secret-42"
_SENTINEL_ARTIFACT = "/var/lib/code-agent/artifacts/patch-secret.diff"
_SENTINEL_PRIVATE = "ultra_private_user_secret"
_SENTINEL_TASK_PROMPT = "RAW_USER_TASK_TEXT_PROMPT"
_FORBIDDEN_OUTPUT_SNIPPETS = (
    _SENTINEL_LOG,
    _SENTINEL_DIFF,
    _SENTINEL_INTERACTION,
    _SENTINEL_TRACE,
    _SENTINEL_WORKSPACE,
    _SENTINEL_ARTIFACT,
    _SENTINEL_PRIVATE,
    _SENTINEL_TASK_PROMPT,
    "RESUME_SECRET_TOKEN_999",
    "catok_leak123.secret999",
    "catok_bad.secret9999",
)


def _seed_session_and_tokens(session_factory, system_config: SystemConfig) -> dict[str, str]:
    with session_scope(session_factory) as session:
        user = UserRepository(session).create(external_user_id="op-1", display_name="Operator")
        conv = SessionRepository(session).create(
            user_id=user.id,
            channel="http",
            external_thread_id="thr-bridge",
        )
        session_id = conv.id
    return {
        "session_id": session_id,
        "dummy_token": mint_client_token(
            session_factory,
            client_id="hermes-dummy",
            scopes=["tasks:read"],
            repo_keys=["dummy"],
            system_config=system_config,
        ).token,
        "submit_token": mint_client_token(
            session_factory,
            client_id="hermes-submit-only",
            scopes=["tasks:submit"],
            repo_keys=["dummy"],
            system_config=system_config,
        ).token,
        "multi_token": mint_client_token(
            session_factory,
            client_id="hermes-multi",
            scopes=["tasks:read"],
            repo_keys=["dummy", "other"],
            system_config=system_config,
        ).token,
    }


@pytest.fixture()
def bridge_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create an isolated SQLite DB, app, seeded session, and minted bridge tokens."""
    engine = create_engine_from_url(
        f"sqlite:///{tmp_path / 'bridge_tasks.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)
    monkeypatch.setenv(
        "CODE_AGENT_ALLOWED_REPOS",
        "dummy:https://github.com/org/dummy.git,other:https://github.com/org/other.git",
    )
    system_config = SystemConfig(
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
    app = create_app(
        task_service=TaskExecutionService(session_factory=session_factory, worker=worker),
        auth_config=ApiAuthConfig(
            shared_secret=DEFAULT_SHARED_SECRET,
            allowed_origins=["http://localhost:3000"],
        ),
    )
    seeded = _seed_session_and_tokens(session_factory, system_config)
    app.dependency_overrides[get_system_config] = lambda: system_config
    with TestClient(app) as client:
        yield {
            "client": client,
            "session_factory": session_factory,
            "system_config": system_config,
            **seeded,
        }


def _seed_sensitive_execution_records(
    session,
    *,
    task_id: str,
    created_at: datetime,
    finished_at: datetime,
) -> None:
    run = WorkerRun(
        id=generate_uuid(),
        task_id=task_id,
        worker_type=WorkerType.CODEX,
        workspace_id=_SENTINEL_WORKSPACE,
        started_at=created_at,
        finished_at=finished_at,
        status=WorkerRunStatus.FAILURE,
        summary=(
            f"Worker failed with catok_leak123.secret999 and <private>{_SENTINEL_PRIVATE}</private>"
        ),
        commands_run=[{"command": "cat .env", "stdout": _SENTINEL_LOG}],
        files_changed=["secret.py"],
        artifact_index=[{"name": "patch.diff", "uri": _SENTINEL_ARTIFACT}],
        verifier_outcome={
            "passed": False,
            "status": "failed",
            "failure_kind": "test_regression",
            "summary": "Unit tests failed with api_key=" + "sk-test-" + "secret1234567890",
        },
        delivery_metadata={"pr_url": "https://user:ghpass@github.com/org/dummy/pull/1"},
    )
    session.add(run)
    session.flush()
    session.add(
        Artifact(
            id=generate_uuid(),
            run_id=run.id,
            artifact_type=ArtifactType.DIFF,
            name="patch.diff",
            uri=_SENTINEL_ARTIFACT,
            artifact_metadata={"diff": _SENTINEL_DIFF},
        )
    )
    session.add(
        HumanInteraction(
            id=generate_uuid(),
            task_id=task_id,
            interaction_type=HumanInteractionType.PERMISSION,
            status=HumanInteractionStatus.PENDING,
            summary="Needs network approval",
            data={"internal_payload": _SENTINEL_INTERACTION},
            response_data={"operator_secret": _SENTINEL_INTERACTION},
        )
    )
    plan = ExecutionPlan(id=generate_uuid(), task_id=task_id)
    session.add(plan)
    session.flush()
    session.add(
        ExecutionPlanNode(
            id=generate_uuid(),
            plan_id=plan.id,
            node_id="node-1",
            sequence_number=0,
            status=ExecutionPlanNodeStatus.FAILED,
            goal="Run suite",
            failure_kind="timeout",
        )
    )
    session.add(
        TaskTimelineEvent(
            id=generate_uuid(),
            task_id=task_id,
            attempt_number=1,
            sequence_number=1,
            event_key="fail-1",
            event_type=TimelineEventType.TASK_FAILED,
            message="Tests failed",
            payload={"failure_kind": "test_regression"},
        )
    )


def _seed_task(
    session_factory,
    *,
    session_id: str,
    task_id: str,
    repo_url: str | None,
    status: TaskStatus,
    created_at: datetime,
    updated_at: datetime | None = None,
    last_error: str | None = None,
    with_sensitive_payloads: bool = False,
) -> None:
    constraints = (
        {
            "requires_approval": True,
            "approval": {
                "status": "pending",
                "approval_type": "destructive_change",
                "reason": f"Approve deploy <private>{_SENTINEL_PRIVATE}</private>",
                "resume_token": "RESUME_SECRET_TOKEN_999",
            },
        }
        if with_sensitive_payloads
        else None
    )
    with session_scope(session_factory) as session:
        session.add(
            Task(
                id=task_id,
                session_id=session_id,
                status=status,
                task_text=f"{_SENTINEL_TASK_PROMPT} <private>{_SENTINEL_PRIVATE}</private>",
                repo_url=repo_url,
                branch="feat/test",
                chosen_worker=WorkerType.CODEX,
                chosen_profile="default",
                attempt_count=1,
                last_error=last_error,
                constraints=constraints,
                trace_context={"trace_id": "trace-secret", "trace_url": _SENTINEL_TRACE}
                if with_sensitive_payloads
                else None,
                callback_url="https://internal.callback.local/hook?token=cb_secret"
                if with_sensitive_payloads
                else None,
                created_at=created_at,
                updated_at=updated_at or created_at,
            )
        )
        session.flush()
        if with_sensitive_payloads:
            _seed_sensitive_execution_records(
                session,
                task_id=task_id,
                created_at=created_at,
                finished_at=updated_at or created_at,
            )


def _assert_no_leaks(payload: object, *extra_forbidden: str) -> None:
    text = json.dumps(payload)
    for snippet in (*_FORBIDDEN_OUTPUT_SNIPPETS, *extra_forbidden):
        assert snippet not in text


def test_scoped_bridge_can_read_allowlisted_completion_details(bridge_env) -> None:
    sf = bridge_env["session_factory"]
    now = datetime(2026, 7, 1, 18, 0, tzinfo=UTC)
    task_id = "completion-summary"
    _seed_task(
        sf,
        session_id=bridge_env["session_id"],
        task_id=task_id,
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.COMPLETED,
        created_at=now,
    )
    url = "https://github.com/org/dummy/pull/42"
    with session_scope(sf) as session:
        session.add(
            WorkerRun(
                task_id=task_id,
                worker_type=WorkerType.CODEX,
                started_at=now,
                finished_at=now,
                status=WorkerRunStatus.SUCCESS,
                files_changed=["src/feature.py", _SENTINEL_WORKSPACE, "tests/test_feature.py"],
                delivery_metadata={"delivery_mode": "draft_pr", "pr_url": url, "pr_draft": True},
                verifier_outcome={"items": [{"label": "tests", "status": "passed"}]},
                artifact_index=[
                    {
                        "artifact_type": "independent_review_result",
                        "artifact_metadata": {
                            "independent_review_result": {
                                "outcome": "no_findings",
                                "summary": _SENTINEL_ARTIFACT,
                            }
                        },
                    }
                ],
            )
        )
    client: TestClient = bridge_env["client"]
    headers = {"Authorization": f"Bearer {bridge_env['dummy_token']}"}
    details = client.get(f"/bridge/tasks/{task_id}", headers=headers)
    listing = client.get("/bridge/tasks", headers=headers)
    assert details.status_code == listing.status_code == 200
    for payload in (details.json(), listing.json()["items"][0]):
        assert payload["pr_url"] == url
        assert payload["changed_files"] == ["src/feature.py", "tests/test_feature.py"]
        assert payload["test_verdict"] == "passed"
        assert payload["review_verdict"] == "no_findings"
        assert "changed_files" in payload["untrusted_fields"]
        _assert_no_leaks(payload)


def test_bridge_list_filters_authorized_repos_before_pagination(bridge_env) -> None:
    """Authorized repos filter BEFORE counts/pagination, excluding unsafe internal fields."""
    sf, sid = bridge_env["session_factory"], bridge_env["session_id"]
    _seed_task(
        sf,
        session_id=sid,
        task_id="dummy-old",
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.COMPLETED,
        created_at=datetime(2026, 7, 1, 18, 0, tzinfo=UTC),
    )
    _seed_task(
        sf,
        session_id=sid,
        task_id="dummy-new-failed",
        repo_url="https://github.com/org/dummy",
        status=TaskStatus.FAILED,
        created_at=datetime(2026, 7, 1, 21, 30, tzinfo=UTC),
        last_error=(
            f"Boom {'tok' + 'en='}{'catok_' + 'bad.secret9999'} "
            f"<private>{_SENTINEL_PRIVATE}</private>"
        ),
        with_sensitive_payloads=True,
    )
    _seed_task(
        sf,
        session_id=sid,
        task_id="other-secret-task",
        repo_url="https://github.com/org/other.git",
        status=TaskStatus.FAILED,
        created_at=datetime(2026, 7, 1, 22, 0, tzinfo=UTC),
    )
    _seed_task(
        sf,
        session_id=sid,
        task_id="repoless-task",
        repo_url=None,
        status=TaskStatus.FAILED,
        created_at=datetime(2026, 7, 1, 22, 15, tzinfo=UTC),
    )

    client: TestClient = bridge_env["client"]
    headers = {"Authorization": f"Bearer {bridge_env['dummy_token']}"}
    page1 = client.get("/bridge/tasks?limit=1&offset=0", headers=headers)
    assert page1.status_code == 200
    body1 = page1.json()
    assert body1["schema_version"] == "v1"
    assert body1["total"] == 2
    assert body1["has_more"] is True
    assert [item["task_id"] for item in body1["items"]] == ["dummy-new-failed"]
    assert body1["items"][0]["repo_key"] == "dummy"
    _assert_no_leaks(body1, "other-secret-task", "repoless-task")

    page2 = client.get("/bridge/tasks?limit=1&offset=1", headers=headers)
    assert page2.status_code == 200
    assert page2.json()["has_more"] is False
    assert [item["task_id"] for item in page2.json()["items"]] == ["dummy-old"]

    denied_other = client.get("/bridge/tasks?repo_key=other", headers=headers)
    denied_unknown = client.get("/bridge/tasks?repo_key=does-not-exist", headers=headers)
    assert denied_other.status_code == 403
    assert denied_unknown.status_code == 403
    assert denied_other.json()["detail"]["code"] == "insufficient_scope"
    assert denied_unknown.json()["detail"]["code"] == "insufficient_scope"

    explicit_repo = client.get("/bridge/tasks?repo_key=dummy", headers=headers)
    assert explicit_repo.status_code == 200
    assert explicit_repo.json()["total"] == 2
    assert explicit_repo.json()["applied_filters"]["repo_key"] == "dummy"


def test_bridge_get_task_404_indistinguishable_and_detail_sanitized(bridge_env) -> None:
    """Unknown, out-of-grant, and repo-less tasks return identical 404 responses."""
    sf, sid = bridge_env["session_factory"], bridge_env["session_id"]
    _seed_task(
        sf,
        session_id=sid,
        task_id="dummy-detail-fail",
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.FAILED,
        created_at=datetime(2026, 7, 1, 21, 30, tzinfo=UTC),
        last_error=f"Crash with secret=tok1234 <private>{_SENTINEL_PRIVATE}</private>",
        with_sensitive_payloads=True,
    )
    _seed_task(
        sf,
        session_id=sid,
        task_id="other-task-1",
        repo_url="https://github.com/org/other.git",
        status=TaskStatus.COMPLETED,
        created_at=datetime(2026, 7, 1, 21, 45, tzinfo=UTC),
    )
    _seed_task(
        sf,
        session_id=sid,
        task_id="no-repo-task",
        repo_url=None,
        status=TaskStatus.COMPLETED,
        created_at=datetime(2026, 7, 1, 21, 50, tzinfo=UTC),
    )

    client: TestClient = bridge_env["client"]
    dummy_headers = {"Authorization": f"Bearer {bridge_env['dummy_token']}"}
    submit_headers = {"Authorization": f"Bearer {bridge_env['submit_token']}"}

    r_missing = client.get("/bridge/tasks/never-existed", headers=dummy_headers)
    r_out_of_grant = client.get("/bridge/tasks/other-task-1", headers=dummy_headers)
    r_no_repo = client.get("/bridge/tasks/no-repo-task", headers=dummy_headers)

    assert r_missing.status_code == 404
    assert r_missing.json() == r_out_of_grant.json() == r_no_repo.json()
    assert r_missing.json() == {"detail": {"code": "task_not_found", "detail": "Task not found."}}

    assert client.get("/bridge/tasks/dummy-detail-fail", headers=submit_headers).status_code == 403
    assert client.get("/bridge/tasks", headers=submit_headers).status_code == 403
    ok_resp = client.get("/bridge/tasks/dummy-detail-fail", headers=dummy_headers)
    assert ok_resp.status_code == 200
    detail = ok_resp.json()
    assert detail["schema_version"] == "v1"
    assert detail["prose_trust"] == "untrusted_external"
    assert detail["repo_key"] == "dummy"
    assert detail["failure"]["failure_kind"] == "test_regression"
    assert detail["approval"]["required"] is True
    _assert_no_leaks(detail)


def test_bridge_timezone_today_filters(bridge_env) -> None:
    """'today' in Asia/Jerusalem separates 20:59Z from 21:00Z IDT cleanly."""
    sf, sid = bridge_env["session_factory"], bridge_env["session_id"]
    _seed_task(
        sf,
        session_id=sid,
        task_id="before-il-midnight",
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.FAILED,
        created_at=datetime(2026, 7, 1, 20, 59, tzinfo=UTC),
        last_error="Yesterday night failure",
    )
    _seed_task(
        sf,
        session_id=sid,
        task_id="after-il-midnight",
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.FAILED,
        created_at=datetime(2026, 7, 1, 21, 0, tzinfo=UTC),
        last_error="Today morning failure",
    )
    _seed_task(
        sf,
        session_id=sid,
        task_id="completed-today",
        repo_url="https://github.com/org/other.git",
        status=TaskStatus.COMPLETED,
        created_at=datetime(2026, 7, 2, 8, 0, tzinfo=UTC),
    )

    principal = ClientPrincipal(
        token_id="t1",
        client_id="hermes-multi",
        scopes=frozenset({"tasks:read"}),
        repo_keys=frozenset({"dummy", "other"}),
        expires_at=datetime(2099, 1, 1, tzinfo=UTC),
    )
    res = list_safe_tasks(
        sf,
        principal=principal,
        system_config=bridge_env["system_config"],
        statuses=[TaskStatus.FAILED],
        time_window="today",
        now=datetime(2026, 7, 2, 10, 0, tzinfo=UTC),
    )
    assert res.total == 1
    assert [item.task_id for item in res.items] == ["after-il-midnight"]
    assert res.applied_filters.timezone == "Asia/Jerusalem"
    assert res.applied_filters.created_after == datetime(2026, 7, 1, 21, 0, tzinfo=UTC)
    assert res.applied_filters.created_before == datetime(2026, 7, 2, 21, 0, tzinfo=UTC)

    client: TestClient = bridge_env["client"]
    multi_headers = {"Authorization": f"Bearer {bridge_env['multi_token']}"}
    http_res = client.get(
        "/bridge/tasks",
        params={
            "status": ["failed"],
            "created_after": "2026-07-02T00:00:00+03:00",
            "created_before": "2026-07-03T00:00:00+03:00",
        },
        headers=multi_headers,
    )
    assert http_res.status_code == 200
    assert [item["task_id"] for item in http_res.json()["items"]] == ["after-il-midnight"]


def test_bridge_http_validation_errors_and_today_endpoint(bridge_env) -> None:
    """Naive timestamps, conflicting filters, and out-of-range limits fail with 422."""
    client: TestClient = bridge_env["client"]
    multi_headers = {"Authorization": f"Bearer {bridge_env['multi_token']}"}
    assert (
        client.get(
            "/bridge/tasks",
            params={"created_after": "2026-07-02T00:00:00"},
            headers=multi_headers,
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/bridge/tasks",
            params={"time_window": "today", "created_after": "2026-07-02T00:00:00Z"},
            headers=multi_headers,
        ).status_code
        == 422
    )
    assert client.get("/bridge/tasks?limit=101", headers=multi_headers).status_code == 422
    assert client.get("/bridge/tasks?time_window=today", headers=multi_headers).status_code == 200


def test_bridge_repository_edge_cases_and_updated_filters(bridge_env) -> None:
    """Repository/service edge cases cover empty grants, updated_at filters, and dedup."""
    sf, sid = bridge_env["session_factory"], bridge_env["session_id"]
    _seed_task(
        sf,
        session_id=sid,
        task_id="updated-task",
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.FAILED,
        created_at=datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
        updated_at=datetime(2026, 7, 2, 12, 0, tzinfo=UTC),
        last_error="Failed on update",
    )
    with session_scope(sf) as session:
        session.add(
            HumanInteraction(
                id=generate_uuid(),
                task_id="updated-task",
                interaction_type=HumanInteractionType.CLARIFICATION,
                status=HumanInteractionStatus.PENDING,
                summary="Clarify branch target",
            )
        )
        repo = BridgeTaskObservationRepository(session)
        assert repo.list_authorized_tasks(authorized_repo_urls=[]) == ([], 0)
        assert repo.get_authorized_task(" ", authorized_repo_urls=["x"]) is None

    empty_principal = ClientPrincipal(
        token_id="t-empty",
        client_id="hermes-empty",
        scopes=frozenset({"tasks:read"}),
        repo_keys=frozenset({"missing-repo"}),
        expires_at=datetime(2099, 1, 1, tzinfo=UTC),
    )
    cfg = bridge_env["system_config"]
    empty_res = list_safe_tasks(sf, principal=empty_principal, system_config=cfg)
    assert empty_res.total == 0
    assert empty_res.items == []
    with pytest.raises(BridgeTaskNotFoundError):
        get_safe_task(sf, task_id="updated-task", principal=empty_principal, system_config=cfg)

    client: TestClient = bridge_env["client"]
    multi_headers = {"Authorization": f"Bearer {bridge_env['multi_token']}"}
    upd = client.get(
        "/bridge/tasks",
        params={"updated_after": "2026-07-02T11:00:00Z", "updated_before": "2026-07-02T13:00:00Z"},
        headers=multi_headers,
    )
    assert upd.status_code == 200
    assert [item["task_id"] for item in upd.json()["items"]] == ["updated-task"]
    with pytest.raises(ValueError, match="limit must be between"):
        list_safe_tasks(sf, principal=empty_principal, system_config=cfg, limit=0)
    with pytest.raises(ValueError, match="offset must be greater"):
        list_safe_tasks(sf, principal=empty_principal, system_config=cfg, offset=-1)


def _seed_retried_attempts(session_factory, session_id: str) -> None:
    _seed_task(
        session_factory,
        session_id=session_id,
        task_id="retried-completed",
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.COMPLETED,
        created_at=datetime(2026, 7, 1, 10, 0, tzinfo=UTC),
        updated_at=datetime(2026, 7, 1, 10, 30, tzinfo=UTC),
    )
    _seed_task(
        session_factory,
        session_id=session_id,
        task_id="retried-running",
        repo_url="https://github.com/org/dummy.git",
        status=TaskStatus.IN_PROGRESS,
        created_at=datetime(2026, 7, 1, 11, 0, tzinfo=UTC),
        updated_at=datetime(2026, 7, 1, 11, 10, tzinfo=UTC),
    )
    with session_scope(session_factory) as session:
        done_task = session.get(Task, "retried-completed")
        run_task = session.get(Task, "retried-running")
        assert done_task is not None and run_task is not None
        done_task.attempt_count = 2
        run_task.attempt_count = 2
        session.add_all(
            [
                WorkerRun(
                    id=generate_uuid(),
                    task_id="retried-completed",
                    worker_type=WorkerType.CODEX,
                    started_at=datetime(2026, 7, 1, 10, 5, tzinfo=UTC),
                    finished_at=datetime(2026, 7, 1, 10, 10, tzinfo=UTC),
                    status=WorkerRunStatus.FAILURE,
                    summary="Attempt 1 timed out",
                    verifier_outcome={"passed": False, "failure_kind": "timeout"},
                ),
                WorkerRun(
                    id=generate_uuid(),
                    task_id="retried-completed",
                    worker_type=WorkerType.CODEX,
                    started_at=datetime(2026, 7, 1, 10, 20, tzinfo=UTC),
                    finished_at=datetime(2026, 7, 1, 10, 25, tzinfo=UTC),
                    status=WorkerRunStatus.SUCCESS,
                    summary="Retry succeeded cleanly",
                    verifier_outcome={"passed": True, "summary": "Retry passed"},
                ),
                TaskTimelineEvent(
                    id=generate_uuid(),
                    task_id="retried-completed",
                    attempt_number=1,
                    sequence_number=1,
                    event_key="done-fail-1",
                    event_type=TimelineEventType.TASK_FAILED,
                    message="Attempt 1 timed out",
                    payload={"failure_kind": "timeout"},
                ),
                TaskTimelineEvent(
                    id=generate_uuid(),
                    task_id="retried-running",
                    attempt_number=1,
                    sequence_number=1,
                    event_key="run-fail-1",
                    event_type=TimelineEventType.TASK_FAILED,
                    message="Attempt 1 failed",
                    payload={"failure_kind": "timeout", "next_action_hint": "stale_hint"},
                ),
            ]
        )


def test_bridge_retried_task_omits_stale_attempt_failures(bridge_env) -> None:
    """Retried-then-completed or active next-attempt tasks never leak earlier attempt failures."""
    _seed_retried_attempts(bridge_env["session_factory"], bridge_env["session_id"])
    client: TestClient = bridge_env["client"]
    headers = {"Authorization": f"Bearer {bridge_env['dummy_token']}"}
    done_resp = client.get("/bridge/tasks/retried-completed", headers=headers)
    assert done_resp.status_code == 200
    done_body = done_resp.json()
    assert done_body["status"] == "completed"
    assert done_body["worker"]["latest_run_status"] == "success"
    assert done_body["result_summary"] == "Retry succeeded cleanly"
    assert done_body["failure"] is None

    run_resp = client.get("/bridge/tasks/retried-running", headers=headers)
    assert run_resp.status_code == 200
    assert run_resp.json()["failure"] is None
