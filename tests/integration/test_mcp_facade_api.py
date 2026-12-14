"""Integration tests for M32-4 /mcp facade using the official MCP SDK client."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from sqlalchemy import func, select

from apps.api.auth import (
    API_SHARED_SECRET_HEADER,
    DASHBOARD_COOKIE_NAME,
    ApiAuthConfig,
    create_dashboard_token,
)
from apps.api.client_tokens import mint_client_token, revoke_client_token, rotate_client_token
from apps.api.config import SystemConfig
from apps.api.dependencies import get_system_config
from apps.api.main import create_app
from db.base import Base, generate_uuid
from db.client_token_models import ScopedClientToken
from db.enums import TaskStatus, WorkerRunStatus, WorkerType
from db.models import InboundDelivery, Task, TemporalCommand, WorkerRun
from orchestrator.execution import TaskExecutionService, TemporalUnavailableError
from orchestrator.nodes.delivery import _delivery_completed_response, _ensure_state
from repositories import (
    SessionRepository,
    TaskRepository,
    UserRepository,
    create_engine_from_url,
    create_session_factory,
    session_scope,
)
from tests.integration.task_endpoints_support import (
    DEFAULT_SHARED_SECRET,
    _default_worker,
    _run_one_temporal_task,
)

_SENTINEL_LOG = "RAW_MCP_COMMAND_LOG_SECRET"
_SENTINEL_PRIVATE = "mcp_private_secret_note"
_SENTINEL_WORKSPACE = "/var/lib/code-agent/workspaces/mcp-ws-9"


def _build_mcp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = create_engine_from_url(
        f"sqlite:///{tmp_path / 'mcp_facade.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sf = create_session_factory(engine)
    monkeypatch.setenv(
        "CODE_AGENT_ALLOWED_REPOS",
        "dummy:https://github.com/org/dummy.git,other:https://github.com/org/other.git",
    )
    cfg = SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={
            "dummy": "https://github.com/org/dummy.git",
            "other": "https://github.com/org/other.git",
        },
    )
    service = TaskExecutionService(session_factory=sf, worker=_default_worker())
    app = create_app(
        task_service=service,
        auth_config=ApiAuthConfig(
            shared_secret=DEFAULT_SHARED_SECRET,
            allowed_origins=["http://localhost:3000"],
        ),
    )
    app.dependency_overrides[get_system_config] = lambda: cfg
    tokens = {
        "read": mint_client_token(
            sf,
            client_id="hermes-ro",
            scopes=["tasks:read"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
        "submit": mint_client_token(
            sf,
            client_id="hermes-submit",
            scopes=["tasks:submit"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
        "cancel": mint_client_token(
            sf,
            client_id="hermes-cancel",
            scopes=["tasks:cancel"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
        "full_a": mint_client_token(
            sf,
            client_id="hermes-a",
            scopes=["tasks:read", "tasks:submit", "tasks:cancel"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
        "full_b": mint_client_token(
            sf,
            client_id="hermes-b",
            scopes=["tasks:read", "tasks:submit", "tasks:cancel"],
            repo_keys=["dummy"],
            system_config=cfg,
        ),
    }
    return app, sf, cfg, service, tokens


@asynccontextmanager
async def _open_mcp_session(app, token: str):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://127.0.0.1:8000",
        headers={"Authorization": f"Bearer {token}"},
    ) as http_client:
        async with streamable_http_client(
            "http://127.0.0.1:8000/mcp",
            http_client=http_client,
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_result = await session.initialize()
                yield session, init_result


def _mcp_rpc_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }


def _mcp_rpc_payload(method: str, params: dict | None = None, req_id: int = 1) -> dict:
    payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return payload


@pytest.mark.asyncio
async def test_mcp_real_sdk_handshake_capabilities_and_disabled_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real MCP SDK handshake exposes tools only and uses stateless JSON responses."""
    app, _, _, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    async with app.router.lifespan_context(app):
        async with _open_mcp_session(app, tokens["read"].token) as (session, init_res):
            assert init_res.server_info.name == "code-agent-bridge"
            assert init_res.capabilities.tools is not None
            assert init_res.capabilities.prompts is None
            assert init_res.capabilities.resources is None
            assert init_res.capabilities.logging is None
            assert init_res.capabilities.completions is None
            await session.send_ping()

            with pytest.raises(MCPError):
                await session.list_resources()
            with pytest.raises(MCPError):
                await session.list_prompts()

        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as raw_client:
            init_http = await raw_client.post(
                "/mcp",
                headers=_mcp_rpc_headers(tokens["read"].token),
                json=_mcp_rpc_payload(
                    "initialize",
                    {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "hermes-test", "version": "0.22.5"},
                    },
                ),
            )
            assert init_http.status_code == 200
            assert init_http.headers["content-type"].startswith("application/json")
            assert "mcp-session-id" not in init_http.headers


