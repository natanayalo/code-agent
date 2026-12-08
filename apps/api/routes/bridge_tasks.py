"""Safe bridge task observation endpoints gated by scoped client bearer tokens."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session, sessionmaker

from apps.api.bridge_observation import (
    DEFAULT_BRIDGE_PAGE_LIMIT,
    MAX_BRIDGE_PAGE_LIMIT,
    BridgeTaskNotFoundError,
    SafeTaskDetail,
    SafeTaskListResponse,
    get_safe_task,
    list_safe_tasks,
)
from apps.api.client_tokens import ClientPrincipal
from apps.api.config import SystemConfig
from apps.api.dependencies import (
    get_session_factory,
    get_system_config,
    require_scoped_client_token,
)
from db.enums import TaskStatus

router = APIRouter(prefix="/bridge", tags=["bridge"])


@router.get("/tasks", response_model=SafeTaskListResponse)
def bridge_list_tasks(
    repo_key: str | None = Query(default=None, min_length=1, max_length=255),
    status_filter: list[TaskStatus] | None = Query(default=None, alias="status"),
    time_window: Literal["today"] | None = Query(default=None),
    time_field: Literal["created_at", "updated_at"] = Query(default="created_at"),
    created_after: datetime | None = Query(default=None),
    created_before: datetime | None = Query(default=None),
    updated_after: datetime | None = Query(default=None),
    updated_before: datetime | None = Query(default=None),
    limit: int = Query(default=DEFAULT_BRIDGE_PAGE_LIMIT, ge=1, le=MAX_BRIDGE_PAGE_LIMIT),
    offset: int = Query(default=0, ge=0),
    principal: ClientPrincipal = Depends(
        require_scoped_client_token("tasks:read", operation="bridge.list_tasks")
    ),
    system_config: SystemConfig = Depends(get_system_config),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> SafeTaskListResponse:
    """List authorized tasks as versioned, sanitized projections before pagination."""
    try:
        return list_safe_tasks(
            session_factory,
            principal=principal,
            system_config=system_config,
            repo_key=repo_key,
            statuses=status_filter,
            time_window=time_window,
            time_field=time_field,
            created_after=created_after,
            created_before=created_before,
            updated_after=updated_after,
            updated_before=updated_before,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "invalid_query", "detail": str(exc)},
        ) from exc


@router.get("/tasks/{task_id}", response_model=SafeTaskDetail)
def bridge_get_task(
    task_id: str,
    principal: ClientPrincipal = Depends(
        require_scoped_client_token("tasks:read", operation="bridge.get_task")
    ),
    system_config: SystemConfig = Depends(get_system_config),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
) -> SafeTaskDetail:
    """Fetch a single task as a sanitized projection or return 404 identically."""
    try:
        return get_safe_task(
            session_factory,
            task_id=task_id,
            principal=principal,
            system_config=system_config,
        )
    except BridgeTaskNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "task_not_found", "detail": "Task not found."},
        ) from exc
