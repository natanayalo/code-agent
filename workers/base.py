"""Typed worker contract models and interface."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Awaitable
from datetime import datetime
from typing import Any, Final, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from db.enums import CanonicalStage, CostUnit, TrafficSource, WorkerRuntimeMode
from db.enums import coerce_worker_type as _coerce_persisted_worker_type
from sandbox.secrets import SecretRef
from workers.review import ReviewResult

logger = logging.getLogger(__name__)


class WorkerModel(BaseModel):
    """Base model for worker interface boundaries."""

    model_config = ConfigDict(extra="forbid")


FailureKind = Literal[
    "compile",
    "test",
    "tool_runtime",
    "sandbox_infra",
    "timeout",
    "budget_exceeded",
    "permission_denied",
    "context_window",
    "provider_error",
    "provider_auth",
    "incomplete_delivery",
    "test_regression",
    "scope_mismatch",
    "infra_verifier_unavailable",
    "risky_command",
    "worker_failure",
    "interaction",
    "read_only_violation",
    "unknown",
]

WorkerType = Literal["antigravity", "codex", "openrouter"]
# Ordered by escalation preference in routing fallbacks:
# quality-first, then balanced, then low-cost.
SUPPORTED_WORKER_TYPES: Final[tuple[WorkerType, ...]] = ("antigravity", "openrouter", "codex")
WorkerCapabilityTag = Literal["planning", "execution", "review", "routing", "scout"]
WorkerPermissionProfile = Literal[
    "read_only",
    "workspace_write",
    "dangerous_shell",
    "networked_write",
    "git_push_or_deploy",
]
WorkerMutationPolicy = Literal["read_only", "patch_allowed"]
WorkerSelfReviewPolicy = Literal["never", "on_failure", "always"]
WorkerDeliveryMode = Literal["summary", "workspace", "branch", "draft_pr"]


def normalize_worker_type(value: Any) -> Any:
    """Normalize worker identifiers while preserving clear validation errors."""

    if value is None:
        return None
    try:
        return _coerce_persisted_worker_type(value).value
    except (TypeError, ValueError):
        return value


def normalize_worker_profile_name(value: str | None) -> str | None:
    """Normalize optional worker profile names and reject retired public names."""

    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if stripped.lower().startswith("gemini-"):
        return "antigravity-" + stripped[7:]
    return stripped


ConfigSource = Literal[
    "task_override",
    "worker_profile",
    "environment",
    "provider_default",
]


class ModelExecutionMetadata(WorkerModel):
    """Authoritative execution identity describing what model/effort produced this result."""

    provider: str
    model: str
    reasoning_effort: str | None = None
    requested_model: str | None = None
    requested_reasoning_effort: str | None = None
    model_source: ConfigSource
    reasoning_effort_source: ConfigSource | None = None


class WorkerUsageContext(WorkerModel):
    task_id: str | None = None
    stage: CanonicalStage = CanonicalStage.OTHER


class AttemptUsageRecord(WorkerModel):
    """Structured telemetry record emitted per worker invocation attempt."""

    attempt_id: str = Field(min_length=1, max_length=128)
    task_id: str | None = None
    invocation_id: str | None = None
    attempt_number: int = Field(default=1, ge=1)
    worker_type: str = Field(min_length=1, max_length=64)
    stage: CanonicalStage = CanonicalStage.OTHER
    traffic_source: TrafficSource = TrafficSource.LIVE
    model: str | None = None
    reasoning_effort: str | None = None
    termination_reason: str | None = None
    exit_code: int | None = None
    duration_seconds: float | None = None
    usage_available: bool = False
    cost_unit: CostUnit = CostUnit.UNKNOWN
    pricing_version: str | None = None
    billed_usd: float | None = None
    estimated_credits: float | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_output_tokens: int | None = None
    total_tokens: int | None = None
    metadata_payload: dict[str, Any] = Field(default_factory=dict)


class WorkerRequest(WorkerModel):
    """Normalized task input passed from the orchestrator to a worker."""

    session_id: str | None = None
    task_id: str | None = None
    usage_context: WorkerUsageContext | None = None
    repo_url: str | None = None
    branch: str | None = None
    workspace_id: str | None = None
    read_only: bool = False
    task_text: str = Field(min_length=1)
    memory_context: dict[str, Any] = Field(default_factory=dict)
    task_plan: dict[str, Any] | None = None
    task_spec: dict[str, Any] | None = None
    secret_refs: tuple[SecretRef, ...] = Field(default_factory=tuple)
    secrets: dict[str, str] = Field(default_factory=dict, exclude=True, repr=False)
    tools: list[str] | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, Any] = Field(default_factory=dict)
    worker_type: WorkerType | None = None
    worker_profile: str | None = None
    runtime_mode: WorkerRuntimeMode | None = None
    runtime_manifest: dict[str, Any] | None = None
    response_format: Literal["text", "json"] = "text"
    response_schema: dict[str, Any] | None = None
    network_enabled: bool = False
    image: str | None = None
    # Internal per-node writable namespace for read-only fan-out containers.
    scratch_namespace: str | None = None
    context_envelope: dict[str, Any] | None = None
    model_execution: ModelExecutionMetadata | None = None

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_secrets(cls, data: Any) -> Any:
        if isinstance(data, dict) and "secrets" in data:
            legacy_secrets = data.get("secrets")
            if isinstance(legacy_secrets, dict) and legacy_secrets:
                existing_refs = list(data.get("secret_refs", ()))
                existing_names: set[str] = set()
                for r in existing_refs:
                    if isinstance(r, SecretRef):
                        existing_names.add(r.name)
                    elif isinstance(r, dict) and "name" in r and isinstance(r["name"], str):
                        existing_names.add(r["name"])
                    elif isinstance(r, str):
                        existing_names.add(r)

                for key in legacy_secrets:
                    if isinstance(key, str) and key and key not in existing_names:
                        existing_refs.append(SecretRef(name=key))
                        existing_names.add(key)
                data["secret_refs"] = tuple(existing_refs)
                data["secrets"] = dict(legacy_secrets)
            else:
                data["secrets"] = {}
        return data

    @field_validator("worker_type", mode="before")
    @classmethod
    def _normalize_worker_type(cls, value: Any) -> Any:
        return normalize_worker_type(value)


class WorkerProfile(WorkerModel):
    """Typed profile contract used for worker runtime selection and policy."""

    name: str = Field(min_length=1)
    worker_type: WorkerType
    runtime_mode: WorkerRuntimeMode
    capability_tags: list[WorkerCapabilityTag] = Field(default_factory=list)
    default_budget: dict[str, Any] = Field(default_factory=dict)
    permission_profile: WorkerPermissionProfile = "workspace_write"
    mutation_policy: WorkerMutationPolicy = "patch_allowed"
    self_review_policy: WorkerSelfReviewPolicy = "on_failure"
    supported_delivery_modes: list[WorkerDeliveryMode] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    model: str | None = None
    reasoning_effort: str | None = None

    @field_validator("worker_type", mode="before")
    @classmethod
    def _normalize_worker_type(cls, value: Any) -> Any:
        return normalize_worker_type(value)

    @field_validator("capability_tags", "supported_delivery_modes", mode="before")
    @classmethod
    def _normalize_profile_lists(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, list | tuple | set):
            try:
                return sorted(set(value))
            except TypeError:
                logger.debug("Failed to sort or deduplicate profile list value: %r", value)
                return list(value)
        return value


class WorkerCommand(WorkerModel):
    """A command reported by a worker result."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    command: str
    exit_code: int | None = None
    duration_seconds: float | None = Field(default=None, ge=0)
    stdout_artifact_uri: str | None = None
    stderr_artifact_uri: str | None = None