@pytest.mark.asyncio
async def test_mcp_tools_list_scope_filtering_and_hermes_annotations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tools/list filters by token scopes and marks readOnlyHint accurately for Hermes v0.22.5."""
    app, _, _, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    expected_by_key = {
        "read": (
            ["list_tasks", "get_task", "list_proposals"],
            {"list_tasks": True, "get_task": True, "list_proposals": True},
        ),
        "submit": (
            ["submit_task", "replay_task", "accept_proposal", "reject_proposal"],
            {
                "submit_task": False,
                "replay_task": False,
                "accept_proposal": False,
                "reject_proposal": False,
            },
        ),
        "cancel": (["cancel_task"], {"cancel_task": False}),
        "full_a": (
            [
                "list_tasks",
                "get_task",
                "submit_task",
                "cancel_task",
                "replay_task",
                "list_proposals",
                "accept_proposal",
                "reject_proposal",
            ],
            {
                "list_tasks": True,
                "get_task": True,
                "submit_task": False,
                "cancel_task": False,
                "replay_task": False,
                "list_proposals": True,
                "accept_proposal": False,
                "reject_proposal": False,
            },
        ),
    }
    async with app.router.lifespan_context(app):
        for key, (expected_names, expected_ro) in expected_by_key.items():
            async with _open_mcp_session(app, tokens[key].token) as (session, _):
                listed = await session.list_tools()
                names = [tool.name for tool in listed.tools]
                assert names == expected_names
                assert "file_editor" not in names and "shell" not in names
                for tool in listed.tools:
                    assert tool.annotations is not None
                    assert tool.annotations.read_only_hint is expected_ro[tool.name]
                    if tool.name in {"cancel_task", "reject_proposal"}:
                        assert tool.annotations.destructive_hint is True


@pytest.mark.asyncio
async def test_mcp_discovery_is_not_grant_and_scope_changes_reauthorize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Discovery grants nothing; scope narrowing in DB blocks subsequent tools/call cleanly."""
    app, sf, _, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    full_token = tokens["full_a"]
    async with app.router.lifespan_context(app):
        async with _open_mcp_session(app, full_token.token) as (session, _):
            assert len((await session.list_tools()).tools) == 8

            with session_scope(sf) as db_session:
                row = db_session.get(ScopedClientToken, full_token.metadata.token_id)
                assert row is not None
                row.scopes = ["tasks:read"]

            narrowed = await session.list_tools()
            assert [tool.name for tool in narrowed.tools] == [
                "list_tasks",
                "get_task",
                "list_proposals",
            ]

            denied_submit = await session.call_tool(
                "submit_task",
                {"repo_key": "dummy", "task_text": "Try submit", "idempotency_key": "scope-1"},
            )
            assert denied_submit.is_error is True
            assert denied_submit.structured_content["code"] == "insufficient_scope"

            denied_cancel = await session.call_tool("cancel_task", {"task_id": "any-id"})
            assert denied_cancel.is_error is True
            assert denied_cancel.structured_content["code"] == "insufficient_scope"

        async with _open_mcp_session(app, tokens["read"].token) as (ro_session, _):
            ro_submit = await ro_session.call_tool(
                "submit_task",
                {"repo_key": "dummy", "task_text": "Bypass", "idempotency_key": "ro-1"},
            )
            assert ro_submit.is_error is True
            assert ro_submit.structured_content["code"] == "insufficient_scope"

            unknown = await ro_session.call_tool("file_editor", {"path": "/etc/passwd"})
            assert unknown.is_error is True
            assert unknown.structured_content["code"] == "unsupported_tool"

    with session_scope(sf) as db_session:
        assert db_session.scalar(select(func.count(Task.id))) == 0
        assert db_session.scalar(select(func.count(InboundDelivery.id))) == 0
        assert db_session.scalar(select(func.count(TemporalCommand.id))) == 0


