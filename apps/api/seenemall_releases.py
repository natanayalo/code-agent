"""Read the recent SeenemAll release workflow runs using its GitHub App."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, Field, StringConstraints

from orchestrator.github_app_tokens import resolve_github_app_installation_token

REPOSITORY = "natanayalo/SeenemAll"
WORKFLOW = ".github/workflows/release.yml"
ENVIRONMENT = "seenemall-production"
ReleaseStage = Literal["building", "awaiting_approval", "ready", "unavailable"]


class _GitHubRepository(BaseModel):
    full_name: str


class _GitHubRun(BaseModel):
    id: Annotated[int, Field(strict=True, gt=0, lt=10**18)]
    head_sha: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]
    created_at: datetime
    repository: _GitHubRepository
    head_repository: _GitHubRepository | None
    head_branch: str
    event: str
    path: str
    status: str
    conclusion: str | None
    run_attempt: int

    def is_release(self) -> bool:
        return (
            self.repository.full_name == REPOSITORY
            and self.head_repository is not None
            and self.head_repository.full_name == REPOSITORY
            and self.head_branch == "master"
            and self.event == "workflow_dispatch"
            and self.path.split("@", 1)[0] == WORKFLOW
        )


class _GitHubRuns(BaseModel):
    workflow_runs: list[_GitHubRun]


class SeenemAllRelease(BaseModel):
    """Release metadata safe to display to the dashboard operator."""

    run_id: str
    commit: str
    created_at: datetime
    stage: ReleaseStage


def _stage(client: httpx.Client, run: _GitHubRun) -> ReleaseStage:
    if run.run_attempt != 1:
        return "unavailable"
    if run.status == "completed":
        if run.conclusion != "success":
            return "unavailable"
        response = client.get(f"actions/runs/{run.id}/approvals")
        response.raise_for_status()
        if any(
            review.get("state") == "approved"
            and (review.get("user") or {}).get("login") == "natanayalo"
            and any(env.get("name") == ENVIRONMENT for env in review.get("environments", []))
            for review in response.json()
        ):
            return "ready"
        return "unavailable"
    if run.status in {"waiting", "pending", "action_required", "in_progress"}:
        response = client.get(f"actions/runs/{run.id}/pending_deployments")
        response.raise_for_status()
        if any(item.get("environment", {}).get("name") == ENVIRONMENT for item in response.json()):
            return "awaiting_approval"
    return "building"


def seenemall_github_client() -> httpx.Client:
    """Use the repository's App installation for dashboard operations."""
    token = resolve_github_app_installation_token(repo_spec=REPOSITORY)
    if not token:
        raise RuntimeError("SeenemAll GitHub App is unavailable")
    return httpx.Client(
        base_url=f"https://api.github.com/repos/{REPOSITORY}/",
        timeout=8.0,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )


def fetch_seenemall_releases() -> list[SeenemAllRelease]:
    """Fetch up to five manual workflow runs. The host verifies each deployment."""
    with seenemall_github_client() as client:
        response = client.get(
            "actions/workflows/release.yml/runs",
            params={"branch": "master", "event": "workflow_dispatch", "per_page": 5},
        )
        response.raise_for_status()
        runs = _GitHubRuns.model_validate_json(response.content).workflow_runs
        return [
            SeenemAllRelease(
                run_id=str(run.id),
                commit=run.head_sha,
                created_at=run.created_at,
                stage=_stage(client, run),
            )
            for run in runs[:5]
            if run.is_release()
        ]
