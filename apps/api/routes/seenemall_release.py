"""Operator handoff of a GitHub run ID to the local SeenemAll release runner."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from apps.api.dependencies import (
    enforce_csrf_protection,
    get_api_auth_config,
    require_any_valid_auth,
    require_dashboard_user,
)
from apps.api.seenemall_merge import MergeNotReady, check_ready, merge_reviewed_head
from apps.api.seenemall_releases import (
    SeenemAllRelease,
    fetch_seenemall_releases,
    seenemall_github_client,
)

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/system/deployments/seenemall",
    tags=["system"],
    dependencies=[Depends(require_any_valid_auth)],
)
RunId = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{0,17}$", strict=True)]
ReleaseState = Literal[
    "queued", "deployed", "already_current", "rejected", "failed", "rolled_back", "rollback_failed"
]
PullNumber = Annotated[int, Field(gt=0, lt=10**12)]
Commit = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{40}$")]


class ReleaseRequest(BaseModel):
    """Only the digits of a GitHub Actions run ID cross the host boundary."""

    model_config = ConfigDict(extra="forbid")
    run_id: RunId


class ReleaseStatus(ReleaseRequest):
    """Public status marker written by the separate host process."""

    state: ReleaseState


class DashboardRelease(SeenemAllRelease):
    """GitHub release details combined with the host's last recorded result."""

    deployment: ReleaseState | None


class MergeDeployRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    pr_number: PullNumber
    head_sha: Commit


class MergeDeployProgress(BaseModel):
    state: Literal["merging", "testing", "deploying", "rejected", "failed"] = "merging"
    commit: Commit | None = None
    run_id: RunId | None = None


class DashboardMergeDeploy(MergeDeployRequest):
    state: ReleaseState | Literal["merging", "testing", "deploying"]
    commit: Commit | None = None
    run_id: RunId | None = None


class MergeDeployEligibility(BaseModel):
    eligible: bool
    reason: str | None = None


def _queue_directory(request: Request) -> Path:
    configured = os.environ.get("CODE_AGENT_SEENEMALL_RELEASE_QUEUE")
    if not configured or not get_api_auth_config(request).shared_secret:
        raise HTTPException(status_code=404, detail="SeenemAll handoff is disabled.")
    directory = Path(configured)
    if not directory.is_absolute() or not directory.is_dir():
        raise HTTPException(status_code=503, detail="SeenemAll handoff queue is unavailable.")
    return directory.resolve()


def _queue_entry(directory: Path, run_id: RunId, marker: str = "") -> Path:
    # Filesystem names come from a canonical integer and a server-owned suffix.
    name = f"{int(run_id)}{marker}"
    path = os.path.realpath(directory / name)
    if not path.startswith(f"{directory}{os.sep}") or path != str(directory / name):
        raise HTTPException(status_code=404, detail="SeenemAll release request not found.")
    return Path(path)


def _release_status(directory: Path, run_id: RunId) -> ReleaseStatus:
    if not _queue_entry(directory, run_id).is_dir():
        raise HTTPException(status_code=404, detail="SeenemAll release request not found.")
    markers: tuple[ReleaseState, ...] = (
        "deployed",
        "already_current",
        "rejected",
        "failed",
        "rolled_back",
        "rollback_failed",
    )
    for marker in markers:
        if _queue_entry(directory, run_id, f".{marker}").is_file():
            return ReleaseStatus(run_id=run_id, state=marker)
    return ReleaseStatus(run_id=run_id, state="queued")


@router.get("")
def list_releases(request: Request) -> list[DashboardRelease]:
    """Let the dashboard select a release without asking the operator for a run ID."""
    directory = _queue_directory(request)
    try:
        releases = fetch_seenemall_releases()
    except (httpx.HTTPError, RuntimeError, ValueError, AttributeError, TypeError) as exc:
        logger.warning(
            "Could not read SeenemAll release status from GitHub (%s)", type(exc).__name__
        )
        raise HTTPException(status_code=502, detail="Could not load SeenemAll releases.") from exc
    return [
        DashboardRelease(
            **release.model_dump(),
            deployment=_release_status(directory, release.run_id).state
            if _queue_entry(directory, release.run_id).is_dir()
            else None,
        )
        for release in releases
    ]


