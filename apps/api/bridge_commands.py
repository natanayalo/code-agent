"""Attributed task submission and cancellation services for the M32 bridge."""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from typing import Any, Literal, NoReturn

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.api.bridge_observation import (
    BRIDGE_TASK_SCHEMA_VERSION,
    BridgeTaskNotFoundError,
    SafeObservationModel,
    SafeTaskDetail,
    get_safe_task,
    resolve_authorized_repo_url_map,
)
from apps.api.client_token_auth import authorize_principal_repo
from apps.api.client_tokens import ClientPrincipal, log_bridge_auth_event
from apps.api.config import SystemConfig
from orchestrator.execution import (
    DeliveryKey,
    DeliveryPayloadConflictError,
    SubmissionSession,
    TaskExecutionService,
    TaskSubmission,
    TaskSubmissionValidationError,
    TemporalUnavailableError,
)
from repositories import BridgeTaskObservationRepository, session_scope

_BRIDGE_CHANNEL = "bridge"
_UNSAFE_KEY_CHARS = re.compile(r"[\s\x00-\x1f\x7f]")


def _clean_identifier(value: str, *, field_name: str) -> str:
    trimmed = value.strip()
    if not trimmed:
        raise ValueError(f"{field_name} must not be blank.")
    if _UNSAFE_KEY_CHARS.search(trimmed):
        raise ValueError(f"{field_name} must not contain whitespace or control characters.")
    return trimmed


