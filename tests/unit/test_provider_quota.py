"""Unit tests for read-only Antigravity and Codex subscription quota snapshots."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from workers.provider_quota import (
    capture_antigravity_quota,
    capture_codex_quota,
    parse_antigravity_quota_output,
    parse_codex_rate_limits_response,
)


def test_parse_antigravity_quota_output_preserves_zero_and_skips_disabled() -> None:
    raw = (
        "Gemini Models\tWeekly Limit Remaining\t56%\t2026-12-26T21:55:29Z\n"
        "Gemini Models\tFive Hour Limit Remaining\t87%\t2026-12-21T17:13:12Z\n"
        "Claude and GPT models\tWeekly Limit Remaining\t0%\t2026-12-25T22:17:02Z\n"
        "Claude and GPT models\tFive Hour Limit Remaining\tdisabled\t\n"
    )
    snap = parse_antigravity_quota_output(raw)
    assert snap.status == "ok"
    assert snap.provider == "antigravity"
    assert len(snap.windows) == 3
    weekly = snap.windows[0]
    assert weekly.bucket == "Gemini Models"
    assert weekly.window_kind == "weekly"
    assert weekly.remaining_percent == 56.0
    assert weekly.used_percent == 44.0
    assert weekly.resets_at == "2026-12-26T21:55:29Z"
    assert snap.windows[1].window_kind == "five_hour"
    assert snap.windows[1].remaining_percent == 87.0
    assert snap.windows[2].remaining_percent == 0.0
    assert snap.windows[2].used_percent == 100.0


def test_parse_antigravity_quota_output_empty_returns_unavailable() -> None:
    snap = parse_antigravity_quota_output("no quota rows here\n")
    assert snap.status == "unavailable"
    assert snap.reason == "empty_or_unrecognized_output"


def test_parse_codex_rate_limits_response_strips_account_id() -> None:
    payload = {
        "id": 2,
        "result": {
            "accountId": "secret-account-id",
            "rateLimits": {
                "limitId": "codex",
                "planType": "plus",
                "primary": {"usedPercent": 3, "windowDurationMins": 300, "resetsAt": 1797877996},
                "secondary": {
                    "usedPercent": 1,
                    "windowDurationMins": 10080,
                    "resetsAt": 1798349462,
                },
            },
        },
    }
    snap = parse_codex_rate_limits_response(payload)
    assert snap.status == "ok"
    assert snap.plan_type == "plus"
    assert len(snap.windows) == 2
    assert snap.windows[0].window_kind == "five_hour"
    assert snap.windows[0].remaining_percent == 97.0
    assert snap.windows[0].used_percent == 3.0
    assert snap.windows[1].window_kind == "weekly"
    assert snap.windows[1].remaining_percent == 99.0
    assert snap.windows[1].used_percent == 1.0
    assert "secret-account-id" not in snap.model_dump_json()


def test_collectors_degrade_gracefully_when_cli_or_auth_missing(tmp_path: Path) -> None:
    with patch("workers.provider_quota.subprocess.run", side_effect=FileNotFoundError):
        agy = capture_antigravity_quota(cli_bin="missing-agy")
    assert agy.status == "unavailable"
    assert agy.reason == "cli_not_found"

    missing_auth = tmp_path / "does-not-exist.json"
    with patch.dict("os.environ", {"CODEX_HOME": str(tmp_path)}, clear=False):
        codex = capture_codex_quota(auth_file=missing_auth)
    assert codex.status == "unavailable"
    assert codex.reason == "auth_not_mounted"