def test_mcp_http_auth_rejects_missing_operator_and_forbidden_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HTTP /mcp requires valid bridge bearer tokens (401) and rejects zero-scope tokens (403)."""
    app, sf, _, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    init_body = _mcp_rpc_payload(
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "hermes", "version": "0.22.5"},
        },
    )
    list_body = _mcp_rpc_payload("tools/list", req_id=2)

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.post("/mcp", json=init_body).status_code == 401
        bad_auth = client.post("/mcp", json=init_body, headers={"Authorization": "Basic abc"})
        assert bad_auth.status_code == 401
        assert bad_auth.json()["detail"]["code"] == "invalid_token"
        assert 'error="invalid_token"' in bad_auth.headers["www-authenticate"]

        op_secret = client.post(
            "/mcp",
            json=init_body,
            headers={API_SHARED_SECRET_HEADER: DEFAULT_SHARED_SECRET},
        )
        assert op_secret.status_code == 401

        client.cookies.set(DASHBOARD_COOKIE_NAME, create_dashboard_token(DEFAULT_SHARED_SECRET))
        assert client.post("/mcp", json=init_body).status_code == 401
        client.cookies.clear()

        assert (
            client.get(
                "/tasks", headers={"Authorization": f"Bearer {tokens['full_a'].token}"}
            ).status_code
            == 403
        )

        with session_scope(sf) as db_session:
            row = db_session.get(ScopedClientToken, tokens["read"].metadata.token_id)
            assert row is not None
            row.scopes = ["schedules:read"]
        forbidden = client.post(
            "/mcp", json=list_body, headers=_mcp_rpc_headers(tokens["read"].token)
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["detail"]["code"] == "insufficient_scope"
        assert 'error="insufficient_scope"' in forbidden.headers["www-authenticate"]


def test_mcp_http_auth_enforces_revocation_expiry_and_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revoked, expired, and rotated-away tokens immediately fail with 401 invalid_token."""
    app, sf, cfg, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    list_body = _mcp_rpc_payload("tools/list", req_id=2)

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        read_tok = tokens["read"]
        assert (
            client.post(
                "/mcp", json=list_body, headers=_mcp_rpc_headers(read_tok.token)
            ).status_code
            == 200
        )
        revoke_client_token(sf, token_id=read_tok.metadata.token_id)
        revoked_res = client.post("/mcp", json=list_body, headers=_mcp_rpc_headers(read_tok.token))
        assert revoked_res.status_code == 401
        assert revoked_res.json()["detail"]["code"] == "invalid_token"

        with session_scope(sf) as db_session:
            row = db_session.get(ScopedClientToken, tokens["submit"].metadata.token_id)
            assert row is not None
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        expired_res = client.post(
            "/mcp", json=list_body, headers=_mcp_rpc_headers(tokens["submit"].token)
        )
        assert expired_res.status_code == 401

        rotated = rotate_client_token(
            sf, token_id=tokens["full_a"].metadata.token_id, system_config=cfg
        )
        assert (
            client.post(
                "/mcp", json=list_body, headers=_mcp_rpc_headers(tokens["full_a"].token)
            ).status_code
            == 401
        )
        assert (
            client.post("/mcp", json=list_body, headers=_mcp_rpc_headers(rotated.token)).status_code
            == 200
        )


