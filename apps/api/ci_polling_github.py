"""GitHub REST helpers for CI polling."""

from __future__ import annotations

import json
import logging
import re
from http.client import HTTPMessage
from typing import IO, Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

logger = logging.getLogger(__name__)
API = "https://api.github.com"


class _SafeRedirectHandler(HTTPRedirectHandler):
    """Do not forward API credentials to a redirected log host."""

    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and urlparse(newurl).netloc != urlparse(req.full_url).netloc:
            redirected.remove_header("Authorization")
        return redirected


def _request(repo_spec: str, path: str, token: str) -> Request:
    owner, repository = repo_spec.split("/", 1)
    safe_repo = f"{quote(owner, safe='')}/{quote(repository, safe='')}"
    return Request(
        f"{API}/repos/{safe_repo}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Authorization": f"Bearer {token}",
            "User-Agent": "code-agent-ci-polling",
        },
    )


def _json_get(repo_spec: str, path: str, token: str) -> Any:
    request = _request(repo_spec, path, token)
    with urlopen(request, timeout=30) as response:  # noqa: S310 - fixed GitHub API host
        return json.load(response)


def fetch_pr_checks_rest(
    repo_spec: str, branch_name: str, token: str
) -> tuple[list[dict[str, str]] | None, bool]:
    """Fetch normalized check runs and commit statuses for an open PR."""
    if "/" not in repo_spec:
        return None, False
    owner, _ = repo_spec.split("/", 1)
    query = urlencode({"state": "open", "head": f"{owner}:{branch_name}"})
    try:
        prs = _json_get(repo_spec, f"pulls?{query}", token)
        if isinstance(prs, list) and not prs:
            return None, True
        if not isinstance(prs, list) or not prs or not isinstance(prs[0], dict):
            return None, False
        sha = (prs[0].get("head") or {}).get("sha")
        if not sha:
            return None, False
        runs = _json_get(repo_spec, f"commits/{quote(str(sha), safe='')}/check-runs", token)
        statuses = _json_get(repo_spec, f"commits/{quote(str(sha), safe='')}/status", token)
    except Exception as exc:
        logger.debug("Failed to fetch CI checks from GitHub", extra={"error": str(exc)})
        return None, False
    result: list[dict[str, str]] = []
    for run in runs.get("check_runs", []) if isinstance(runs, dict) else []:
        if not isinstance(run, dict):
            continue
        status = str(run.get("status") or "")
        conclusion = str(run.get("conclusion") or "").lower()
        state = (
            status.upper()
            if status != "completed"
            else {
                "success": "SUCCESS",
                "neutral": "SUCCESS",
                "skipped": "SUCCESS",
                "failure": "FAILURE",
                "timed_out": "FAILURE",
                "cancelled": "FAILURE",
                "action_required": "FAILURE",
                "startup_failure": "STARTUP_FAILURE",
            }.get(conclusion, conclusion.upper())
        )
        result.append(
            {
                "name": str(run.get("name") or ""),
                "state": state,
                "link": str(run.get("html_url") or ""),
            }
        )
    state_map = {"success": "SUCCESS", "failure": "FAILURE", "error": "ERROR", "pending": "PENDING"}
    for item in statuses.get("statuses", []) if isinstance(statuses, dict) else []:
        if isinstance(item, dict):
            state = str(item.get("state") or "").lower()
            result.append(
                {
                    "name": str(item.get("context") or ""),
                    "state": state_map.get(state, state.upper()),
                    "link": str(item.get("target_url") or ""),
                }
            )
    return result, False


