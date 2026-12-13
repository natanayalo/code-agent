"""Safe delivery evidence for operator-facing completion messages."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal, cast

from privacy.redaction import sanitize_untrusted_prose

TestVerdict = Literal["passed", "failed", "warning"]
ReviewVerdict = Literal["no_findings", "findings"]

_MAX_CHANGED_FILES = 5
_MAX_CHANGED_PATH_CHARS = 120
_GITHUB_PULL_URL = re.compile(
    r"https://github\.com/(?P<repo>[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100})"
    r"/pull/[1-9][0-9]{0,19}"
)
_REPO_RELATIVE_PATH = re.compile(r"[A-Za-z0-9_@+. -]+(?:/[A-Za-z0-9_@+. -]+)*")


@dataclass(frozen=True)
class CompletionDetails:
    """Bounded public projection of terminal task evidence."""

    pr_url: str | None
    changed_files: tuple[str, ...]
    test_verdict: TestVerdict | None
    review_verdict: ReviewVerdict | None


def draft_pr_url(delivery: Mapping[str, object] | None) -> str | None:
    """Select the link field from recorded draft delivery metadata."""
    if not isinstance(delivery, Mapping) or delivery.get("delivery_mode") != "draft_pr":
        return None
    url = delivery.get("pr_url")
    return url if delivery.get("pr_draft") is True and isinstance(url, str) else None


def select_test_verdict(items: Iterable[object]) -> TestVerdict | None:
    for item in items:
        if isinstance(item, Mapping) and item.get("label") == "tests":
            status = item.get("status")
            if status in ("passed", "failed", "warning"):
                return cast(TestVerdict, status)
    return None


def independent_review_verdict(artifact_index: Iterable[object]) -> ReviewVerdict | None:
    """Project only the independent review outcome from the persisted run."""
    key = "independent_review_result"
    for entry in artifact_index:
        if not isinstance(entry, Mapping) or entry.get("artifact_type") != key:
            continue
        metadata = entry.get("artifact_metadata")
        result = metadata.get(key) if isinstance(metadata, Mapping) else None
        outcome = result.get("outcome") if isinstance(result, Mapping) else None
        if outcome in ("findings", "no_findings"):
            return cast(ReviewVerdict, outcome)
    return None


def _changed_paths(files: Iterable[object]) -> tuple[str, ...]:
    paths: dict[str, None] = {}
    for path in files:
        if not isinstance(path, str) or len(path) > _MAX_CHANGED_PATH_CHARS:
            continue
        if not _REPO_RELATIVE_PATH.fullmatch(path) or {".", ".."}.intersection(path.split("/")):
            continue
        if sanitize_untrusted_prose(path, max_chars=_MAX_CHANGED_PATH_CHARS) != path:
            continue
        paths[path] = None
        if len(paths) == _MAX_CHANGED_FILES:
            break
    return tuple(paths)


def build_completion_details(
    *,
    repo_spec: str | None,
    pr_url: str | None,
    files_changed: Iterable[object],
    test_verdict: TestVerdict | None,
    review_verdict: ReviewVerdict | None,
) -> CompletionDetails:
    match = _GITHUB_PULL_URL.fullmatch(pr_url) if pr_url else None
    scoped_url = pr_url if match and match["repo"].lower() == (repo_spec or "").lower() else None
    return CompletionDetails(
        scoped_url, _changed_paths(files_changed), test_verdict, review_verdict
    )
