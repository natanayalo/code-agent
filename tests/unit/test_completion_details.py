from __future__ import annotations

import pytest

from privacy.completion import (
    build_completion_details,
    draft_pr_url,
    independent_review_verdict,
    select_test_verdict,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/other/repo/pull/3",
        "https://user:password@github.com/org/repo/pull/3",
        "https://github.com/org/repo/pull/3?token=abc",
        "https://github.com.example.net/org/repo/pull/3",
        "https://github.com/org/repo/pull/3/files",
    ],
)
def test_completion_only_links_to_the_authorized_github_pull_request(url: str) -> None:
    assert (
        build_completion_details(
            repo_spec="org/repo",
            pr_url=url,
            files_changed=(),
            test_verdict=None,
            review_verdict=None,
        ).pr_url
        is None
    )


def test_completion_limits_paths_and_retains_typed_verdicts() -> None:
    url = "https://github.com/ORG/Repo/pull/3"
    assert draft_pr_url({"delivery_mode": "draft_pr", "pr_draft": True, "pr_url": url}) == url
    assert draft_pr_url({"delivery_mode": "branch", "pr_draft": True, "pr_url": url}) is None
    assert draft_pr_url({"delivery_mode": "draft_pr", "pr_draft": False, "pr_url": url}) is None
    assert draft_pr_url({"delivery_mode": "draft_pr", "pr_draft": True, "pr_url": 3}) is None
    files = [f"src/module {i}.py" for i in range(7)]
    details = build_completion_details(
        repo_spec="org/repo",
        pr_url=url,
        files_changed=[
            None,
            "/workspace/private.py",
            "../parent.py",
            "src/hide\n.py",
            "src/ghp_" + "s" * 30 + ".py",
            "x" * 121,
            files[0],
            *files,
        ],
        test_verdict=select_test_verdict([{"label": "tests", "status": "failed"}]),
        review_verdict=independent_review_verdict(
            [
                {"artifact_type": "review_result", "artifact_metadata": {"review_result": {}}},
                {
                    "artifact_type": "independent_review_result",
                    "artifact_metadata": {"independent_review_result": {"outcome": "no_findings"}},
                },
            ]
        ),
    )
    assert details.pr_url == url
    assert details.changed_files == tuple(files[:5])
    assert details.test_verdict == "failed"
    assert details.review_verdict == "no_findings"


def test_completion_ignores_missing_or_non_allowlisted_verdicts() -> None:
    assert select_test_verdict([None, {"label": "tests", "status": "success"}]) is None
    assert independent_review_verdict([{"artifact_type": "independent_review_result"}]) is None
