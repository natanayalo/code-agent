"""Unit tests for M32-2 safe bridge task observation, redaction, and time intervals."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from apps.api.bridge_observation import (
    BRIDGE_TASK_SCHEMA_VERSION,
    OPERATOR_TIMEZONE_NAME,
    SafeTaskSummary,
    project_safe_task_detail,
    project_safe_task_summary,
    resolve_asia_jerusalem_day_bounds,
    resolve_authorized_repo_url_map,
    resolve_task_time_filters,
)
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from privacy.redaction import (
    PRIVATE_TAG_REPLACEMENT,
    mask_embedded_credentials,
    sanitize_untrusted_prose,
)
from repositories import BridgeObservedTaskRecord


def _principal(*repos: str) -> ClientPrincipal:
    return ClientPrincipal(
        token_id="tok-1",
        client_id="hermes-assistant",
        scopes=frozenset({"tasks:read"}),
        repo_keys=frozenset(repos),
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )


def _system_config() -> SystemConfig:
    return SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={
            "dummy": "https://github.com/org/dummy.git",
            "alpha": "https://github.com/org/alpha.git",
            "dup-a": "https://example.com/shared.git",
            "dup-b": "https://example.com/shared",
        },
    )


def _sample_record(**overrides: object) -> BridgeObservedTaskRecord:
    base = BridgeObservedTaskRecord(
        task_id="task-123",
        repo_url="https://github.com/org/dummy.git",
        branch="feat/bridge",
        status="failed",
        chosen_worker="codex",
        chosen_profile="default",
        runtime_mode="cli",
        orchestration_runtime="temporal",
        attempt_count=2,
        created_at=datetime(2026, 7, 1, 21, 15, tzinfo=UTC),
        updated_at=datetime(2026, 7, 1, 21, 20, tzinfo=UTC),
        last_error="Failed with token=catok_tok1.secretvalue123 <private>secret_note</private>",
        approval_required_flag=True,
        approval_meta={
            "status": "pending",
            "approval_type": "destructive_change",
            "reason": "Needs signoff for https://bot:topsecretpw@github.com/org/dummy.git",
        },
        latest_run_worker="codex",
        latest_run_status="failure",
        latest_run_summary=(
            "Tests failed; Bearer catok_abc.def4567890123 and <private>raw_pii</private>"
        ),
        latest_run_verifier_meta={
            "passed": False,
            "status": "failed",
            "failure_kind": "test_regression",
            "summary": "2 pytest assertions failed",
        },
        latest_run_requested_permission=None,
        latest_run_started_at=datetime(2026, 7, 1, 21, 16, tzinfo=UTC),
        latest_run_finished_at=datetime(2026, 7, 1, 21, 19, tzinfo=UTC),
        pending_interaction_count=1,
        pending_approval_count=1,
        pending_approval_type="permission",
        pending_approval_reason="Fallback reason",
        failed_node_kind=None,
        failure_event_type=None,
        failure_event_kind=None,
        failure_event_hint=None,
        failure_event_message=None,
    )
    return BridgeObservedTaskRecord(**{**base.__dict__, **overrides})


def test_mask_embedded_credentials_and_sanitize_untrusted_prose() -> None:
    """Private tags, credentials, control chars, and oversized prose are scrubbed and bounded."""
    jwt_token = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NSJ9", "signature_abcdef123456"])
    gh_token = "ghp_" + ("A1b2C3d4E5" * 3)
    sk_token = "sk-proj-" + "1234567890abcdef1234"
    raw = (
        f"Authorization: Bearer abc_def_123 <private>secret_user_note</private> "
        f"Bearer {jwt_token} {gh_token} "
        f"api_key='{sk_token}' "
        f"https://alice:hunter2@example.com/repo.git "
        f"tok={'catok_' + 'id12.secretpart999'} "
        "\x00\u202e\nmultiline\t   prose "
        f"{'word ' * 30}"
        "<private>unclosed_secret_tail"
    )
    sanitized = sanitize_untrusted_prose(raw, max_chars=260)
    assert sanitized is not None
    assert len(sanitized) <= 260
    assert sanitized.endswith(" [truncated]")
    for leaked in (
        "secret_user_note",
        jwt_token,
        gh_token,
        sk_token,
        "hunter2",
        "catok_id12.secretpart999",
        "unclosed_secret_tail",
        "abc_def_123",
        "\x00",
        "\u202e",
    ):
        assert leaked not in sanitized
    assert PRIVATE_TAG_REPLACEMENT in sanitized
    assert "[REDACTED]" in sanitized

    # Plain prose word "bearer" is not falsely scrubbed; PEM blocks are masked.
    assert "bearer check ok" == mask_embedded_credentials("bearer check ok")
    pem_begin = "-----BEGIN RSA " + "PRIVATE KEY-----"
    pem_end = "-----END RSA " + "PRIVATE KEY-----"
    pem = f"oops {pem_begin}\nMIIEowIBAAK\n{pem_end} end"
    assert "MIIEowIBAAK" not in mask_embedded_credentials(pem)
    assert sanitize_untrusted_prose("   \n\t  ") is None
    assert sanitize_untrusted_prose(None) is None
    assert sanitize_untrusted_prose("abcdefghij", max_chars=5) == "abcde"
    with pytest.raises(ValueError, match="max_chars must be positive"):
        sanitize_untrusted_prose("ok", max_chars=0)


def test_asia_jerusalem_today_bounds_across_seasons_and_dst() -> None:
    """'today' resolves to exact Asia/Jerusalem midnight converted cleanly to UTC."""
    # Summer IDT (UTC+3): 2026-07-01 21:30Z is already 2026-07-02 00:30 Asia/Jerusalem.
    start, end = resolve_asia_jerusalem_day_bounds(datetime(2026, 7, 1, 21, 30, tzinfo=UTC))
    assert start == datetime(2026, 7, 1, 21, 0, tzinfo=UTC)
    assert end == datetime(2026, 7, 2, 21, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=24)

    # Winter IST (UTC+2): 2026-01-15 21:30Z is still 2026-01-15 23:30 Asia/Jerusalem.
    w_start, w_end = resolve_asia_jerusalem_day_bounds(datetime(2026, 1, 15, 21, 30, tzinfo=UTC))
    assert w_start == datetime(2026, 1, 14, 22, 0, tzinfo=UTC)
    assert w_end == datetime(2026, 1, 15, 22, 0, tzinfo=UTC)

    # DST transitions in Asia/Jerusalem (23h spring-forward day, 25h fall-back day).
    spring_start, spring_end = resolve_asia_jerusalem_day_bounds(
        datetime(2026, 3, 27, 10, 0, tzinfo=UTC)
    )
    assert spring_end - spring_start == timedelta(hours=23)

    fall_start, fall_end = resolve_asia_jerusalem_day_bounds(
        datetime(2026, 10, 25, 10, 0, tzinfo=UTC)
    )
    assert fall_end - fall_start == timedelta(hours=25)


def test_resolve_task_time_filters_validation() -> None:
    """Interval filters require timezone-aware timestamps and reject conflicting bounds."""
    resolved = resolve_task_time_filters(
        created_after=datetime(2026, 7, 1, 0, 0, tzinfo=ZoneInfo(OPERATOR_TIMEZONE_NAME)),
        created_before=datetime(2026, 7, 2, 0, 0, tzinfo=ZoneInfo(OPERATOR_TIMEZONE_NAME)),
    )
    assert resolved.created_after == datetime(2026, 6, 30, 21, 0, tzinfo=UTC)
    assert resolved.created_before == datetime(2026, 7, 1, 21, 0, tzinfo=UTC)

    today_updated = resolve_task_time_filters(
        time_window="today",
        time_field="updated_at",
        now=datetime(2026, 7, 1, 21, 30, tzinfo=UTC),
    )
    assert today_updated.updated_after == datetime(2026, 7, 1, 21, 0, tzinfo=UTC)
    assert today_updated.created_after is None

    with pytest.raises(ValueError, match="timezone-aware"):
        resolve_task_time_filters(created_after=datetime(2026, 7, 1, 12, 0))
    with pytest.raises(ValueError, match="earlier than or equal"):
        resolve_task_time_filters(
            created_after=datetime(2026, 7, 2, tzinfo=UTC),
            created_before=datetime(2026, 7, 1, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="Cannot combine time_window='today'"):
        resolve_task_time_filters(
            time_window="today",
            created_after=datetime(2026, 7, 1, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="Cannot combine time_window='today'"):
        resolve_task_time_filters(
            time_window="today",
            time_field="updated_at",
            updated_before=datetime(2026, 7, 2, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="updated_after must be earlier"):
        resolve_task_time_filters(
            updated_after=datetime(2026, 7, 2, tzinfo=UTC),
            updated_before=datetime(2026, 7, 1, tzinfo=UTC),
        )


def test_empty_repo_config_and_pending_interaction_approval_fallback() -> None:
    """Blank URLs, missing authorized repos, and pending approvals resolve safely."""
    cfg_with_blank = SystemConfig(
        default_image="code-agent-worker",
        workspace_root="/tmp/workspaces",
        allowed_repos={"dummy": "   "},
    )
    mapping, _ = resolve_authorized_repo_url_map(
        principal=_principal("dummy"), system_config=cfg_with_blank
    )
    assert mapping == {}

    none_cfg, _ = resolve_authorized_repo_url_map(
        principal=_principal("not-configured"), system_config=_system_config()
    )
    assert none_cfg == {}

    pending_fallback = project_safe_task_summary(
        _sample_record(
            status="pending",
            latest_run_status="success",
            latest_run_verifier_meta=None,
            approval_required_flag=False,
            approval_meta=None,
            pending_approval_count=1,
            pending_approval_type="permission",
            pending_approval_reason="Need network",
        ),
        repo_key="dummy",
    )
    assert pending_fallback.approval.required is True
    assert pending_fallback.approval.status == "pending"
    assert pending_fallback.approval.approval_type == "permission"
    assert pending_fallback.approval.reason == "Need network"


def test_resolve_authorized_repo_url_map_fail_closed_and_alias_safety() -> None:
    """Authorized repo map excludes ungranted/colliding aliases and enforces repo scope."""
    cfg = _system_config()
    mapping, selected = resolve_authorized_repo_url_map(
        principal=_principal("dummy", "dup-a", "missing-in-config"),
        system_config=cfg,
    )
    assert selected is None
    assert mapping["https://github.com/org/dummy.git"] == "dummy"
    assert mapping["https://github.com/org/dummy"] == "dummy"
    assert mapping["https://example.com/shared.git"] == "dup-a"
    # Colliding normalized alias belongs to both dup-a and dup-b, so do not steal dup-b's URL.
    assert "https://example.com/shared" not in mapping
    assert "https://github.com/org/alpha.git" not in mapping

    with pytest.raises(HTTPException) as blank_exc:
        resolve_authorized_repo_url_map(
            principal=_principal("dummy"), system_config=cfg, repo_key="   "
        )
    assert blank_exc.value.status_code == 422

    with pytest.raises(HTTPException) as denied_exc:
        resolve_authorized_repo_url_map(
            principal=_principal("dummy"), system_config=cfg, repo_key="alpha"
        )
    assert denied_exc.value.status_code == 403


def test_projection_allowlist_redaction_and_failure_precedence() -> None:
    """Safe summary/detail models enforce allowlist, untrusted markers, and failure taxonomy."""
    rec = _sample_record()
    summary = project_safe_task_summary(rec, repo_key="dummy")
    detail = project_safe_task_detail(rec, repo_key="dummy")

    assert summary.schema_version == BRIDGE_TASK_SCHEMA_VERSION
    assert summary.prose_trust == "untrusted_external"
    assert detail.attempt_count == 2
    assert detail.has_verifier_report is True
    assert summary.approval.required is True
    assert summary.approval.status == "pending"
    assert "topsecretpw" not in (summary.approval.reason or "")
    assert summary.failure is not None
    assert summary.failure.failure_kind == "test_regression"
    assert summary.failure.source == "verifier"
    assert summary.failure.next_action_hint == "inspect_test_failures"

    payload_text = json.dumps(detail.model_dump(mode="json"))
    for secret in ("secretvalue123", "secret_note", "def4567890123", "raw_pii", "topsecretpw"):
        assert secret not in payload_text
    for forbidden_key in (
        "repo_url",
        "trace_id",
        "trace_url",
        "workspace_id",
        "commands_run",
        "artifact_index",
        "artifacts",
        "files_changed",
        "task_spec",
        "execution_plan",
        "delivery_metadata",
        "callback_url",
    ):
        assert forbidden_key not in detail.model_dump()

    with pytest.raises(ValidationError):
        SafeTaskSummary.model_validate({**summary.model_dump(), "trace_url": "http://phoenix"})

    # Test alternative failure sources cleanly.
    node_fail = project_safe_task_summary(
        _sample_record(
            latest_run_verifier_meta=None,
            failed_node_kind="timeout",
            approval_meta=None,
            pending_approval_count=0,
        ),
        repo_key="dummy",
    )
    assert node_fail.failure is not None
    assert node_fail.failure.source == "worker_node"
    assert node_fail.failure.failure_kind == "timeout"
    assert node_fail.failure.next_action_hint == "inspect_workspace_artifacts"

    completed = project_safe_task_summary(
        _sample_record(
            status="completed",
            latest_run_status="success",
            latest_run_verifier_meta={"passed": True, "summary": "All good"},
            last_error=None,
            approval_required_flag=False,
            approval_meta=None,
            pending_approval_count=0,
        ),
        repo_key="dummy",
    )
    assert completed.failure is None
    assert completed.approval.required is False


@pytest.mark.parametrize(
    ("overrides", "expected_kind", "expected_source", "expected_hint"),
    [
        (
            {
                "latest_run_verifier_meta": None,
                "failed_node_kind": None,
                "failure_event_kind": "auth_error",
                "failure_event_hint": None,
                "failure_event_message": "Auth failed password='supersecret'",
                "last_error": None,
            },
            "auth_error",
            "timeline",
            "fix_provider_prerequisites",
        ),
        (
            {
                "latest_run_verifier_meta": None,
                "failed_node_kind": None,
                "failure_event_kind": None,
                "approval_meta": {"status": "rejected"},
            },
            "approval_rejected",
            "task",
            "review_rejected_approval",
        ),
        (
            {
                "latest_run_verifier_meta": None,
                "failed_node_kind": None,
                "failure_event_kind": None,
                "latest_run_requested_permission": "network",
            },
            "permission_denied",
            "worker_run",
            "request_higher_permission",
        ),
        (
            {
                "latest_run_verifier_meta": None,
                "failed_node_kind": None,
                "failure_event_kind": None,
                "failure_event_type": "infra_failure",
            },
            "sandbox_infra",
            "timeline",
            "inspect_worker_configuration",
        ),
        (
            {
                "latest_run_verifier_meta": None,
                "failed_node_kind": None,
                "failure_event_kind": None,
                "failure_event_type": "delivery_failed",
            },
            "incomplete_delivery",
            "timeline",
            "inspect_delivery_status",
        ),
        (
            {
                "latest_run_verifier_meta": None,
                "failed_node_kind": None,
                "failure_event_kind": None,
                "failure_event_type": "worker_failed",
            },
            "unknown",
            "worker_run",
            None,
        ),
    ],
)
def test_failure_precedence_all_sources(
    overrides: dict[str, object],
    expected_kind: str,
    expected_source: str,
    expected_hint: str | None,
) -> None:
    """Structured failure projection resolves kind, source, and hints without leakage."""
    base_overrides: dict[str, object] = {
        "approval_meta": None,
        "pending_approval_count": 0,
        "latest_run_requested_permission": None,
        **overrides,
    }
    projected = project_safe_task_summary(_sample_record(**base_overrides), repo_key="dummy")
    assert projected.failure is not None
    assert projected.failure.failure_kind == expected_kind
    assert projected.failure.source == expected_source
    assert projected.failure.next_action_hint == expected_hint
    assert "supersecret" not in (projected.failure.error_summary or "")


def test_verifier_summary_fallback_without_worker_summary() -> None:
    """Verifier summary safely backs result_summary when worker summary is empty."""
    projected = project_safe_task_summary(
        _sample_record(
            latest_run_summary=None,
            latest_run_verifier_meta={"passed": True, "summary": "Fallback verifier note"},
            status="completed",
            latest_run_status="success",
            last_error=None,
            approval_meta=None,
            pending_approval_count=0,
        ),
        repo_key="dummy",
    )
    assert projected.result_summary == "Fallback verifier note"
    assert projected.failure is None


def test_completed_task_suppresses_stale_failure_and_sanitizes_jsonb_hint() -> None:
    """Completed tasks drop prior failure context and sanitize JSONB next_action_hint values."""
    completed_with_stale = project_safe_task_summary(
        _sample_record(
            status="completed",
            latest_run_status="success",
            latest_run_verifier_meta={"passed": True, "summary": "Retried cleanly"},
            failed_node_kind="timeout",
            failure_event_type="task_failed",
            failure_event_kind="timeout",
            failure_event_hint="old_hint",
            failure_event_message="Old failure from attempt 1",
            last_error="Old failure",
            approval_meta=None,
            pending_approval_count=0,
        ),
        repo_key="dummy",
    )
    assert completed_with_stale.failure is None
    assert "failure.next_action_hint" in completed_with_stale.untrusted_fields

    secret_val = "secret_" + "value_123"
    hint_input = f"inspect <private>hidden</private> {'tok' + 'en='}{secret_val} " + ("x" * 140)
    failed_with_dirty_hint = project_safe_task_summary(
        _sample_record(
            status="failed",
            latest_run_verifier_meta={
                "passed": False,
                "failure_kind": "provider_error",
                "next_action_hint": hint_input,
            },
            approval_meta=None,
            pending_approval_count=0,
        ),
        repo_key="dummy",
    )
    assert failed_with_dirty_hint.failure is not None
    hint = failed_with_dirty_hint.failure.next_action_hint
    assert hint is not None
    assert len(hint) <= 128
    assert hint.endswith(" [truncated]")
    assert "hidden" not in hint
    assert secret_val not in hint
    assert "[redacted-private]" in hint
