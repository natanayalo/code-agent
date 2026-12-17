"""Operator handoff of a GitHub run ID to the local SeenemAll release runner."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from apps.api.dependencies import get_api_auth_config, require_any_valid_auth
from apps.api.seenemall_releases import SeenemAllRelease, fetch_seenemall_releases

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


@router.get("/{run_id}")
def get_release_status(run_id: RunId, request: Request) -> ReleaseStatus:
    """Read a recorded SeenemAll handoff result by GitHub Actions run ID."""
    return _release_status(_queue_directory(request), run_id)