class WorkerTestResult(WorkerModel):
    """A summarized test result emitted by a worker."""

    name: str
    status: Literal["passed", "failed", "skipped", "error"]
    details: str | None = None


class ArtifactReference(WorkerModel):
    """A summarized artifact emitted by a worker run."""

    id: str = Field(default_factory=lambda: uuid4().hex)
    name: str
    uri: str
    artifact_type: str | None = None
    artifact_metadata: dict[str, Any] | None = None


MaintenanceActionType = Literal[
    "restart_worker",
    "recycle_sandbox",
    "reload_config",
    "dependency_refresh",
    "operator_attention",
]


class MaintenanceRequest(WorkerModel):
    """Request-only maintenance signal emitted by a worker."""

    action: MaintenanceActionType
    reason: str = Field(min_length=1)
    evidence: list[str] = Field(default_factory=list)
    scope: Literal["task", "worker", "sandbox", "system"] = "task"
    risk: Literal["low", "medium", "high"] = "medium"


class WorkerMemoryEntry(WorkerModel):
    """A candidate memory produced by a worker for orchestrator admission."""

    category: Literal["personal", "project"]
    memory_key: str = Field(min_length=1)
    value: dict[str, Any] = Field(default_factory=dict)
    repo_url: str | None = None
    source: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    scope: str | None = None
    last_verified_at: datetime | None = None
    requires_verification: bool = True


class WorkerResult(WorkerModel):
    """Structured result returned from a coding worker."""

    status: Literal["success", "failure", "error"]
    summary: str | None = None
    failure_kind: FailureKind | None = None
    workspace_id: str | None = None
    requested_permission: str | None = None
    budget_usage: dict[str, Any] | None = None
    model_execution: ModelExecutionMetadata | None = None
    commands_run: list[WorkerCommand] = Field(default_factory=list)
    files_changed: list[str] = Field(default_factory=list)
    test_results: list[WorkerTestResult] = Field(default_factory=list)
    artifacts: list[ArtifactReference] = Field(default_factory=list)
    review_result: ReviewResult | None = None
    diff_text: str | None = None
    json_payload: dict[str, Any] | None = None
    friction_reports: list[dict[str, Any]] = Field(default_factory=list)
    maintenance_requests: list[MaintenanceRequest] = Field(default_factory=list)
    memory_to_persist: list[WorkerMemoryEntry] = Field(default_factory=list)
    delivery_metadata: dict[str, Any] | None = None
    next_action_hint: str | None = None
    preflight_rejected: bool = False
    execution_not_started: bool = False
    stdout: Any | None = None
    stderr: Any | None = None

    @model_validator(mode="after")
    def _normalize_failure_kind(self) -> WorkerResult:
        """Ensure non-success outcomes always carry a typed failure kind."""
        if self.status == "success":
            self.failure_kind = None
        elif self.failure_kind is None:
            self.failure_kind = "unknown"
        return self


class Worker(ABC):
    """Shared interface every coding worker must implement."""

    @abstractmethod
    def run(
        self,
        request: WorkerRequest,
        *,
        system_prompt: str | None = None,
    ) -> Awaitable[WorkerResult]:
        """Execute a task request and return a structured result."""
