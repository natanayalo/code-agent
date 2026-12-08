"""Integration tests for scoped client token CLI and API bearer auth boundaries."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from apps.api.auth import (
    API_SHARED_SECRET_HEADER,
    DASHBOARD_COOKIE_NAME,
    ApiAuthConfig,
    create_dashboard_token,
)
from apps.api.client_token_cli import main as cli_main
from apps.api.client_token_cli import run_cli
from apps.api.client_tokens import ClientPrincipal, hash_client_token
from apps.api.config import SystemConfig
from apps.api.dependencies import require_dashboard_user, require_scoped_client_token
from apps.api.main import create_app
from db.base import Base
from orchestrator.execution import TaskExecutionService
from repositories import create_engine_from_url
from tests.integration.task_endpoints_support import DEFAULT_SHARED_SECRET, StaticWorker
from workers import WorkerResult


def _system_config(*keys: str) -> SystemConfig:
    return SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={key: f"https://example.com/{key}.git" for key in keys},
    )


def _bridge_test_app(
    session_factory,
    system_config: SystemConfig,
    *,
    include_session_factory: bool = True,
) -> FastAPI:
    app = FastAPI()
    if include_session_factory:
        app.state.session_factory = session_factory
    app.state.system_config = system_config
    app.state.api_auth_config = ApiAuthConfig(
        shared_secret=DEFAULT_SHARED_SECRET,
        allowed_origins=["http://localhost:3000"],
    )

    @app.get("/bridge/tasks")
    def bridge_list_tasks(
        principal: ClientPrincipal = Depends(
            require_scoped_client_token("tasks:read", operation="bridge.list_tasks")
        ),
    ) -> dict[str, object]:
        return {
            "client_id": principal.client_id,
            "scopes": sorted(principal.scopes),
            "repos": sorted(principal.repo_keys),
        }

    @app.post("/bridge/tasks")
    def bridge_submit_task(
        principal: ClientPrincipal = Depends(
            require_scoped_client_token("tasks:submit", operation="bridge.submit_task")
        ),
    ) -> dict[str, object]:
        return {"client_id": principal.client_id}

    return app


def _run_cli_json(
    argv: list[str],
    *,
    capsys: pytest.CaptureFixture[str],
    environ: dict[str, str] | None = None,
    session_factory=None,
    system_config: SystemConfig | None = None,
) -> dict[str, object] | list[object]:
    assert (
        run_cli(argv, environ=environ, session_factory=session_factory, system_config=system_config)
        == 0
    )
    return json.loads(capsys.readouterr().out)


def test_cli_mint_inspect_and_rotate_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Operator CLI mints, inspects, and rotates tokens using DATABASE_URL env var."""
    db_path = tmp_path / "cli_tokens.db"
    db_url = f"sqlite:///{db_path}"
    engine = create_engine_from_url(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    env = {
        "TEST_CLIENT_TOKENS_DB_URL": db_url,
        "CODE_AGENT_ALLOWED_REPOS": (
            "dummy:https://example.com/dummy.git,other:https://example.com/other.git"
        ),
    }

    mint_payload = _run_cli_json(
        [
            "mint",
            "--database-url-env",
            "TEST_CLIENT_TOKENS_DB_URL",
            "--client-id",
            "hermes-assistant",
            "--scope",
            "tasks:read",
            "--repo",
            "dummy",
            "--json",
        ],
        capsys=capsys,
        environ=env,
    )
    assert isinstance(mint_payload, dict)
    token_1 = str(mint_payload["token"])
    token_1_id = str(mint_payload["metadata"]["token_id"])
    assert token_1.startswith("catok_")

    assert (
        run_cli(
            [
                "inspect",
                "--database-url-env",
                "TEST_CLIENT_TOKENS_DB_URL",
                "--token-id",
                token_1_id,
                "--json",
            ],
            environ=env,
        )
        == 0
    )
    inspect_raw = capsys.readouterr().out
    assert token_1 not in inspect_raw
    assert hash_client_token(token_1) not in inspect_raw
    assert json.loads(inspect_raw)["status"] == "active"

    rotate_payload = _run_cli_json(
        [
            "rotate",
            "--database-url-env",
            "TEST_CLIENT_TOKENS_DB_URL",
            "--token-id",
            token_1_id,
            "--scope",
            "tasks:read,tasks:submit",
            "--json",
        ],
        capsys=capsys,
        environ=env,
    )
    assert isinstance(rotate_payload, dict)
    assert rotate_payload["token"] != token_1
    assert rotate_payload["metadata"]["client_id"] == "hermes-assistant"
    assert rotate_payload["metadata"]["rotated_from_token_id"] == token_1_id
    assert rotate_payload["rotated_from_token"]["status"] == "revoked"


def test_cli_revoke_and_text_output_retain_audit_history(
    session_factory, capsys: pytest.CaptureFixture[str]
) -> None:
    """Revoking via CLI updates status immediately while preserving listing history."""
    cfg = _system_config("dummy")
    assert (
        run_cli(
            ["mint", "--client-id", "hermes-assistant", "--scope", "tasks:read", "--repo", "dummy"],
            session_factory=session_factory,
            system_config=cfg,
        )
        == 0
    )
    mint_text = capsys.readouterr().out
    assert "Token: catok_" in mint_text
    assert "will not be shown again" in mint_text
    token_id = mint_text.splitlines()[0].split(": ", 1)[1]

    assert (
        run_cli(
            ["inspect", "--token-id", token_id],
            session_factory=session_factory,
            system_config=cfg,
        )
        == 0
    )
    assert f"Token ID: {token_id}" in capsys.readouterr().out

    assert run_cli(["inspect"], session_factory=session_factory, system_config=cfg) == 0
    assert "Status: active" in capsys.readouterr().out

    assert (
        run_cli(
            ["revoke", "--token-id", token_id, "--reason", "end_of_test"],
            session_factory=session_factory,
            system_config=cfg,
        )
        == 0
    )
    revoke_text = capsys.readouterr().out
    assert "Status: revoked" in revoke_text
    assert "Changed: true" in revoke_text

    repeat_revoke = _run_cli_json(
        ["revoke", "--token-id", token_id, "--json"],
        capsys=capsys,
        session_factory=session_factory,
        system_config=cfg,
    )
    assert isinstance(repeat_revoke, dict)
    assert repeat_revoke["changed"] is False

    assert (
        run_cli(
            ["inspect", "--active-only"],
            session_factory=session_factory,
            system_config=cfg,
        )
        == 0
    )
    assert "No matching scoped client tokens found." in capsys.readouterr().out

    history = _run_cli_json(
        ["inspect", "--client-id", "hermes-assistant", "--json"],
        capsys=capsys,
        session_factory=session_factory,
        system_config=cfg,
    )
    assert isinstance(history, list)
    assert len(history) == 1
    assert history[0]["revoked_reason"] == "end_of_test"


def test_cli_fails_closed_on_missing_db_forbidden_scopes_and_revoked_rotate(
    session_factory, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI rejects missing DB env, forbidden scopes, unconfigured repos, and revoked rotations."""
    cfg = _system_config("dummy")
    assert run_cli(["inspect"], environ={}) == 1
    assert "no database configuration" in capsys.readouterr().err

    assert run_cli(["inspect", "--database-url-env", "UNSET_VAR"], environ={}) == 1
    assert "UNSET_VAR" in capsys.readouterr().err

    for scope, repo in (
        ("approvals:decide", "dummy"),
        ("schedules:write", "dummy"),
        ("schedules:read", "dummy"),
        ("tasks:read", "unknown"),
    ):
        argv = ["mint", "--client-id", "hermes-assistant", "--scope", scope, "--repo", repo]
        assert run_cli(argv, session_factory=session_factory, system_config=cfg) == 1
        assert "Error:" in capsys.readouterr().err

    minted = _run_cli_json(
        [
            "mint",
            "--client-id",
            "hermes-assistant",
            "--scope",
            "tasks:read",
            "--repo",
            "dummy",
            "--json",
        ],
        capsys=capsys,
        session_factory=session_factory,
        system_config=cfg,
    )
    assert isinstance(minted, dict)
    token_id = str(minted["metadata"]["token_id"])
    assert (
        run_cli(
            ["revoke", "--token-id", token_id], session_factory=session_factory, system_config=cfg
        )
        == 0
    )
    capsys.readouterr()
    assert (
        run_cli(
            ["rotate", "--token-id", token_id], session_factory=session_factory, system_config=cfg
        )
        == 1
    )
    assert "already revoked" in capsys.readouterr().err


def test_bridge_bearer_dependency_enforces_revocation_scope_and_no_operator_fallback(
    session_factory, capsys: pytest.CaptureFixture[str]
) -> None:
    """Bridge routes require active valid bearer tokens and never fall back to operator auth."""
    cfg = _system_config("dummy")
    assert (
        run_cli(
            [
                "mint",
                "--client-id",
                "hermes-assistant",
                "--scope",
                "tasks:read",
                "--repo",
                "dummy",
                "--json",
            ],
            session_factory=session_factory,
            system_config=cfg,
        )
        == 0
    )
    minted = json.loads(capsys.readouterr().out)
    token_id = minted["metadata"]["token_id"]
    raw_token = minted["token"]

    app = _bridge_test_app(session_factory, cfg)
    with TestClient(app) as client:
        # Missing token -> 401 invalid_token, even when operator headers/cookies are present.
        client.cookies.set(DASHBOARD_COOKIE_NAME, create_dashboard_token(DEFAULT_SHARED_SECRET))
        resp_missing = client.get(
            "/bridge/tasks",
            headers={API_SHARED_SECRET_HEADER: DEFAULT_SHARED_SECRET},
        )
        assert resp_missing.status_code == 401
        assert resp_missing.json()["detail"]["code"] == "invalid_token"

        # Valid token with tasks:read -> 200 on read, 403 insufficient_scope on submit.
        resp_ok = client.get("/bridge/tasks", headers={"Authorization": f"Bearer {raw_token}"})
        assert resp_ok.status_code == 200
        assert resp_ok.json()["client_id"] == "hermes-assistant"

        resp_scope = client.post(
            "/bridge/tasks",
            headers={
                "Authorization": f"Bearer {raw_token}",
                API_SHARED_SECRET_HEADER: DEFAULT_SHARED_SECRET,
                "Origin": "http://localhost:3000",
            },
        )
        assert resp_scope.status_code == 403
        assert resp_scope.json()["detail"]["code"] == "insufficient_scope"

        # Revocation takes effect immediately on the next request.
        assert (
            run_cli(
                ["revoke", "--token-id", token_id],
                session_factory=session_factory,
                system_config=cfg,
            )
            == 0
        )
        capsys.readouterr()
        resp_revoked = client.get(
            "/bridge/tasks",
            headers={
                "Authorization": f"Bearer {raw_token}",
                API_SHARED_SECRET_HEADER: DEFAULT_SHARED_SECRET,
            },
        )
        assert resp_revoked.status_code == 401
        assert resp_revoked.json()["detail"]["code"] == "invalid_token"

    # Missing session_factory fails closed with 503.
    app_no_db = _bridge_test_app(session_factory, cfg, include_session_factory=False)
    with TestClient(app_no_db) as no_db_client:
        assert no_db_client.get("/bridge/tasks").status_code == 503


def test_bridge_dependency_resolves_task_service_session_factory(
    session_factory, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Bridge dependency reads session_factory from app.state.task_service when mounted on API."""
    monkeypatch.setenv("CODE_AGENT_ALLOWED_REPOS", "dummy:https://example.com/dummy.git")
    minted = _run_cli_json(
        [
            "mint",
            "--client-id",
            "hermes-assistant",
            "--scope",
            "tasks:read",
            "--repo",
            "dummy",
            "--json",
        ],
        capsys=capsys,
        session_factory=session_factory,
        system_config=_system_config("dummy"),
    )
    assert isinstance(minted, dict)

    app = _operator_test_app(session_factory)

    @app.get("/bridge-probe")
    def bridge_probe(
        principal: ClientPrincipal = Depends(require_scoped_client_token("tasks:read")),
    ) -> dict[str, str]:
        return {"client_id": principal.client_id}

    with TestClient(app) as client:
        res = client.get(
            "/bridge-probe",
            headers={"Authorization": f"Bearer {minted['token']}"},
        )
        assert res.status_code == 200
        assert res.json() == {"client_id": "hermes-assistant"}


def test_require_dashboard_user_rejects_bearer_and_cli_main_exits(
    session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """require_dashboard_user rejects Bearer headers and CLI main propagates exit code."""
    app = _operator_test_app(session_factory)

    @app.get("/dashboard-only", dependencies=[Depends(require_dashboard_user)])
    def dashboard_only() -> dict[str, str]:
        return {"ok": "yes"}

    with TestClient(app) as client:
        cookie = create_dashboard_token(DEFAULT_SHARED_SECRET)
        client.cookies.set(DASHBOARD_COOKIE_NAME, cookie)
        assert client.get("/dashboard-only").status_code == 200
        assert (
            client.get(
                "/dashboard-only",
                headers={"Authorization": f"Bearer catok_{'z' * 40}"},
            ).status_code
            == 403
        )

    monkeypatch.setattr("sys.argv", ["client_token_cli", "inspect"])
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_HOST", raising=False)
    with pytest.raises(SystemExit) as exit_exc:
        cli_main()
    assert exit_exc.value.code == 1


OPERATOR_ROUTE_PROBE_MATRIX: tuple[tuple[str, str, dict[str, object] | None], ...] = (
    ("GET", "/tasks", None),
    ("POST", "/tasks", {"task_text": "run"}),
    ("GET", "/tasks/missing-id", None),
    ("POST", "/tasks/missing-id/approval", {"approved": True}),
    ("POST", "/tasks/missing-id/cancel", None),
    ("POST", "/tasks/missing-id/replay", None),
    ("POST", "/tasks/missing-id/interactions/int-1/response", {"decision": "approve"}),
    ("GET", "/schedules", None),
    ("PUT", "/schedules/weekly", {"repo_key": "dummy"}),
    ("POST", "/schedules/weekly/trigger", None),
    ("GET", "/proposals", None),
    ("POST", "/proposals/00000000-0000-0000-0000-000000000001/accept", None),
    ("GET", "/sessions", None),
    ("GET", "/system/tools", None),
    ("GET", "/knowledge-base/stats", None),
    ("GET", "/alerts/readiness", None),
    ("POST", "/alerts/readiness/acknowledgments", {"reason": "x", "transition_number": 1}),
    ("GET", "/metrics", None),
    ("POST", "/webhook", {"task_text": "run"}),
)


def _operator_test_app(session_factory):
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
    return create_app(
        task_service=TaskExecutionService(session_factory=session_factory, worker=worker),
        auth_config=ApiAuthConfig(
            shared_secret=DEFAULT_SHARED_SECRET,
            allowed_origins=["http://localhost:3000"],
        ),
    )


def test_operator_routes_reject_bridge_bearer_tokens_and_preserve_operator_auth(
    session_factory, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Operator approval/replay/interaction/schedule/admin routes never accept bearer tokens."""
    monkeypatch.setenv("CODE_AGENT_ALLOWED_REPOS", "dummy:https://example.com/dummy.git")
    minted = _run_cli_json(
        [
            "mint",
            "--client-id",
            "hermes-assistant",
            "--scope",
            "tasks:read,tasks:submit,tasks:cancel",
            "--repo",
            "dummy",
            "--json",
        ],
        capsys=capsys,
        session_factory=session_factory,
        system_config=_system_config("dummy"),
    )
    assert isinstance(minted, dict)
    bearer_headers = {"Authorization": f"Bearer {minted['token']}"}

    with TestClient(_operator_test_app(session_factory)) as client:
        for method, path, body in OPERATOR_ROUTE_PROBE_MATRIX:
            response = client.request(method, path, headers=bearer_headers, json=body)
            assert response.status_code == 403, f"{method} {path} returned {response.status_code}"

        assert client.get("/auth/status", headers=bearer_headers).json() == {"authenticated": False}

        client.cookies.set(DASHBOARD_COOKIE_NAME, create_dashboard_token(DEFAULT_SHARED_SECRET))
        mixed_res = client.post(
            "/tasks/missing-id/approval",
            headers={
                **bearer_headers,
                API_SHARED_SECRET_HEADER: DEFAULT_SHARED_SECRET,
                "Origin": "http://localhost:3000",
            },
            json={"approved": True},
        )
        assert mixed_res.status_code == 403

        client.cookies.clear()
        op_tasks = client.get("/tasks", headers={API_SHARED_SECRET_HEADER: DEFAULT_SHARED_SECRET})
        assert op_tasks.status_code == 200
        op_status = client.get(
            "/auth/status", headers={API_SHARED_SECRET_HEADER: DEFAULT_SHARED_SECRET}
        )
        assert op_status.json() == {"authenticated": True}