class BridgeSubmitTaskRequest(BaseModel):
    """Strict allowlisted M32-3 submission schema rejecting arbitrary overrides."""

    model_config = ConfigDict(extra="forbid")

    repo_key: str = Field(min_length=1, max_length=255)
    branch: str | None = Field(default=None, max_length=255)
    task_text: str = Field(min_length=1, max_length=16_000)
    mode: Literal["coding", "scout"] = "coding"
    conversation_key: str | None = Field(default=None, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=120)

    @field_validator("repo_key")
    @classmethod
    def _validate_repo_key(cls, value: str) -> str:
        return _clean_identifier(value, field_name="repo_key")

    @field_validator("idempotency_key")
    @classmethod
    def _validate_idempotency_key(cls, value: str) -> str:
        return _clean_identifier(value, field_name="idempotency_key")

    @field_validator("task_text")
    @classmethod
    def _validate_task_text(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("task_text must not be blank.")
        return trimmed

    @field_validator("branch")
    @classmethod
    def _validate_branch(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if trimmed.startswith("-") or _UNSAFE_KEY_CHARS.search(trimmed) or ".." in trimmed:
            raise ValueError("branch contains unsafe characters.")
        return trimmed

    @field_validator("conversation_key")
    @classmethod
    def _validate_conversation_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        if _UNSAFE_KEY_CHARS.search(trimmed):
            raise ValueError("conversation_key must not contain whitespace or control characters.")
        return trimmed


class SafeBridgeTaskSubmitResponse(SafeObservationModel):
    """Versioned allowlisted response returned by bridge task submission."""

    schema_version: Literal["v1"] = BRIDGE_TASK_SCHEMA_VERSION
    task_id: str
    deduplicated: bool = False
    task: SafeTaskDetail


def compute_bridge_submission_digest(request: BridgeSubmitTaskRequest) -> str:
    """Compute a stable SHA-256 hex digest over normalized M32-3 submission inputs."""
    canonical = json.dumps(
        {
            "schema_version": BRIDGE_TASK_SCHEMA_VERSION,
            "repo_key": request.repo_key,
            "branch": request.branch,
            "task_text": request.task_text,
            "mode": request.mode,
            "conversation_key": request.conversation_key,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _bridge_constraints_for_mode(mode: Literal["coding", "scout"]) -> dict[str, Any]:
    if mode == "scout":
        return {
            "task_type": "scout",
            "trigger_source": _BRIDGE_CHANNEL,
            "scout_mode": "repo",
            "scout_depth": "standard",
            "max_proposals": 5,
        }
    return {}


def _bridge_thread_id(principal: ClientPrincipal, conversation_key: str | None) -> str:
    if conversation_key is not None:
        return f"bridge:{principal.client_id}:conv:{conversation_key}"
    return f"bridge:{principal.client_id}:ephemeral:{uuid.uuid4()}"


def submit_bridge_task(
    request: BridgeSubmitTaskRequest,
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    task_service: TaskExecutionService,
) -> SafeBridgeTaskSubmitResponse:
    """Authorize, attribute, deduplicate, and enqueue a bridge task via TaskExecutionService."""
    authorize_principal_repo(
        principal=principal,
        system_config=system_config,
        repo_key=request.repo_key,
        operation="bridge.submit_task",
    )
    repo_url = (system_config.resolve_repo_key(request.repo_key) or "").strip()
    if not repo_url:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "insufficient_scope",
                "detail": f"Repository '{request.repo_key}' is not authorized.",
            },
        )

    payload_digest = compute_bridge_submission_digest(request)
    delivery_key = DeliveryKey(
        channel=_BRIDGE_CHANNEL,
        delivery_id=f"{principal.client_id}:{request.idempotency_key}",
        payload_digest=payload_digest,
    )
    submission = TaskSubmission(
        task_text=request.task_text,
        repo_url=repo_url,
        branch=request.branch,
        constraints=_bridge_constraints_for_mode(request.mode),
        budget={},
        session=SubmissionSession(
            channel=_BRIDGE_CHANNEL,
            external_user_id=f"bridge_client:{principal.client_id}",
            external_thread_id=_bridge_thread_id(principal, request.conversation_key),
            display_name=principal.client_id,
        ),
        created_by_client_id=principal.client_id,
    )

    outcome = task_service.create_task_outcome(submission, delivery_key=delivery_key)
    safe_detail = get_safe_task(
        task_service.session_factory,
        task_id=outcome.task_snapshot.task_id,
        principal=principal,
        system_config=system_config,
    )
    return SafeBridgeTaskSubmitResponse(
        task_id=safe_detail.task_id,
        deduplicated=outcome.duplicate,
        task=safe_detail,
    )


def cancel_bridge_task(
    task_id: str,
    *,
    principal: ClientPrincipal,
    system_config: SystemConfig,
    task_service: TaskExecutionService,
) -> SafeTaskDetail:
    """Cancel an attributed bridge task after enforcing repo grant and client ownership."""
    started = time.perf_counter()
    url_to_repo_key, _ = resolve_authorized_repo_url_map(
        principal=principal,
        system_config=system_config,
        operation="bridge.cancel_task",
    )
    if not url_to_repo_key:
        raise BridgeTaskNotFoundError(task_id)

    with session_scope(task_service.session_factory) as session:
        attr = BridgeTaskObservationRepository(session).get_task_attribution_record(task_id)

    if attr is None or attr.repo_url is None or attr.repo_url not in url_to_repo_key:
        raise BridgeTaskNotFoundError(task_id)

    if attr.created_by_client_id != principal.client_id:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        log_bridge_auth_event(
            client_id=principal.client_id,
            token_id=principal.token_id,
            operation="bridge.cancel_task",
            outcome="denied_client_attribution",
            task_id=task_id,
            duration_ms=elapsed_ms,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "insufficient_scope",
                "detail": "Client is not authorized to cancel this task.",
            },
        )

    snapshot = task_service.cancel_task(task_id=task_id)
    if snapshot is None:
        raise BridgeTaskNotFoundError(task_id)
    return get_safe_task(
        task_service.session_factory,
        task_id=snapshot.task_id,
        principal=principal,
        system_config=system_config,
    )


def raise_http_for_bridge_submit_error(exc: Exception) -> NoReturn:
    """Translate domain submission errors into semantic HTTP exceptions."""
    if isinstance(exc, DeliveryPayloadConflictError):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "idempotency_conflict", "detail": str(exc)},
        ) from exc
    if isinstance(exc, TaskSubmissionValidationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "validation_error", "detail": str(exc)},
        ) from exc
    if isinstance(exc, TemporalUnavailableError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "temporal_unavailable", "detail": str(exc)},
        ) from exc
    raise exc
