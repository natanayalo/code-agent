"""Unit tests for M32-4 MCP security validation, tool filtering, and error mapping."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mcp.shared.exceptions import MCPError
from mcp_types import CallToolRequestParams
from sqlalchemy.pool import StaticPool
from starlette.datastructures import Headers
from starlette.requests import Request

from apps.api.bridge_observation import BridgeTaskNotFoundError
from apps.api.bridge_proposals import BridgeProposalNotFoundError
from apps.api.client_token_auth import authenticate_bridge_client_request
from apps.api.client_tokens import ClientPrincipal, mint_client_token, revoke_client_token
from apps.api.config import SystemConfig
from apps.api.dependencies import get_system_config
from apps.api.main import create_app
from apps.api.mcp_facade import McpBridgeFacade
from apps.api.mcp_security import (
    DEFAULT_MCP_ALLOWED_HOSTS,
    DEFAULT_MCP_ALLOWED_ORIGINS,
    McpTransportSecurityConfig,
    validate_mcp_host_and_origin,
)
from apps.api.mcp_tools import (
    MCP_TOOL_SPECS,
    McpToolContext,
    execute_mcp_tool_call,
    list_permitted_mcp_tools,
)
from db.base import Base
from db.client_token_models import ScopedClientToken
from orchestrator.execution import (
    DeliveryPayloadConflictError,
    TaskSubmissionValidationError,
    TemporalUnavailableError,
)
from repositories import create_engine_from_url, create_session_factory, session_scope


def _sqlite_session_factory():
    engine = create_engine_from_url(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return create_session_factory(engine)


def _system_config(*keys: str) -> SystemConfig:
    return SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={key: f"https://github.com/org/{key}.git" for key in keys},
    )


def _principal(*scopes: str, repos: tuple[str, ...] = ("dummy",)) -> ClientPrincipal:
    return ClientPrincipal(
        token_id="tok-mcp-1",
        client_id="hermes-assistant",
        scopes=frozenset(scopes),
        repo_keys=frozenset(repos),
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )


def test_mcp_transport_security_config_defaults_and_validation() -> None:
    """Security config uses safe private/local defaults and rejects wildcards."""
    default_cfg = McpTransportSecurityConfig.load_from_env({})
    assert default_cfg.allowed_hosts == DEFAULT_MCP_ALLOWED_HOSTS
    assert default_cfg.allowed_origins == DEFAULT_MCP_ALLOWED_ORIGINS
    sdk_settings = default_cfg.to_sdk_settings()
    assert sdk_settings.enable_dns_rebinding_protection is True
    assert "api:*" in sdk_settings.allowed_hosts

    custom = McpTransportSecurityConfig.load_from_env(
        {
            "CODE_AGENT_MCP_ALLOWED_HOSTS": " api:8000 , 127.0.0.1:* ",
            "CODE_AGENT_MCP_ALLOWED_ORIGINS": " http://api:8000/ , http://localhost:* ",
        }
    )
    assert custom.allowed_hosts == ("api:8000", "127.0.0.1:*")
    assert custom.allowed_origins == ("http://api:8000", "http://localhost:*")

    for bad_hosts in ("*", "*:*", "localhost:8000:*", "bad host", "http://localhost", ","):
        with pytest.raises(ValueError):
            McpTransportSecurityConfig.load_from_env({"CODE_AGENT_MCP_ALLOWED_HOSTS": bad_hosts})

    for bad_origins in (
        "http://*",
        "http://localhost:8000:*",
        "ftp://localhost:8000",
        "http://user:pw@localhost:8000",
        "http://localhost:8000/path",
        "not-an-origin",
    ):
        with pytest.raises(ValueError):
            McpTransportSecurityConfig.load_from_env(
                {"CODE_AGENT_MCP_ALLOWED_ORIGINS": bad_origins}
            )


def test_validate_mcp_host_and_origin_blocks_dns_rebinding_and_port_smuggling() -> None:
    """Host and Origin checks enforce private/local endpoints and reject smuggling."""
    cfg = McpTransportSecurityConfig()
    for host in (
        "127.0.0.1",
        "127.0.0.1:8000",
        "localhost:8000",
        "[::1]",
        "[::1]:8000",
        "api:8000",
        "code-agent-api:8000",
    ):
        assert validate_mcp_host_and_origin(Headers({"Host": host}), cfg) is None
    assert validate_mcp_host_and_origin({"Host": "127.0.0.1:8000"}, cfg) is None

    assert (
        validate_mcp_host_and_origin(
            Headers({"Host": "localhost:8000", "Origin": "http://localhost:3000"}), cfg
        )
        is None
    )
    assert (
        validate_mcp_host_and_origin(
            Headers({"Host": "localhost:8000", "Origin": "http://localhost"}), cfg
        )
        is None
    )
    assert (
        validate_mcp_host_and_origin(
            Headers({"Host": "api:8000", "Origin": "http://api:8000"}), cfg
        )
        is None
    )

    for bad_headers in (
        Headers({}),
        Headers(raw=[(b"host", b"127.0.0.1:8000"), (b"host", b"localhost:8000")]),
        Headers({"Host": "evil.example.com"}),
        Headers({"Host": "_bad_host_"}),
        Headers({"Host": "127.0.0.1:8000.evil.com"}),
        Headers({"Host": "127.0.0.1:0"}),
        Headers({"Host": "127.0.0.1:70000"}),
        Headers({"Host": "[zzzz]"}),
        Headers({"Host": "[::1]extra"}),
        Headers({"Host": "[::1]:bad"}),
        Headers({"Host": "[::1"}),
        Headers({"Host": "127.0.0.1:8000:9000"}),
    ):
        result = validate_mcp_host_and_origin(bad_headers, cfg)
        assert result is not None and result[0] == 421

    for bad_origin in (
        "null",
        "",
        "http://localhost\x00",
        "https://evil.example.com",
        "http://localhost:8000.evil.com",
        "http://user@localhost:8000",
        "http://localhost:8000/extra",
        "http://localhost:8000?q=1",
    ):
        result = validate_mcp_host_and_origin(
            Headers({"Host": "127.0.0.1:8000", "Origin": bad_origin}), cfg
        )
        assert result is not None and result[0] == 403

    dup_origin = validate_mcp_host_and_origin(
        Headers(
            raw=[
                (b"host", b"127.0.0.1:8000"),
                (b"origin", b"http://localhost:3000"),
                (b"origin", b"http://localhost:3000"),
            ]
        ),
        cfg,
    )
    assert dup_origin is not None and dup_origin[0] == 403


def test_list_permitted_mcp_tools_filters_by_scope_and_marks_hints() -> None:
    """Only permitted tools are advertised and readOnlyHint matches Hermes expectations."""
    assert len(MCP_TOOL_SPECS) == 8
    read_tools = list_permitted_mcp_tools(_principal("tasks:read"))
    assert [tool.name for tool in read_tools] == ["list_tasks", "get_task", "list_proposals"]
    assert all(
        tool.annotations is not None and tool.annotations.read_only_hint is True
        for tool in read_tools
    )

    submit_tools = list_permitted_mcp_tools(_principal("tasks:submit"))
    assert [tool.name for tool in submit_tools] == [
        "submit_task",
        "replay_task",
        "accept_proposal",
        "reject_proposal",
    ]
    assert all(
        tool.annotations is not None and tool.annotations.read_only_hint is False
        for tool in submit_tools
    )
    assert submit_tools[0].input_schema.get("additionalProperties") is False

    cancel_tools = list_permitted_mcp_tools(_principal("tasks:cancel"))
    assert [tool.name for tool in cancel_tools] == ["cancel_task"]
    assert cancel_tools[0].annotations is not None
    assert cancel_tools[0].annotations.read_only_hint is False
    assert cancel_tools[0].annotations.destructive_hint is True

    all_tools = list_permitted_mcp_tools(_principal("tasks:read", "tasks:submit", "tasks:cancel"))
    assert [tool.name for tool in all_tools] == [
        "list_tasks",
        "get_task",
        "submit_task",
        "cancel_task",
        "replay_task",
        "list_proposals",
        "accept_proposal",
        "reject_proposal",
    ]


def test_execute_mcp_tool_call_denies_scopes_and_malformed_inputs_without_side_effects() -> None:
    """Unknown tools, missing scopes, and invalid payloads fail closed without service calls."""
    sf = _sqlite_session_factory()
    cfg = _system_config("dummy")
    task_service = MagicMock()
    ctx_read = McpToolContext(
        principal=_principal("tasks:read"),
        system_config=cfg,
        session_factory=sf,
        task_service=task_service,
    )

    unknown = execute_mcp_tool_call("shell_exec", {"cmd": "id"}, ctx=ctx_read)
    assert unknown.is_error is True
    assert unknown.structured_content["code"] == "unsupported_tool"

    denied = execute_mcp_tool_call(
        "submit_task",
        {"repo_key": "dummy", "task_text": "Run", "idempotency_key": "k1"},
        ctx=ctx_read,
    )
    assert denied.is_error is True
    assert denied.structured_content["code"] == "insufficient_scope"
    task_service.create_task_outcome.assert_not_called()

    ctx_full = McpToolContext(
        principal=_principal("tasks:read", "tasks:submit", "tasks:cancel"),
        system_config=cfg,
        session_factory=sf,
        task_service=task_service,
    )
    non_dict = execute_mcp_tool_call("list_tasks", ["bad"], ctx=ctx_full)  # type: ignore[arg-type]
    assert non_dict.is_error is True
    assert non_dict.structured_content["code"] == "validation_error"

    blank_id = execute_mcp_tool_call("get_task", {"task_id": "   "}, ctx=ctx_full)
    assert blank_id.is_error is True
    assert blank_id.structured_content["code"] == "validation_error"
    assert "task_id" in blank_id.structured_content["fields"]

    blank_cancel = execute_mcp_tool_call("cancel_task", {"task_id": "  "}, ctx=ctx_full)
    assert blank_cancel.is_error is True
    assert blank_cancel.structured_content["code"] == "validation_error"

    extra_field = execute_mcp_tool_call(
        "submit_task",
        {
            "repo_key": "dummy",
            "task_text": "Hack",
            "idempotency_key": "k2",
            "worker_override": "codex",
        },
        ctx=ctx_full,
    )
    assert extra_field.is_error is True
    assert extra_field.structured_content["code"] == "validation_error"
    assert "worker_override" in extra_field.structured_content["fields"]
    task_service.create_task_outcome.assert_not_called()


def test_execute_mcp_tool_call_maps_domain_and_unexpected_errors_safely() -> None:
    """Domain errors keep semantic codes while raw exceptions never leak."""
    sf = _sqlite_session_factory()
    cfg = _system_config("dummy")
    ctx_full = McpToolContext(
        principal=_principal("tasks:read", "tasks:submit", "tasks:cancel"),
        system_config=cfg,
        session_factory=sf,
        task_service=MagicMock(),
    )

    with patch(
        "apps.api.mcp_tools.get_safe_task",
        side_effect=BridgeTaskNotFoundError("t-missing"),
    ):
        not_found = execute_mcp_tool_call("get_task", {"task_id": "t-missing"}, ctx=ctx_full)
    assert not_found.is_error is True
    assert not_found.structured_content["code"] == "task_not_found"

    submit_args = {"repo_key": "dummy", "task_text": "Check", "idempotency_key": "k-1"}
    for exc, expected_code in (
        (DeliveryPayloadConflictError("changed"), "idempotency_conflict"),
        (TaskSubmissionValidationError("bad mode"), "validation_error"),
        (TemporalUnavailableError("down"), "temporal_unavailable"),
        (
            HTTPException(
                status_code=403, detail={"code": "insufficient_scope", "detail": "denied"}
            ),
            "insufficient_scope",
        ),
        (HTTPException(status_code=503, detail="down"), "service_unavailable"),
    ):
        with patch("apps.api.mcp_tools.submit_bridge_task", side_effect=exc):
            res = execute_mcp_tool_call("submit_task", submit_args, ctx=ctx_full)
        assert res.is_error is True
        assert res.structured_content["code"] == expected_code

    with patch("apps.api.mcp_tools.list_safe_tasks", side_effect=ValueError("bad time window")):
        bad_query = execute_mcp_tool_call("list_tasks", {}, ctx=ctx_full)
    assert bad_query.is_error is True
    assert bad_query.structured_content["code"] == "invalid_query"

    secret_leak = "postgresql://user:supersecret@db.internal:5432/prod"
    with patch("apps.api.mcp_tools.list_safe_tasks", side_effect=RuntimeError(secret_leak)):
        internal = execute_mcp_tool_call("list_tasks", {}, ctx=ctx_full)
    assert internal.is_error is True
    assert internal.structured_content["code"] == "internal_error"
    assert secret_leak not in internal.content[0].text

    ctx_no_service = McpToolContext(
        principal=_principal("tasks:read", "tasks:submit", "tasks:cancel"),
        system_config=cfg,
        session_factory=sf,
        task_service=None,
    )
    no_svc_submit = execute_mcp_tool_call("submit_task", submit_args, ctx=ctx_no_service)
    assert no_svc_submit.is_error is True
    assert no_svc_submit.structured_content["code"] == "service_unavailable"

    no_svc_cancel = execute_mcp_tool_call("cancel_task", {"task_id": "t-1"}, ctx=ctx_no_service)
    assert no_svc_cancel.is_error is True
    assert no_svc_cancel.structured_content["code"] == "service_unavailable"

    no_svc_replay = execute_mcp_tool_call("replay_task", {"task_id": "t-1"}, ctx=ctx_no_service)
    assert no_svc_replay.is_error is True
    assert no_svc_replay.structured_content["code"] == "service_unavailable"

    no_svc_props = execute_mcp_tool_call("list_proposals", {}, ctx=ctx_no_service)
    assert no_svc_props.is_error is True
    assert no_svc_props.structured_content["code"] == "service_unavailable"

    with patch(
        "apps.api.mcp_tools.accept_bridge_proposal",
        side_effect=BridgeProposalNotFoundError("p-missing"),
    ):
        prop_missing = execute_mcp_tool_call(
            "accept_proposal", {"proposal_id": "p-missing"}, ctx=ctx_full
        )
    assert prop_missing.is_error is True
    assert prop_missing.structured_content["code"] == "proposal_not_found"


def test_authenticate_bridge_client_request_checks_token_state_and_bridge_scopes() -> None:
    """authenticate_bridge_client_request checks 401 invalid_token and 403 insufficient_scope."""
    sf = _sqlite_session_factory()
    cfg = _system_config("dummy")
    minted = mint_client_token(
        sf,
        client_id="hermes-assistant",
        scopes=["tasks:read"],
        repo_keys=["dummy"],
        system_config=cfg,
    )
    req_ok = SimpleNamespace(headers=Headers({"Authorization": f"Bearer {minted.token}"}))
    principal = authenticate_bridge_client_request(
        request=req_ok,  # type: ignore[arg-type]
        session_factory=sf,
    )
    assert principal.client_id == "hermes-assistant"

    req_missing = SimpleNamespace(headers=Headers({}))
    with pytest.raises(HTTPException) as exc_missing:
        authenticate_bridge_client_request(
            request=req_missing,  # type: ignore[arg-type]
            session_factory=sf,
        )
    assert exc_missing.value.status_code == 401
    assert exc_missing.value.detail["code"] == "invalid_token"

    with session_scope(sf) as session:
        row = session.get(ScopedClientToken, minted.metadata.token_id)
        assert row is not None
        row.scopes = ["schedules:read"]
    with pytest.raises(HTTPException) as exc_no_scope:
        authenticate_bridge_client_request(
            request=req_ok,  # type: ignore[arg-type]
            session_factory=sf,
        )
    assert exc_no_scope.value.status_code == 403
    assert exc_no_scope.value.detail["code"] == "insufficient_scope"

    revoke_client_token(sf, token_id=minted.metadata.token_id)
    with pytest.raises(HTTPException) as exc_revoked:
        authenticate_bridge_client_request(
            request=req_ok,  # type: ignore[arg-type]
            session_factory=sf,
        )
    assert exc_revoked.value.status_code == 401


@pytest.mark.asyncio
async def test_mcp_facade_asgi_edge_guards_and_missing_session_factory() -> None:
    """ASGI guards reject non-HTTP scopes, missing session factories, and unstarted managers."""
    sf = _sqlite_session_factory()
    cfg = _system_config("dummy")
    minted = mint_client_token(
        sf,
        client_id="hermes-assistant",
        scopes=["tasks:read", "tasks:submit"],
        repo_keys=["dummy"],
        system_config=cfg,
    )

    bare_app = FastAPI()
    bare_app.state.system_config = cfg
    facade = McpBridgeFacade(bare_app)
    sent_messages: list[dict[str, object]] = []

    async def _receive() -> dict[str, object]:
        return {"type": "http.disconnect"}

    async def _send(message: dict[str, object]) -> None:
        sent_messages.append(message)

    await facade.http_app({"type": "websocket"}, _receive, _send)
    assert sent_messages[0]["status"] == 404

    with TestClient(create_app(), base_url="http://127.0.0.1:8000") as no_db_client:
        no_db_res = no_db_client.post(
            "/mcp",
            headers={"Authorization": f"Bearer {minted.token}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        assert no_db_res.status_code == 503

    bare_app.state.session_factory = sf
    bare_app.dependency_overrides[get_system_config] = lambda _request: cfg
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "query_string": b"",
        "headers": [
            (b"host", b"127.0.0.1:8000"),
            (b"authorization", f"Bearer {minted.token}".encode()),
        ],
        "app": bare_app,
    }
    sent_messages.clear()
    await facade.http_app(scope, _receive, _send)
    assert sent_messages[0]["status"] == 503


@pytest.mark.asyncio
async def test_mcp_facade_handler_context_auth_and_missing_task_service() -> None:
    """MCP handlers fail closed on missing request/token and map missing task_service cleanly."""
    sf = _sqlite_session_factory()
    cfg = _system_config("dummy")
    minted = mint_client_token(
        sf,
        client_id="hermes-assistant",
        scopes=["tasks:read", "tasks:submit"],
        repo_keys=["dummy"],
        system_config=cfg,
    )
    bare_app = FastAPI()
    bare_app.state.session_factory = sf
    bare_app.dependency_overrides[get_system_config] = lambda _request: cfg
    facade = McpBridgeFacade(bare_app)

    with pytest.raises(MCPError):
        await facade._handle_list_tools(SimpleNamespace(request=None), None)

    unauth_req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "query_string": b"",
            "headers": [(b"host", b"127.0.0.1:8000")],
            "app": bare_app,
        }
    )
    with pytest.raises(MCPError):
        await facade._handle_list_tools(SimpleNamespace(request=unauth_req), None)
    with pytest.raises(MCPError):
        await facade._handle_call_tool(
            SimpleNamespace(request=unauth_req),
            CallToolRequestParams(name="list_tasks", arguments={}),
        )

    auth_req = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/mcp",
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1:8000"),
                (b"authorization", f"Bearer {minted.token}".encode()),
            ],
            "app": bare_app,
        }
    )
    res_no_svc = await facade._handle_call_tool(
        SimpleNamespace(request=auth_req),
        CallToolRequestParams(
            name="submit_task",
            arguments={"repo_key": "dummy", "task_text": "Check", "idempotency_key": "k-no-svc"},
        ),
    )
    assert res_no_svc.is_error is True
    assert res_no_svc.structured_content is not None
    assert res_no_svc.structured_content["code"] == "service_unavailable"
