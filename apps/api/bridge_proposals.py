"""Versioned, allowlisted, repo-scoped proposal actions for the M32 bridge."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import Field
from sqlalchemy import select

from apps.api.bridge_observation import (
    BRIDGE_TASK_SCHEMA_VERSION,
    DEFAULT_BRIDGE_PAGE_LIMIT,
    MAX_BRIDGE_PAGE_LIMIT,
    MAX_BRIDGE_PROSE_CHARS,
    SafeObservationModel,
    SafeTaskDetail,
    get_safe_task,
    resolve_authorized_repo_url_map,
)
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from db.enums import ProposalStatus, ProposalType
from db.models import Proposal, Task
from orchestrator.execution import ProposalSnapshot, TaskExecutionService
from privacy.redaction import sanitize_untrusted_prose
from repositories import session_scope

UNTRUSTED_PROPOSAL_FIELDS: tuple[str, ...] = ("title", "summary", "validation_path")


class BridgeProposalNotFoundError(Exception):
    """Raised identically for nonexistent or out-of-grant proposals."""


class SafeProposalSummary(SafeObservationModel):
    """Sanitized, allowlisted bridge projection for one proposal."""

    schema_version: Literal["v1"] = BRIDGE_TASK_SCHEMA_VERSION
    proposal_id: str
    task_id: str | None = None
    repo_key: str
    proposal_type: str
    status: str
    title: str
    summary: str
    value: str | None = None
    effort: str | None = None
    risk: str | None = None
    validation_path: str | None = None
    accepted_task_id: str | None = None
    created_at: datetime
    updated_at: datetime
    prose_trust: Literal["untrusted_external"] = "untrusted_external"
    untrusted_fields: tuple[str, ...] = UNTRUSTED_PROPOSAL_FIELDS


class SafeProposalListResponse(SafeObservationModel):
    """Paginated response envelope for bridge proposal listing."""

    schema_version: Literal["v1"] = BRIDGE_TASK_SCHEMA_VERSION
    items: list[SafeProposalSummary]
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=MAX_BRIDGE_PAGE_LIMIT)
    offset: int = Field(ge=0)
    has_more: bool
    prose_trust: Literal["untrusted_external"] = "untrusted_external"


class SafeReliabilityDecision(SafeProposalSummary):
    """Bridge response for a recorded recommendation decision."""

    decision_mode: Literal["record_only"]
    snapshot_id: str
    accepted_at: datetime


def _resolve_proposal_repo_key(
    metadata: dict[str, Any] | None,
    *,
    task_repo_url: str | None,
    url_to_repo_key: dict[str, str],
    authorized_keys: set[str],
) -> str | None:
    if task_repo_url is not None and task_repo_url.strip():
        return url_to_repo_key.get(task_repo_url.strip())

    meta = metadata if isinstance(metadata, dict) else {}
    scout = meta.get("scout_proposal")
    scout_dict = scout if isinstance(scout, dict) else {}

    for url_candidate in (
        meta.get("repo_url"),
        meta.get("target_repo"),
        scout_dict.get("repo_url"),
        scout_dict.get("target_repo"),
    ):
        if isinstance(url_candidate, str) and url_candidate.strip():
            matched = url_to_repo_key.get(url_candidate.strip())
            if matched is not None:
                return matched

    for key_candidate in (meta.get("repo_key"), scout_dict.get("repo_key")):
        if isinstance(key_candidate, str):
            trimmed = key_candidate.strip()
            if trimmed in authorized_keys:
                return trimmed

    return None


def _short_field(value: Any, *, max_chars: int = 64) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return sanitize_untrusted_prose(value.strip(), max_chars=max_chars)


def _to_safe_proposal(proposal: Any, *, repo_key: str) -> SafeProposalSummary:
    raw_meta = getattr(proposal, "metadata_payload", None)
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    scout = meta.get("scout_proposal")
    scout_dict = scout if isinstance(scout, dict) else {}

    raw_title = scout_dict.get("title") or getattr(proposal, "title", "")
    raw_summary = scout_dict.get("description") or getattr(proposal, "summary", "")
    raw_validation = scout_dict.get("validation_path")
    accepted_raw = meta.get("accepted_task_id")

    proposal_status = getattr(proposal, "status", "")
    proposal_type = getattr(proposal, "proposal_type", "")
    return SafeProposalSummary(
        proposal_id=str(getattr(proposal, "id", getattr(proposal, "proposal_id", ""))),
        task_id=getattr(proposal, "task_id", None),
        repo_key=repo_key,
        proposal_type=(
            proposal_type.value if hasattr(proposal_type, "value") else str(proposal_type)
        ),
        status=(
            proposal_status.value if hasattr(proposal_status, "value") else str(proposal_status)
        ),
        title=sanitize_untrusted_prose(str(raw_title), max_chars=200) or "Untitled proposal",
        summary=sanitize_untrusted_prose(str(raw_summary), max_chars=MAX_BRIDGE_PROSE_CHARS)
        or "No summary provided.",
        value=_short_field(scout_dict.get("value")),
        effort=_short_field(scout_dict.get("effort")),
        risk=_short_field(scout_dict.get("risk")),
        validation_path=(
            sanitize_untrusted_prose(str(raw_validation), max_chars=MAX_BRIDGE_PROSE_CHARS)
            if isinstance(raw_validation, str) and raw_validation.strip()
            else None
        ),
        accepted_task_id=str(accepted_raw) if accepted_raw else None,
        created_at=proposal.created_at,
        updated_at=proposal.updated_at,
    )


def _authorize_single_proposal(
    proposal_id: str,
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    task_service: TaskExecutionService,
    operation: str,
) -> str:
    url_to_repo_key, _ = resolve_authorized_repo_url_map(
        principal=principal,
        system_config=system_config,
        operation=operation,
    )
    if not url_to_repo_key:
        raise BridgeProposalNotFoundError(proposal_id)

    authorized_keys = set(url_to_repo_key.values())
    with session_scope(task_service.session_factory) as session:
        row = session.execute(
            select(Proposal, Task.repo_url)
            .outerjoin(Task, Proposal.task_id == Task.id)
            .where(Proposal.id == proposal_id)
        ).first()
        if row is None:
            raise BridgeProposalNotFoundError(proposal_id)
        proposal, task_repo_url = row
        repo_key = _resolve_proposal_repo_key(
            proposal.metadata_payload,
            task_repo_url=task_repo_url,
            url_to_repo_key=url_to_repo_key,
            authorized_keys=authorized_keys,
        )
    if repo_key is None:
        raise BridgeProposalNotFoundError(proposal_id)
    return repo_key


def list_bridge_proposals(
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    task_service: TaskExecutionService,
    status_filter: ProposalStatus | None = ProposalStatus.PENDING_REVIEW,
    proposal_type: ProposalType | None = None,
    repo_key: str | None = None,
    limit: int = DEFAULT_BRIDGE_PAGE_LIMIT,
    offset: int = 0,
) -> SafeProposalListResponse:
    """List proposals strictly scoped to the caller's authorized repositories."""
    if limit < 1 or limit > MAX_BRIDGE_PAGE_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_BRIDGE_PAGE_LIMIT}.")
    if offset < 0:
        raise ValueError("offset must be greater than or equal to 0.")

    url_to_repo_key, normalized_repo_key = resolve_authorized_repo_url_map(
        principal=principal,
        system_config=system_config,
        repo_key=repo_key,
        operation="bridge.list_proposals",
    )
    authorized_keys = (
        {normalized_repo_key} if normalized_repo_key is not None else set(url_to_repo_key.values())
    )
    if not url_to_repo_key or not authorized_keys:
        return SafeProposalListResponse(
            items=[], total=0, limit=limit, offset=offset, has_more=False
        )

    matched_items: list[SafeProposalSummary] = []
    with session_scope(task_service.session_factory) as session:
        stmt = select(Proposal, Task.repo_url).outerjoin(Task, Proposal.task_id == Task.id)
        if status_filter is not None:
            stmt = stmt.where(Proposal.status == status_filter)
        if proposal_type is not None:
            stmt = stmt.where(Proposal.proposal_type == proposal_type)
        stmt = stmt.order_by(Proposal.created_at.desc(), Proposal.id.desc())
        for proposal, task_repo_url in session.execute(stmt).all():
            resolved_key = _resolve_proposal_repo_key(
                proposal.metadata_payload,
                task_repo_url=task_repo_url,
                url_to_repo_key=url_to_repo_key,
                authorized_keys=authorized_keys,
            )
            if resolved_key is not None:
                matched_items.append(_to_safe_proposal(proposal, repo_key=resolved_key))

    total = len(matched_items)
    page_items = matched_items[offset : offset + limit]
    return SafeProposalListResponse(
        items=page_items,
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(page_items)) < total,
    )


