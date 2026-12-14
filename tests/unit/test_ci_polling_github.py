"""Mocked HTTP coverage for the CI polling GitHub REST helpers."""

from __future__ import annotations

import io
import json
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from apps.api import ci_polling_github as github


def response(payload):
    return io.BytesIO(json.dumps(payload).encode())


def test_fetch_pr_checks_normalizes_check_runs_and_statuses():
    payloads = [
        [{"head": {"sha": "abc"}}],
        {
            "check_runs": [
                {"name": "build", "status": "completed", "conclusion": "neutral", "html_url": "u"},
                {"name": "live", "status": "in_progress", "html_url": "v"},
                {"name": "broken", "status": "completed", "conclusion": "startup_failure"},
            ]
        },
        {"statuses": [{"context": "lint", "state": "failure", "target_url": "w"}]},
    ]
    with patch.object(github, "urlopen", side_effect=[response(p) for p in payloads]) as call:
        checks, missing = github.fetch_pr_checks_rest("org/repo", "feature/a", "token")
    assert not missing
    assert checks == [
        {"name": "build", "state": "SUCCESS", "link": "u"},
        {"name": "live", "state": "IN_PROGRESS", "link": "v"},
        {"name": "broken", "state": "STARTUP_FAILURE", "link": ""},
        {"name": "lint", "state": "FAILURE", "link": "w"},
    ]
    assert "head=org%3Afeature%2Fa" in call.call_args_list[0].args[0].full_url


def test_no_open_pull_request_reports_not_found():
    with patch.object(github, "urlopen", return_value=response([])):
        assert github.fetch_pr_checks_rest("org/repo", "main", "token") == (None, True)


def test_direct_job_link_fetches_logs_and_truncates_bytes():
    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.read.return_value = b"0123456789"
    with patch.object(github, "build_opener", return_value=opener):
        result = github.fetch_failed_job_logs_rest(
            "org/repo", "sha", {"link": "https://github.com/org/repo/job/42"}, "token", 4
        )
    assert result == "6789"
    assert opener.open.call_args.args[0].full_url.endswith("actions/jobs/42/logs")


def test_run_link_selects_matching_failed_job_or_first_failed_fallback():
    for expected in (2, 1):
        jobs = {
            "jobs": [
                {"id": 1, "name": "first", "conclusion": "failure"},
                {"id": 2, "name": "target" if expected == 2 else "other", "conclusion": "failure"},
            ]
        }
        with (
            patch.object(github, "_json_get", return_value=jobs),
            patch.object(github, "_read_logs", return_value="logs") as read,
        ):
            result = github.fetch_failed_job_logs_rest(
                "org/repo", "sha", {"name": "target", "link": "/runs/9"}, "token", 20
            )
        assert result == "logs"
        assert read.call_args.args[1] == f"actions/jobs/{expected}/logs"


def test_head_sha_lookup_finds_failed_run_then_job():
    with (
        patch.object(
            github,
            "_json_get",
            side_effect=[
                {"workflow_runs": [{"id": 7, "name": "workflow", "conclusion": "failure"}]},
                {"jobs": [{"id": 8, "name": "job", "conclusion": "failure"}]},
            ],
        ),
        patch.object(github, "_read_logs", return_value="logs") as read,
    ):
        result = github.fetch_failed_job_logs_rest(
            "org/repo", "sha", {"name": "workflow"}, "token", 20
        )
    assert result == "logs"
    assert read.call_args.args[1] == "actions/jobs/8/logs"


def test_nonpositive_limit_returns_empty_without_request():
    with patch.object(github, "urlopen") as request:
        assert (
            github.fetch_failed_job_logs_rest("org/repo", "sha", {"link": "/job/1"}, "token", 0)
            == ""
        )
    request.assert_not_called()


def test_fetch_pr_state_rest_by_pr_number_merged():
    payload = {
        "number": 42,
        "state": "closed",
        "merged": True,
        "merged_at": "2026-12-01T10:00:00Z",
        "draft": False,
        "head": {"sha": "abc123"},
    }
    with patch.object(github, "urlopen", return_value=response(payload)) as call:
        pr_info, not_found = github.fetch_pr_state_rest("org/repo", "token", pr_number=42)
    assert not not_found
    assert pr_info == {
        "pr_state": "merged",
        "pr_draft": False,
        "pr_number": 42,
        "head_sha": "abc123",
    }
    assert call.call_args.args[0].full_url.endswith("/repos/org/repo/pulls/42")


def test_fetch_pr_state_rest_by_pr_number_closed_unmerged():
    payload = {
        "number": 17,
        "state": "closed",
        "merged": False,
        "merged_at": None,
        "draft": True,
        "head": {"sha": "def456"},
    }
    with patch.object(github, "urlopen", return_value=response(payload)):
        pr_info, not_found = github.fetch_pr_state_rest("org/repo", "token", pr_number=17)
    assert not not_found
    assert pr_info == {
        "pr_state": "closed",
        "pr_draft": True,
        "pr_number": 17,
        "head_sha": "def456",
    }


def test_fetch_pr_state_rest_by_branch_merged_and_empty():
    merged_list = [
        {
            "number": 9,
            "state": "closed",
            "merged_at": "2026-12-02T00:00:00Z",
            "draft": False,
            "head": {"sha": "sha9"},
        }
    ]
    with patch.object(github, "urlopen", return_value=response(merged_list)) as call:
        pr_info, not_found = github.fetch_pr_state_rest(
            "org/repo", "token", branch_name="feature/x"
        )
    assert not not_found
    assert pr_info == {
        "pr_state": "merged",
        "pr_draft": False,
        "pr_number": 9,
        "head_sha": "sha9",
    }
    url = call.call_args.args[0].full_url
    assert "state=all" in url
    assert "head=org%3Afeature%2Fx" in url

    with patch.object(github, "urlopen", return_value=response([])):
        assert github.fetch_pr_state_rest("org/repo", "token", branch_name="missing") == (
            None,
            True,
        )


def test_fetch_pr_state_rest_404_and_invalid_repo():
    err = HTTPError(
        url="https://api.github.com/repos/org/repo/pulls/999",
        code=404,
        msg="Not Found",
        hdrs=None,  # type: ignore[arg-type]
        fp=None,
    )
    with patch.object(github, "urlopen", side_effect=err):
        assert github.fetch_pr_state_rest("org/repo", "token", pr_number=999) == (None, True)
    assert github.fetch_pr_state_rest("invalid-repo", "token", pr_number=1) == (None, False)
