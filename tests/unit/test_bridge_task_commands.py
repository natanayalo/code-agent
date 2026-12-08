"""Unit tests for M32-3 attributed bridge command contracts, digests, and conflicts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from apps.api.bridge_commands import (
    BridgeSubmitTaskRequest,
    compute_bridge_submission_digest,
    raise_http_for_bridge_submit_error,
    submit_bridge_task,
)
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from orchestrator.execution import (
    DeliveryPayloadConflictError,
    TaskSubmissionValidationError,
    TemporalUnavailableError,
)


def _principal(*repos: str) -> ClientPrincipal:
    return ClientPrincipal(
        token_id="tok-cmd",
        client_id="hermes-assistant",
        scopes=frozenset({"tasks:submit", "tasks:cancel", "tasks:read"}),
        repo_keys=frozenset(repos),
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )


def _system_config() -> SystemConfig:
    return SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={"dummy": "https://github.com/org/dummy.git"},
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("repo_url", "https://evil.example.com/repo.git"),
        ("worker_override", "codex"),
        ("worker_profile_override", "unrestricted"),
        ("constraints", {"read_only": False}),
        ("budget", {"max_minutes": 999}),
        ("secrets", {"API_KEY": "raw"}),
        ("secret_refs", [{"name": "GH_TOKEN"}]),
        ("callback_url", "https://attacker.example.com/cb"),
        ("session", {"channel": "http", "external_user_id": "admin"}),
        ("external_user_id", "http:anonymous"),
        ("created_by_client_id", "other-client"),
        ("tools", ["shell"]),
        ("priority", 100),
        ("repair_for_task_id", "t-1"),
        ("post_terminal_quality_evaluation", True),
    ],
)
def test_bridge_submit_request_rejects_disallowed_fields(field: str, value: object) -> None:
    """Strict submission contract rejects arbitrary URLs, overrides, secrets, and budgets."""
    payload: dict[str, object] = {
        "repo_key": "dummy",
        "task_text": "Check README",
        "idempotency_key": "idem-1",
        field: value,
    }
    with pytest.raises(ValidationError):
        BridgeSubmitTaskRequest.model_validate(payload)


def test_bridge_submit_request_normalization_and_digest_stability() -> None:
    """Valid normalization keeps retry digests identical while changed inputs diverge."""
    req1 = BridgeSubmitTaskRequest(
        repo_key="  dummy ",
        branch="  ",
        task_text="  Inspect tests  ",
        mode="coding",
        conversation_key="   ",
        idempotency_key=" req-1 ",
    )
    req2 = BridgeSubmitTaskRequest(
        repo_key="dummy",
        branch=None,
        task_text="Inspect tests",
        mode="coding",
        conversation_key=None,
        idempotency_key="req-1",
    )
    assert req1.branch is None
    assert req1.conversation_key is None
    assert compute_bridge_submission_digest(req1) == compute_bridge_submission_digest(req2)

    req_scout = req2.model_copy(update={"mode": "scout"})
    assert compute_bridge_submission_digest(req2) != compute_bridge_submission_digest(req_scout)

    for bad in (
        {"repo_key": "   ", "task_text": "ok", "idempotency_key": "k"},
        {"repo_key": "dummy", "task_text": "   ", "idempotency_key": "k"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "has space"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "k", "branch": "-flag"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "k", "branch": "a..b"},
        {"repo_key": "dummy", "task_text": "ok", "idempotency_key": "k", "conversation_key": "a b"},
    ):
        with pytest.raises(ValidationError):
            BridgeSubmitTaskRequest.model_validate(bad)


def test_submit_bridge_task_error_translation_and_repo_guard() -> None:
    """Domain submit exceptions map to semantic HTTP errors and blank repo URL fails closed."""
    for exc, expected_status, expected_code in (
        (DeliveryPayloadConflictError("conflict"), 409, "idempotency_conflict"),
        (TaskSubmissionValidationError("invalid"), 422, "validation_error"),
        (TemporalUnavailableError("down"), 503, "temporal_unavailable"),
    ):
        with pytest.raises(HTTPException) as http_exc:
            raise_http_for_bridge_submit_error(exc)
        assert http_exc.value.status_code == expected_status
        assert isinstance(http_exc.value.detail, dict)
        assert http_exc.value.detail["code"] == expected_code

    with pytest.raises(RuntimeError):
        raise_http_for_bridge_submit_error(RuntimeError("unexpected"))

    blank_cfg = SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={"dummy": "   "},
    )
    with pytest.raises(HTTPException) as denied:
        submit_bridge_task(
            BridgeSubmitTaskRequest(
                repo_key="dummy",
                task_text="Run check",
                idempotency_key="k1",
            ),
            principal=_principal("dummy"),
            system_config=blank_cfg,
            task_service=MagicMock(),
        )
    assert denied.value.status_code == 403