def test_mcp_host_origin_checks_and_malformed_http_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Approved private/local Host/Origin headers pass; untrusted ones fail."""
    app, _, _, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    headers = _mcp_rpc_headers(tokens["read"].token)
    list_body = _mcp_rpc_payload("tools/list")

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        for host in (
            "127.0.0.1:8000",
            "localhost:8000",
            "[::1]:8000",
            "api:8000",
            "code-agent-api:8000",
        ):
            res = client.post("/mcp", json=list_body, headers={**headers, "Host": host})
            assert res.status_code == 200

        for bad_host in ("evil.example.com", "127.0.0.1:8000.evil.com"):
            res = client.post("/mcp", json=list_body, headers={**headers, "Host": bad_host})
            assert res.status_code == 421

        for ok_origin in ("http://localhost:3000", "http://api:8000"):
            res = client.post("/mcp", json=list_body, headers={**headers, "Origin": ok_origin})
            assert res.status_code == 200

        for bad_origin in ("https://evil.example.com", "null", "http://localhost:8000.evil.com"):
            res = client.post("/mcp", json=list_body, headers={**headers, "Origin": bad_origin})
            assert res.status_code == 403

        bad_json = client.post("/mcp", content=b"{not-json", headers=headers)
        assert bad_json.status_code == 400
        bad_ct = client.post(
            "/mcp",
            content=b"{}",
            headers={
                "Authorization": f"Bearer {tokens['read'].token}",
                "Content-Type": "text/plain",
            },
        )
        assert bad_ct.status_code == 400


def _seed_observation_tasks(sf) -> tuple[str, str]:
    now_utc = datetime.now(UTC)
    with session_scope(sf) as db_session:
        user = UserRepository(db_session).create(external_user_id="op", display_name="Operator")
        conv = SessionRepository(db_session).create(
            user_id=user.id, channel="http", external_thread_id="obs-thread"
        )
        dummy_task = TaskRepository(db_session).create(
            session_id=conv.id,
            task_text="Fix dummy test",
            repo_url="https://github.com/org/dummy.git",
        )
        dummy_task.status = TaskStatus.FAILED
        dummy_task.last_error = (
            f"Failure with <private>{_SENTINEL_PRIVATE}</private> "
            "and Bearer catok_tok1.secret999999"
        )
        dummy_task.created_at = now_utc
        dummy_task.updated_at = now_utc
        db_session.add(
            WorkerRun(
                id=generate_uuid(),
                task_id=dummy_task.id,
                worker_type=WorkerType.CODEX,
                workspace_id=_SENTINEL_WORKSPACE,
                started_at=now_utc,
                finished_at=now_utc,
                status=WorkerRunStatus.FAILURE,
                summary=f"Summary <private>{_SENTINEL_PRIVATE}</private>",
                commands_run=[{"cmd": "cat .env", "stdout": _SENTINEL_LOG}],
                files_changed=["secret.py"],
                artifact_index=[{"name": "a", "uri": "/secret/path"}],
            )
        )
        other_task = TaskRepository(db_session).create(
            session_id=conv.id,
            task_text="Other repo task",
            repo_url="https://github.com/org/other.git",
        )
        return dummy_task.id, other_task.id


@pytest.mark.asyncio
async def test_mcp_m32_2_observation_filtering_redaction_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """list_tasks and get_task enforce repo scope, Asia/Jerusalem today, and redaction."""
    app, sf, _, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    dummy_id, other_id = _seed_observation_tasks(sf)

    async with app.router.lifespan_context(app):
        async with _open_mcp_session(app, tokens["read"].token) as (session, _):
            listed = await session.call_tool(
                "list_tasks",
                {"statuses": ["failed"], "time_window": "today", "limit": 10, "offset": 0},
            )
            assert listed.is_error is False
            data = listed.structured_content
            assert data is not None
            assert data["total"] == 1
            assert [item["task_id"] for item in data["items"]] == [dummy_id]
            dumped = json.dumps(data)
            for forbidden in (
                _SENTINEL_LOG,
                _SENTINEL_PRIVATE,
                _SENTINEL_WORKSPACE,
                "secret999999",
            ):
                assert forbidden not in dumped

            detail = await session.call_tool("get_task", {"task_id": dummy_id})
            assert detail.is_error is False
            assert detail.structured_content["prose_trust"] == "untrusted_external"

            wrong_repo = await session.call_tool("list_tasks", {"repo_key": "other"})
            assert wrong_repo.is_error is True
            assert wrong_repo.structured_content["code"] == "insufficient_scope"

            naive_dt = await session.call_tool(
                "list_tasks", {"created_after": "2026-12-01T10:00:00"}
            )
            assert naive_dt.is_error is True
            assert naive_dt.structured_content["code"] == "invalid_query"

            missing = await session.call_tool("get_task", {"task_id": "nonexistent-id"})
            out_of_grant = await session.call_tool("get_task", {"task_id": other_id})
            assert missing.is_error is True and out_of_grant.is_error is True
            assert missing.structured_content == out_of_grant.structured_content
            assert missing.structured_content["code"] == "task_not_found"


@pytest.mark.asyncio
async def test_mcp_m32_3_submit_idempotency_conflict_and_cancel_ownership(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """submit_task and cancel_task preserve attribution, idempotency, and rotation."""
    app, sf, cfg, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    async with app.router.lifespan_context(app):
        async with _open_mcp_session(app, tokens["full_a"].token) as (session_a, _):
            created = await session_a.call_tool(
                "submit_task",
                {
                    "repo_key": "dummy",
                    "task_text": "Inspect bridge tests",
                    "mode": "scout",
                    "conversation_key": "conv-1",
                    "idempotency_key": "mcp-idem-1",
                },
            )
            assert created.is_error is False
            task_id = created.structured_content["task_id"]
            assert created.structured_content["deduplicated"] is False
            assert created.structured_content["task"]["created_by_client_id"] == "hermes-a"

            retry = await session_a.call_tool(
                "submit_task",
                {
                    "repo_key": "dummy",
                    "task_text": "Inspect bridge tests",
                    "mode": "scout",
                    "conversation_key": "conv-1",
                    "idempotency_key": "mcp-idem-1",
                },
            )
            assert retry.is_error is False
            assert retry.structured_content["deduplicated"] is True
            assert retry.structured_content["task_id"] == task_id

            conflict = await session_a.call_tool(
                "submit_task",
                {
                    "repo_key": "dummy",
                    "task_text": "Changed task text",
                    "mode": "scout",
                    "conversation_key": "conv-1",
                    "idempotency_key": "mcp-idem-1",
                },
            )
            assert conflict.is_error is True
            assert conflict.structured_content["code"] == "idempotency_conflict"

        async with _open_mcp_session(app, tokens["full_b"].token) as (session_b, _):
            cross_cancel = await session_b.call_tool("cancel_task", {"task_id": task_id})
            assert cross_cancel.is_error is True
            assert cross_cancel.structured_content["code"] == "insufficient_scope"

        rotated_a = rotate_client_token(
            sf, token_id=tokens["full_a"].metadata.token_id, system_config=cfg
        )
        async with _open_mcp_session(app, rotated_a.token) as (session_a2, _):
            cancelled = await session_a2.call_tool("cancel_task", {"task_id": task_id})
            assert cancelled.is_error is False
            assert cancelled.structured_content["status"] == "cancelled"
            assert cancelled.structured_content["created_by_client_id"] == "hermes-a"


@pytest.mark.asyncio
async def test_mcp_m32_3_malformed_submit_and_temporal_outage_leave_no_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validation failures and Temporal outages return semantic errors without partial state."""
    app, sf, _, service, tokens = _build_mcp_env(tmp_path, monkeypatch)
    async with app.router.lifespan_context(app):
        async with _open_mcp_session(app, tokens["full_a"].token) as (session_a, _):
            bad_override = await session_a.call_tool(
                "submit_task",
                {
                    "repo_key": "dummy",
                    "task_text": "Override",
                    "idempotency_key": "mcp-bad-1",
                    "worker_override": "codex",
                },
            )
            assert bad_override.is_error is True
            assert bad_override.structured_content["code"] == "validation_error"

            with (
                patch.object(service, "enforce_temporal_availability", True),
                patch.object(
                    service,
                    "ensure_temporal_available",
                    side_effect=TemporalUnavailableError("temporal offline"),
                ),
            ):
                outage = await session_a.call_tool(
                    "submit_task",
                    {
                        "repo_key": "dummy",
                        "task_text": "Temporal down",
                        "idempotency_key": "mcp-down-1",
                    },
                )
            assert outage.is_error is True
            assert outage.structured_content["code"] == "temporal_unavailable"

    with session_scope(sf) as db_session:
        assert db_session.scalar(select(func.count(Task.id))) == 0
        assert db_session.scalar(select(func.count(InboundDelivery.id))) == 0
        assert db_session.scalar(select(func.count(TemporalCommand.id))) == 0