def accept_bridge_proposal(
    proposal_id: str,
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    task_service: TaskExecutionService,
) -> SafeTaskDetail | SafeReliabilityDecision:
    """Return the authorized proposal decision or sanitized resulting task."""
    repo_key = _authorize_single_proposal(
        proposal_id,
        principal=principal,
        system_config=system_config,
        task_service=task_service,
        operation="bridge.accept_proposal",
    )
    result_status, task_snapshot, detail = task_service.accept_proposal(proposal_id)
    if result_status == "not_found":
        raise BridgeProposalNotFoundError(proposal_id)
    if isinstance(task_snapshot, ProposalSnapshot):
        safe = _to_safe_proposal(task_snapshot, repo_key=repo_key)
        metadata = task_snapshot.metadata_payload
        return SafeReliabilityDecision.model_validate(
            {
                **safe.model_dump(),
                **{key: metadata[key] for key in ("decision_mode", "snapshot_id", "accepted_at")},
            }
        )
    if result_status == "conflict" and task_snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "proposal_conflict",
                "detail": detail or "Proposal cannot be accepted.",
            },
        )
    if task_snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "internal_error", "detail": "Failed to promote proposal."},
        )
    return get_safe_task(
        task_service.session_factory,
        task_id=task_snapshot.task_id,
        principal=principal,
        system_config=system_config,
    )


def reject_bridge_proposal(
    proposal_id: str,
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    task_service: TaskExecutionService,
) -> SafeProposalSummary:
    """Reject an authorized proposal and return its sanitized summary."""
    repo_key = _authorize_single_proposal(
        proposal_id,
        principal=principal,
        system_config=system_config,
        task_service=task_service,
        operation="bridge.reject_proposal",
    )
    result_status, proposal_snapshot, detail = task_service.reject_proposal(proposal_id)
    if result_status == "not_found":
        raise BridgeProposalNotFoundError(proposal_id)
    if result_status == "conflict":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "proposal_conflict",
                "detail": detail or "Proposal cannot be rejected.",
            },
        )
    if proposal_snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "internal_error", "detail": "Failed to reject proposal."},
        )
    return _to_safe_proposal(proposal_snapshot, repo_key=repo_key)
