"""Strict Pydantic input schemas for bridge-exposed MCP tools."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from apps.api.bridge_observation import DEFAULT_BRIDGE_PAGE_LIMIT, MAX_BRIDGE_PAGE_LIMIT
from db.enums import ProposalStatus, ProposalType, TaskStatus


class McpListTasksInput(BaseModel):
    """Strict input schema for the read-only list_tasks MCP tool."""

    model_config = ConfigDict(extra="forbid")

    repo_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Optional authorized repository key filter.",
    )
    statuses: list[TaskStatus] | None = Field(
        default=None,
        description="Optional list of task statuses to include.",
    )
    time_window: Literal["today"] | None = Field(
        default=None,
        description="Optional preset window ('today' interpreted in Asia/Jerusalem).",
    )
    time_field: Literal["created_at", "updated_at"] = Field(
        default="created_at",
        description="Timestamp field targeted by time filters.",
    )
    created_after: datetime | None = Field(
        default=None,
        description="Timezone-aware inclusive lower bound for created_at.",
    )
    created_before: datetime | None = Field(
        default=None,
        description="Timezone-aware exclusive upper bound for created_at.",
    )
    updated_after: datetime | None = Field(
        default=None,
        description="Timezone-aware inclusive lower bound for updated_at.",
    )
    updated_before: datetime | None = Field(
        default=None,
        description="Timezone-aware exclusive upper bound for updated_at.",
    )
    limit: int = Field(
        default=DEFAULT_BRIDGE_PAGE_LIMIT,
        ge=1,
        le=MAX_BRIDGE_PAGE_LIMIT,
        description="Maximum number of task summaries to return (1..100).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Zero-based pagination offset.",
    )


class McpGetTaskInput(BaseModel):
    """Strict input schema for the read-only get_task MCP tool."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(
        min_length=1,
        max_length=255,
        description="Identifier of the task to inspect.",
    )

    @field_validator("task_id")
    @classmethod
    def _clean_task_id(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("task_id must not be blank.")
        return trimmed


class McpCancelTaskInput(BaseModel):
    """Strict input schema for the write-capable cancel_task MCP tool."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(
        min_length=1,
        max_length=255,
        description="Identifier of an authorized client-created task to cancel.",
    )

    @field_validator("task_id")
    @classmethod
    def _clean_task_id(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("task_id must not be blank.")
        return trimmed


class McpReplayTaskInput(BaseModel):
    """Strict input schema for the write-capable replay_task MCP tool."""

    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(
        min_length=1,
        max_length=255,
        description="Identifier of a terminal task on an authorized repository to replay.",
    )
    idempotency_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=120,
        description="Optional idempotency key to deduplicate repeated replay calls.",
    )

    @field_validator("task_id", "idempotency_key")
    @classmethod
    def _clean_identifier(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Identifier must not be blank.")
        if any(ch.isspace() for ch in trimmed):
            raise ValueError("Identifier must not contain whitespace.")
        return trimmed


class McpListProposalsInput(BaseModel):
    """Strict input schema for the read-only list_proposals MCP tool."""

    model_config = ConfigDict(extra="forbid")

    repo_key: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Optional authorized repository key filter.",
    )
    status: ProposalStatus | None = Field(
        default=ProposalStatus.PENDING_REVIEW,
        description="Optional proposal status filter (defaults to pending_review).",
    )
    proposal_type: ProposalType | None = Field(
        default=None,
        description="Optional proposal type filter ('scout' or 'reflection').",
    )
    limit: int = Field(
        default=DEFAULT_BRIDGE_PAGE_LIMIT,
        ge=1,
        le=MAX_BRIDGE_PAGE_LIMIT,
        description="Maximum number of proposals to return (1..100).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Zero-based pagination offset.",
    )


class McpProposalActionInput(BaseModel):
    """Strict input schema for accept_proposal and reject_proposal MCP tools."""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str = Field(
        min_length=1,
        max_length=255,
        description="Identifier of an authorized proposal to promote or reject.",
    )

    @field_validator("proposal_id")
    @classmethod
    def _clean_proposal_id(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("proposal_id must not be blank.")
        return trimmed