def test_mcp_submit_executes_through_temporal_and_projects_via_get_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end smoke: MCP submit_task -> Temporal workflow -> MCP get_task sanitized result."""
    app, _, _, _, tokens = _build_mcp_env(tmp_path, monkeypatch)
    headers = _mcp_rpc_headers(tokens["full_a"].token)

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        submit_res = client.post(
            "/mcp",
            headers=headers,
            json=_mcp_rpc_payload(
                "tools/call",
                {
                    "name": "submit_task",
                    "arguments": {
                        "repo_key": "dummy",
                        "task_text": "Create note",
                        "idempotency_key": "e2e-mcp-1",
                    },
                },
            ),
        )
        assert submit_res.status_code == 200
        submit_payload = submit_res.json()["result"]["structuredContent"]
        task_id = submit_payload["task_id"]

        async def _fake_deliver(state_input):
            state = _ensure_state(state_input)
            branch = f"task/{state.task.task_id}"
            assert state.result is not None
            merged = state.result.model_copy(
                update={
                    "delivery_metadata": {
                        "delivery_mode": "draft_pr",
                        "branch_name": branch,
                        "pr_url": "https://github.com/org/dummy/pull/42",
                    }
                }
            )
            return _delivery_completed_response(
                state,
                branch_name=branch,
                pr_title="Create note",
                merged_result=merged,
            )

        with patch(
            "orchestrator.temporal.activities.build_deliver_result_node",
            side_effect=lambda *_args, **_kwargs: _fake_deliver,
        ):
            _run_one_temporal_task(client)

        get_res = client.post(
            "/mcp",
            headers=headers,
            json=_mcp_rpc_payload(
                "tools/call",
                {"name": "get_task", "arguments": {"task_id": task_id}},
                req_id=2,
            ),
        )
        assert get_res.status_code == 200
        detail = get_res.json()["result"]["structuredContent"]
        assert detail["status"] == "completed"
        assert detail["created_by_client_id"] == "hermes-a"
        assert detail["prose_trust"] == "untrusted_external"