def fetch_pr_state_rest(
    repo_spec: str,
    token: str,
    *,
    pr_number: int | None = None,
    branch_name: str | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Fetch normalized PR state (open, closed, merged, draft) from GitHub REST API."""
    if "/" not in repo_spec:
        return None, False
    owner, _ = repo_spec.split("/", 1)
    pr: dict[str, Any] | None = None
    try:
        if pr_number is not None:
            payload = _json_get(repo_spec, f"pulls/{int(pr_number)}", token)
            if not isinstance(payload, dict):
                return None, False
            pr = payload
        elif branch_name:
            query = urlencode({"state": "all", "head": f"{owner}:{branch_name}"})
            prs = _json_get(repo_spec, f"pulls?{query}", token)
            if isinstance(prs, list) and not prs:
                return None, True
            if not isinstance(prs, list) or not isinstance(prs[0], dict):
                return None, False
            pr = prs[0]
        else:
            return None, False
    except HTTPError as exc:
        if pr_number is not None and exc.code == 404:
            return None, True
        logger.debug("Failed to fetch PR state from GitHub", extra={"error": str(exc)})
        return None, False
    except Exception as exc:
        logger.debug("Failed to fetch PR state from GitHub", extra={"error": str(exc)})
        return None, False

    raw_state = str(pr.get("state") or "").lower()
    is_merged = bool(pr.get("merged")) or bool(pr.get("merged_at"))
    pr_state = "merged" if is_merged else (raw_state if raw_state in ("open", "closed") else None)
    pr_draft = bool(pr["draft"]) if "draft" in pr and pr["draft"] is not None else None
    raw_number = pr.get("number")
    number = (
        raw_number
        if isinstance(raw_number, int) and not isinstance(raw_number, bool)
        else pr_number
    )
    head_sha = (pr.get("head") or {}).get("sha") if isinstance(pr.get("head"), dict) else None
    return (
        {
            "pr_state": pr_state,
            "pr_draft": pr_draft,
            "pr_number": number,
            "head_sha": head_sha,
        },
        False,
    )


def _read_logs(repo_spec: str, path: str, token: str, limit_bytes: int) -> str | None:
    if limit_bytes <= 0:
        return ""
    request = _request(repo_spec, path, token)
    try:
        opener = build_opener(_SafeRedirectHandler)
        with opener.open(request, timeout=30) as response:  # noqa: S310 - fixed GitHub API host
            data = response.read()
        if len(data) > limit_bytes:
            data = data[-limit_bytes:]
        return data.decode("utf-8", errors="replace")
    except Exception as exc:
        logger.debug("Failed to fetch GitHub Actions logs", extra={"error": str(exc)})
        return None


def _failed_job_id(repo_spec: str, run_id: str, check: dict[str, Any], token: str) -> str | None:
    try:
        payload = _json_get(repo_spec, f"actions/runs/{quote(run_id, safe='')}/jobs", token)
    except Exception as exc:
        logger.debug("Failed to fetch GitHub Actions jobs", extra={"error": str(exc)})
        return None
    jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
    failed = [job for job in jobs if isinstance(job, dict) and job.get("conclusion") == "failure"]
    match = next((job for job in failed if job.get("name") == check.get("name")), None)
    chosen = match or (failed[0] if failed else None)
    return str(chosen["id"]) if chosen and chosen.get("id") is not None else None


def fetch_failed_job_logs_rest(
    repo_spec: str, head_sha: str, check: dict[str, Any], token: str, limit_bytes: int
) -> str | None:
    """Fetch failed Actions logs using a job, run, or commit lookup."""
    link = str(check.get("link") or "")
    job_match = re.search(r"/job/(\d+)", link)
    if job_match:
        return _read_logs(repo_spec, f"actions/jobs/{job_match.group(1)}/logs", token, limit_bytes)
    run_match = re.search(r"/runs/(\d+)", link)
    run_id = run_match.group(1) if run_match else None
    if run_id:
        job_id = _failed_job_id(repo_spec, run_id, check, token)
        return (
            _read_logs(repo_spec, f"actions/jobs/{job_id}/logs", token, limit_bytes)
            if job_id
            else None
        )
    try:
        runs = _json_get(repo_spec, f"actions/runs?{urlencode({'head_sha': head_sha})}", token)
    except Exception as exc:
        logger.debug("Failed to locate GitHub Actions run", extra={"error": str(exc)})
        return None
    items = runs.get("workflow_runs", []) if isinstance(runs, dict) else []
    failed_runs = [
        run for run in items if isinstance(run, dict) and run.get("conclusion") == "failure"
    ]
    run = next((r for r in failed_runs if r.get("name") == check.get("name")), None)
    run = run or (failed_runs[0] if failed_runs else None)
    if not run or run.get("id") is None:
        return None
    job_id = _failed_job_id(repo_spec, str(run["id"]), check, token)
    return (
        _read_logs(repo_spec, f"actions/jobs/{job_id}/logs", token, limit_bytes) if job_id else None
    )