@router.post("", status_code=202)
def queue_release(payload: ReleaseRequest, request: Request) -> ReleaseStatus:
    """Queue or retrieve the existing request for this run without replaying it."""
    directory = _queue_directory(request)
    run = _queue_entry(directory, payload.run_id)
    try:
        run.mkdir()
    except FileExistsError:
        pass
    except OSError as exc:
        logger.exception("Could not queue SeenemAll release run %s", payload.run_id)
        raise HTTPException(
            status_code=503, detail="SeenemAll handoff queue is unavailable."
        ) from exc
    else:
        logger.info("Queued SeenemAll release run %s", payload.run_id)
    return _release_status(directory, payload.run_id)


def _intent_path(directory: Path, payload: MergeDeployRequest) -> Path:
    path = directory / f"pr-{payload.pr_number}-{payload.head_sha}"
    if path.resolve() != path:
        raise HTTPException(status_code=404, detail="SeenemAll deployment request not found.")
    return path


def _merge_status(directory: Path, payload: MergeDeployRequest) -> DashboardMergeDeploy:
    progress_file = _intent_path(directory, payload) / "status.json"
    progress = MergeDeployProgress()
    if progress_file.is_file() and progress_file.resolve() == progress_file:
        progress = MergeDeployProgress.model_validate_json(progress_file.read_bytes())
    state: ReleaseState | Literal["merging", "testing", "deploying"] = progress.state
    if progress.run_id and _queue_entry(directory, progress.run_id).is_dir():
        release = _release_status(directory, progress.run_id)
        state = "deploying" if release.state == "queued" else release.state
    return DashboardMergeDeploy(
        **payload.model_dump(), state=state, commit=progress.commit, run_id=progress.run_id
    )


@router.get("/merge-deploy")
def list_merge_deployments(request: Request) -> list[DashboardMergeDeploy]:
    directory = _queue_directory(request)
    records: list[DashboardMergeDeploy] = []
    for path in directory.glob("pr-*-*"):
        if not path.is_dir() or path.resolve() != path:
            continue
        try:
            _, number, head = path.name.split("-", 2)
            payload = MergeDeployRequest(pr_number=int(number), head_sha=head)
            if _intent_path(directory, payload) == path:
                records.append(_merge_status(directory, payload))
        except (OSError, ValueError):
            logger.warning("Ignoring invalid SeenemAll merge deployment record")
    return sorted(records, key=lambda item: item.pr_number, reverse=True)


@router.get("/merge-deploy/eligibility/{pr_number}/{head_sha}")
def merge_deploy_eligibility(
    pr_number: PullNumber, head_sha: Commit, request: Request
) -> MergeDeployEligibility:
    directory = _queue_directory(request)
    if not (directory / ".dashboard-deploy-v1").is_file():
        return MergeDeployEligibility(eligible=False)
    try:
        with seenemall_github_client() as client:
            return MergeDeployEligibility(eligible=check_ready(client, pr_number, head_sha))
    except MergeNotReady as exc:
        return MergeDeployEligibility(eligible=False, reason=str(exc))
    except (httpx.HTTPError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        logger.warning("Could not check SeenemAll PR #%s: %s", pr_number, type(exc).__name__)
        raise HTTPException(status_code=502, detail="Could not check GitHub.") from exc


@router.post(
    "/merge-deploy",
    status_code=202,
    dependencies=[Depends(require_dashboard_user), Depends(enforce_csrf_protection)],
)
def merge_and_deploy(payload: MergeDeployRequest, request: Request) -> DashboardMergeDeploy:
    directory = _queue_directory(request)
    if not (directory / ".dashboard-deploy-v1").is_file():
        raise HTTPException(
            status_code=503, detail="The Windows dashboard deployment runner is unavailable."
        )
    intent = _intent_path(directory, payload)
    try:
        with seenemall_github_client() as client:
            if check_ready(client, payload.pr_number, payload.head_sha, existing=intent.is_dir()):
                # Persist the reviewed head before requesting the merge.
                intent.mkdir(exist_ok=True)
                merge_reviewed_head(client, payload.pr_number, payload.head_sha)
    except MergeNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, httpx.HTTPError, RuntimeError, ValueError, TypeError, KeyError) as exc:
        logger.warning(
            "Could not start SeenemAll PR #%s: %s", payload.pr_number, type(exc).__name__
        )
        raise HTTPException(
            status_code=502,
            detail="Could not complete the merge request. Check the PR status or retry.",
        ) from exc
    return _merge_status(directory, payload)


@router.get("/{run_id}")
def get_release_status(run_id: RunId, request: Request) -> ReleaseStatus:
    """Read a recorded SeenemAll handoff result by GitHub Actions run ID."""
    return _release_status(_queue_directory(request), run_id)
