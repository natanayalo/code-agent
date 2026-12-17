"""Operator handoff of a GitHub run ID to the local SeenemAll release runner."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from apps.api.dependencies import get_api_auth_config, require_any_valid_auth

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


def _queue_directory(request: Request) -> Path:
    configured = os.environ.get("CODE_AGENT_SEENEMALL_RELEASE_QUEUE")
    if not configured or not get_api_auth_config(request).shared_secret:
        raise HTTPException(status_code=404, detail="SeenemAll handoff is disabled.")
    directory = Path(configured)
    if not directory.is_absolute() or not directory.is_dir():
        raise HTTPException(status_code=503, detail="SeenemAll handoff queue is unavailable.")
    return directory


def _release_status(run: Path) -> ReleaseStatus:
    if run.is_symlink() or not run.is_dir():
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
        if run.with_suffix(f".{marker}").is_file():
            return ReleaseStatus(run_id=run.name, state=marker)
    return ReleaseStatus(run_id=run.name, state="queued")


@router.post("", status_code=202)
def queue_release(payload: ReleaseRequest, request: Request) -> ReleaseStatus:
    """Queue or retrieve the existing request for this run without replaying it."""
    run = _queue_directory(request) / payload.run_id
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
    return _release_status(run)


@router.get("/{run_id}")
def get_release_status(run_id: RunId, request: Request) -> ReleaseStatus:
    """Read a recorded SeenemAll handoff result by GitHub Actions run ID."""
    return _release_status(_queue_directory(request) / run_id)
