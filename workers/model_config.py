"""Model and reasoning effort configuration resolution across coding workers."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal, cast

from workers.base import (
    ConfigSource,
    ModelExecutionMetadata,
    WorkerProfile,
    WorkerResult,
)

DEFAULT_CODEX_MODEL: Final[str] = "gpt-6-luna"
DEFAULT_CODEX_REASONING_EFFORT: Final[str] = "high"

DEFAULT_ANTIGRAVITY_MODEL: Final[str] = "gemini-3.8-flash"
DEFAULT_ANTIGRAVITY_REASONING_EFFORT: Final[str] = "medium"

CODEX_MODEL_ENV_VAR: Final[str] = "CODE_AGENT_CODEX_MODEL"
CODEX_REASONING_EFFORT_ENV_VAR: Final[str] = "CODE_AGENT_CODEX_REASONING_EFFORT"

CodexStage = Literal["scout", "investigation", "coding", "review"]

CODEX_STAGE_MODEL_ENV_VARS: Final[dict[CodexStage, str]] = {
    "scout": "CODE_AGENT_CODEX_SCOUT_MODEL",
    "investigation": "CODE_AGENT_CODEX_INVESTIGATION_MODEL",
    "coding": "CODE_AGENT_CODEX_CODING_MODEL",
    "review": "CODE_AGENT_CODEX_REVIEW_MODEL",
}
CODEX_STAGE_REASONING_EFFORT_ENV_VARS: Final[dict[CodexStage, str]] = {
    "scout": "CODE_AGENT_CODEX_SCOUT_REASONING_EFFORT",
    "investigation": "CODE_AGENT_CODEX_INVESTIGATION_REASONING_EFFORT",
    "coding": "CODE_AGENT_CODEX_CODING_REASONING_EFFORT",
    "review": "CODE_AGENT_CODEX_REVIEW_REASONING_EFFORT",
}

ANTIGRAVITY_MODEL_ENV_VAR: Final[str] = "CODE_AGENT_ANTIGRAVITY_MODEL"
ANTIGRAVITY_REASONING_EFFORT_ENV_VAR: Final[str] = "CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT"

ANTIGRAVITY_REASONING_EFFORTS: Final[frozenset[str]] = frozenset({"low", "medium", "high"})

_EFFORT_SLUG_SUFFIX_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?P<base>.+)-(?P<effort>low|medium|high)$", re.IGNORECASE
)


@dataclass(frozen=True)
class ResolvedModelConfig:
    """Resolved model and effort configuration carrying independent per-field provenance."""

    provider: str
    model: str
    reasoning_effort: str | None
    requested_model: str | None
    requested_reasoning_effort: str | None
    model_source: ConfigSource
    reasoning_effort_source: ConfigSource | None

    def to_metadata(self) -> ModelExecutionMetadata:
        """Export as the authoritative typed ModelExecutionMetadata contract."""
        return ModelExecutionMetadata(
            provider=self.provider,
            model=self.model,
            reasoning_effort=self.reasoning_effort,
            requested_model=self.requested_model,
            requested_reasoning_effort=self.requested_reasoning_effort,
            model_source=self.model_source,
            reasoning_effort_source=self.reasoning_effort_source,
        )


def _clean_str(value: Any | None) -> str | None:
    """Strip and normalize text values; return None for empty or blank values."""
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return str(value).strip() or None


def _clean_effort(value: Any | None) -> str | None:
    """Strip and lowercase reasoning effort values."""
    cleaned = _clean_str(value)
    return cleaned.lower() if cleaned is not None else None


def parse_antigravity_model_slug(raw_model: str) -> tuple[str, str | None]:
    """Decompose an Antigravity model slug into base family and embedded effort if present.

    Example:
        `gemini-3.8-flash-medium` -> (`gemini-3.8-flash`, `medium`)
        `gemini-3.8-flash` -> (`gemini-3.8-flash`, None)
        `auto-gemini-2.5` -> (`auto-gemini-2.5`, None)
    """
    cleaned = raw_model.strip()
    match = _EFFORT_SLUG_SUFFIX_PATTERN.match(cleaned)
    if match:
        base = match.group("base").strip()
        effort = match.group("effort").lower()
        return base, effort
    return cleaned, None


def _task_spec_is_read_only(task_spec: Mapping[str, Any] | None) -> bool:
    """Return whether a serialized TaskSpec contract forbids workspace file writes."""
    if not isinstance(task_spec, Mapping):
        return False
    if str(task_spec.get("task_type") or "").strip().lower() == "scout":
        return True
    allowed_actions = task_spec.get("allowed_actions")
    if isinstance(allowed_actions, list | tuple | set) and allowed_actions:
        return "modify_workspace_files" not in allowed_actions
    return False


def resolve_codex_stage(
    *,
    stage: str | None = None,
    task_constraints: Mapping[str, Any] | None = None,
    task_spec: Mapping[str, Any] | None = None,
    read_only: bool | None = None,
) -> CodexStage:
    """Resolve the Codex execution stage for per-stage model/effort env fallbacks."""
    constraints = task_constraints or {}
    explicit_stage = _clean_str(
        stage or constraints.get("codex_stage") or constraints.get("execution_stage")
    )
    if explicit_stage is not None:
        normalized_stage = explicit_stage.lower()
        if normalized_stage == "verification":
            return "review"
        if normalized_stage in ("scout", "investigation", "coding", "review"):
            return cast(CodexStage, normalized_stage)

    spec = task_spec or {}
    task_type = _clean_str(constraints.get("task_type") or spec.get("task_type"))
    normalized_type = task_type.lower() if task_type is not None else None
    if normalized_type == "scout":
        return "scout"

    is_read_only = (
        bool(read_only) or constraints.get("read_only") is True or _task_spec_is_read_only(spec)
    )
    if is_read_only or normalized_type == "investigation":
        return "investigation"

    return "coding"


def _resolve_codex_field(
    *,
    requested: str | None,
    manifest_value: Any,
    adapter_value: str | None,
    stage_env_var: str,
    global_env_var: str,
    resolved_env: Mapping[str, str],
    default_value: str,
    normalizer: Callable[[Any | None], str | None],
) -> tuple[str, ConfigSource]:
    """Resolve one Codex config field following strict layered precedence."""
    if requested is not None:
        return requested, "task_override"
    if (manifest_cleaned := normalizer(manifest_value)) is not None:
        return manifest_cleaned, "worker_profile"
    if (stage_env_val := normalizer(resolved_env.get(stage_env_var))) is not None:
        return stage_env_val, "environment"
    if (adapter_cleaned := normalizer(adapter_value)) is not None:
        return adapter_cleaned, "environment"
    if (global_env_val := normalizer(resolved_env.get(global_env_var))) is not None:
        return global_env_val, "environment"
    return default_value, "provider_default"


def resolve_codex_model_config(
    *,
    task_constraints: Mapping[str, Any] | None = None,
    manifest_worker: Mapping[str, Any] | None = None,
    adapter_model: str | None = None,
    adapter_reasoning_effort: str | None = None,
    env: Mapping[str, str] | None = None,
    default_model: str = DEFAULT_CODEX_MODEL,
    default_reasoning_effort: str = DEFAULT_CODEX_REASONING_EFFORT,
    stage: str | None = None,
    task_spec: Mapping[str, Any] | None = None,
    read_only: bool | None = None,
) -> ResolvedModelConfig:
    """Resolve Codex model and effort following strict precedence:

    task constraint > manifest profile > stage env > adapter/global env > provider default.
    """
    constraints = dict(task_constraints or {})
    manifest = dict(manifest_worker or {})
    resolved_env = dict(env or {})
    resolved_stage = resolve_codex_stage(
        stage=stage,
        task_constraints=constraints,
        task_spec=task_spec,
        read_only=read_only,
    )

    requested_model = _clean_str(
        constraints.get("codex_model")
        or (constraints.get("model") if constraints.get("worker_type") in (None, "codex") else None)
    )
    requested_effort = _clean_effort(
        constraints.get("codex_reasoning_effort") or constraints.get("reasoning_effort")
    )

    effective_model, model_source = _resolve_codex_field(
        requested=requested_model,
        manifest_value=manifest.get("model"),
        adapter_value=adapter_model,
        stage_env_var=CODEX_STAGE_MODEL_ENV_VARS[resolved_stage],
        global_env_var=CODEX_MODEL_ENV_VAR,
        resolved_env=resolved_env,
        default_value=default_model,
        normalizer=_clean_str,
    )
    effective_effort, effort_source = _resolve_codex_field(
        requested=requested_effort,
        manifest_value=manifest.get("reasoning_effort"),
        adapter_value=adapter_reasoning_effort,
        stage_env_var=CODEX_STAGE_REASONING_EFFORT_ENV_VARS[resolved_stage],
        global_env_var=CODEX_REASONING_EFFORT_ENV_VAR,
        resolved_env=resolved_env,
        default_value=default_reasoning_effort,
        normalizer=_clean_effort,
    )

    return ResolvedModelConfig(
        provider="codex",
        model=effective_model,
        reasoning_effort=effective_effort,
        requested_model=requested_model,
        requested_reasoning_effort=requested_effort,
        model_source=model_source,
        reasoning_effort_source=effort_source,
    )


def build_codex_model_cli_args(config: ResolvedModelConfig) -> list[str]:
    """Emit the single canonical argv slice for Codex model and effort."""
    args: list[str] = []
    if config.model:
        args.extend(["--model", config.model])
    if config.reasoning_effort:
        args.extend(["-c", f'model_reasoning_effort="{config.reasoning_effort}"'])
    return args


def _resolve_raw_antigravity_model(
    *,
    raw_requested_model: str | None,
    manifest: Mapping[str, Any],
    adapter_model: str | None,
    resolved_env: Mapping[str, str],
    default_model: str,
) -> tuple[str, ConfigSource]:
    """Resolve raw Antigravity model string and provenance."""
    if raw_requested_model is not None:
        return raw_requested_model, "task_override"
    if (manifest_model := _clean_str(manifest.get("model"))) is not None:
        return manifest_model, "worker_profile"
    if adapter_model is not None and _clean_str(adapter_model) is not None:
        return _clean_str(adapter_model) or default_model, "environment"
    if (
        env_model := _clean_str(
            resolved_env.get(ANTIGRAVITY_MODEL_ENV_VAR)
            or resolved_env.get("CODE_AGENT_GEMINI_MODEL")
        )
    ) is not None:
        return env_model, "environment"
    return default_model, "provider_default"


_SOURCE_PRECEDENCE: Final[dict[ConfigSource, int]] = {
    "task_override": 4,
    "worker_profile": 3,
    "environment": 2,
    "provider_default": 1,
}


def _resolve_independent_antigravity_effort(
    *,
    requested_effort: str | None,
    manifest: Mapping[str, Any],
    adapter_effort: str | None,
    resolved_env: Mapping[str, str],
) -> tuple[str | None, ConfigSource | None]:
    """Find the highest-precedence independently configured effort, if any."""
    if requested_effort is not None:
        return requested_effort, "task_override"
    if (manifest_effort := _clean_effort(manifest.get("reasoning_effort"))) is not None:
        return manifest_effort, "worker_profile"
    if adapter_effort is not None and _clean_effort(adapter_effort) is not None:
        return _clean_effort(adapter_effort), "environment"
    if (
        env_effort := _clean_effort(
            resolved_env.get(ANTIGRAVITY_REASONING_EFFORT_ENV_VAR)
            or resolved_env.get("CODE_AGENT_GEMINI_REASONING_EFFORT")
        )
    ) is not None:
        return env_effort, "environment"
    return None, None


def _resolve_raw_antigravity_effort(
    *,
    requested_effort: str | None,
    manifest: Mapping[str, Any],
    adapter_effort: str | None,
    resolved_env: Mapping[str, str],
    embedded_effort: str | None,
    model_source: ConfigSource,
    default_effort: str,
    raw_model: str,
    base_family: str,
) -> tuple[str | None, ConfigSource | None]:
    """Resolve raw Antigravity effort using layered source precedence."""
    ind_effort, ind_source = _resolve_independent_antigravity_effort(
        requested_effort=requested_effort,
        manifest=manifest,
        adapter_effort=adapter_effort,
        resolved_env=resolved_env,
    )
    if ind_effort is not None and ind_effort not in ANTIGRAVITY_REASONING_EFFORTS:
        allowed = ", ".join(sorted(ANTIGRAVITY_REASONING_EFFORTS))
        raise ValueError(
            f"Invalid Antigravity reasoning effort '{ind_effort}'. Allowed efforts: {allowed}."
        )

    if ind_effort is not None and embedded_effort is not None:
        assert ind_source is not None
        ind_prec = _SOURCE_PRECEDENCE[ind_source]
        model_prec = _SOURCE_PRECEDENCE[model_source]
        if ind_prec > model_prec:
            return ind_effort, ind_source
        if model_prec > ind_prec:
            return embedded_effort, model_source
        if ind_effort != embedded_effort:
            raise ValueError(
                f"Conflicting Antigravity model '{raw_model}' "
                f"(specifies effort '{embedded_effort}') "
                f"and {ind_source} reasoning effort '{ind_effort}'. "
                f"Specify base model family '{base_family}' or matching effort."
            )
        return ind_effort, ind_source

    if ind_effort is not None:
        return ind_effort, ind_source
    if embedded_effort is not None:
        return embedded_effort, model_source
    return default_effort, "provider_default"


def resolve_antigravity_model_config(
    *,
    task_constraints: Mapping[str, Any] | None = None,
    manifest_worker: Mapping[str, Any] | None = None,
    adapter_model: str | None = None,
    adapter_reasoning_effort: str | None = None,
    env: Mapping[str, str] | None = None,
    default_model: str = DEFAULT_ANTIGRAVITY_MODEL,
    default_reasoning_effort: str = DEFAULT_ANTIGRAVITY_REASONING_EFFORT,
) -> ResolvedModelConfig:
    """Resolve Antigravity model and effort following strict precedence:

    task constraint > manifest profile > adapter/env > provider default.
    Normalizes compound slugs (e.g. `gemini-3.8-flash-medium` -> `gemini-3.8-flash` + `medium`)
    and enforces precedence-aware conflict resolution.
    """
    constraints = dict(task_constraints or {})
    manifest = dict(manifest_worker or {})
    resolved_env = dict(env or {})

    raw_requested_model = _clean_str(
        constraints.get("antigravity_model")
        or (
            constraints.get("model")
            if constraints.get("worker_type") in (None, "antigravity")
            else None
        )
    )
    requested_effort = _clean_effort(
        constraints.get("antigravity_reasoning_effort") or constraints.get("reasoning_effort")
    )

    raw_model, model_source = _resolve_raw_antigravity_model(
        raw_requested_model=raw_requested_model,
        manifest=manifest,
        adapter_model=adapter_model,
        resolved_env=resolved_env,
        default_model=default_model,
    )
    base_family, embedded_effort = parse_antigravity_model_slug(raw_model)
    if base_family.lower().startswith("auto-"):
        raise ValueError(
            "Antigravity auto-* routing aliases cannot be used as execution models; "
            "specify an explicit model returned by `agy models`."
        )

    effective_effort, effort_source = _resolve_raw_antigravity_effort(
        requested_effort=requested_effort,
        manifest=manifest,
        adapter_effort=adapter_reasoning_effort,
        resolved_env=resolved_env,
        embedded_effort=embedded_effort,
        model_source=model_source,
        default_effort=default_reasoning_effort,
        raw_model=raw_model,
        base_family=base_family,
    )

    return ResolvedModelConfig(
        provider="antigravity",
        model=base_family,
        reasoning_effort=effective_effort,
        requested_model=raw_requested_model,
        requested_reasoning_effort=requested_effort,
        model_source=model_source,
        reasoning_effort_source=effort_source,
    )


def build_antigravity_model_cli_args(config: ResolvedModelConfig) -> list[str]:
    """Emit the single canonical argv slice for Antigravity model and effort."""
    args: list[str] = []
    if config.model:
        args.extend(["--model", config.model])
        if config.reasoning_effort:
            args.extend(["--effort", config.reasoning_effort])
    return args


def _merge_worker_profile_manifest(
    manifest_worker: Mapping[str, Any] | None,
    worker_profile: WorkerProfile | Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Merge optional worker_profile defaults into a manifest_worker copy."""
    manifest = dict(manifest_worker or {})
    if worker_profile is None:
        return manifest
    if isinstance(worker_profile, Mapping):
        if worker_profile.get("model") is not None:
            manifest.setdefault("model", worker_profile.get("model"))
        if worker_profile.get("reasoning_effort") is not None:
            manifest.setdefault("reasoning_effort", worker_profile.get("reasoning_effort"))
    elif hasattr(worker_profile, "model"):
        if worker_profile.model is not None:
            manifest.setdefault("model", worker_profile.model)
        if getattr(worker_profile, "reasoning_effort", None) is not None:
            manifest.setdefault("reasoning_effort", worker_profile.reasoning_effort)
    return manifest


def resolve_codex_model_execution(
    *,
    task_constraints: Mapping[str, Any] | None = None,
    manifest_worker: Mapping[str, Any] | None = None,
    worker_profile: WorkerProfile | Mapping[str, Any] | None = None,
    adapter_model: str | None = None,
    adapter_reasoning_effort: str | None = None,
    env: Mapping[str, str] | None = None,
    default_model: str = DEFAULT_CODEX_MODEL,
    default_reasoning_effort: str = DEFAULT_CODEX_REASONING_EFFORT,
    stage: str | None = None,
    task_spec: Mapping[str, Any] | None = None,
    read_only: bool | None = None,
) -> ModelExecutionMetadata:
    """Resolve authoritative ModelExecutionMetadata for a Codex run."""
    manifest = _merge_worker_profile_manifest(manifest_worker, worker_profile)
    return resolve_codex_model_config(
        task_constraints=task_constraints,
        manifest_worker=manifest,
        adapter_model=adapter_model,
        adapter_reasoning_effort=adapter_reasoning_effort,
        env=env,
        default_model=default_model,
        default_reasoning_effort=default_reasoning_effort,
        stage=stage,
        task_spec=task_spec,
        read_only=read_only,
    ).to_metadata()


def resolve_antigravity_model_execution(
    *,
    task_constraints: Mapping[str, Any] | None = None,
    manifest_worker: Mapping[str, Any] | None = None,
    worker_profile: WorkerProfile | Mapping[str, Any] | None = None,
    adapter_model: str | None = None,
    adapter_reasoning_effort: str | None = None,
    env: Mapping[str, str] | None = None,
    default_model: str = DEFAULT_ANTIGRAVITY_MODEL,
    default_reasoning_effort: str = DEFAULT_ANTIGRAVITY_REASONING_EFFORT,
) -> ModelExecutionMetadata:
    """Resolve authoritative ModelExecutionMetadata for an Antigravity run."""
    manifest = _merge_worker_profile_manifest(manifest_worker, worker_profile)
    return resolve_antigravity_model_config(
        task_constraints=task_constraints,
        manifest_worker=manifest,
        adapter_model=adapter_model,
        adapter_reasoning_effort=adapter_reasoning_effort,
        env=env,
        default_model=default_model,
        default_reasoning_effort=default_reasoning_effort,
    ).to_metadata()


def resolve_worker_model_execution(
    provider: str,
    *,
    task_constraints: Mapping[str, Any] | None = None,
    worker_profile: WorkerProfile | Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
    default_model: str | None = None,
    default_reasoning_effort: str | None = None,
    stage: str | None = None,
    task_spec: Mapping[str, Any] | None = None,
    read_only: bool | None = None,
) -> ModelExecutionMetadata | None:
    """Resolve authoritative execution metadata before/at worker dispatch."""
    norm_provider = provider.strip().lower() if isinstance(provider, str) else ""
    effective_env = os.environ if environ is None else environ
    try:
        if norm_provider == "codex":
            return resolve_codex_model_execution(
                task_constraints=task_constraints,
                worker_profile=worker_profile,
                env=effective_env,
                default_model=default_model or DEFAULT_CODEX_MODEL,
                default_reasoning_effort=default_reasoning_effort or DEFAULT_CODEX_REASONING_EFFORT,
                stage=stage,
                task_spec=task_spec,
                read_only=read_only,
            )
        if norm_provider in ("antigravity", "gemini"):
            return resolve_antigravity_model_execution(
                task_constraints=task_constraints,
                worker_profile=worker_profile,
                env=effective_env,
                default_model=default_model or DEFAULT_ANTIGRAVITY_MODEL,
                default_reasoning_effort=(
                    default_reasoning_effort or DEFAULT_ANTIGRAVITY_REASONING_EFFORT
                ),
            )
    except ValueError:
        return None
    return None


def stamp_native_agent_model_execution(
    result: WorkerResult,
    model_execution: ModelExecutionMetadata | None,
    *,
    runtime_mode: Any = "native_agent",
) -> WorkerResult:
    """Stamp authoritative model_execution onto WorkerResult and budget_usage.

    - If model_execution is None and result.model_execution is None, returns result unchanged.
    - Preserves existing result.model_execution if already set; otherwise populates it.
    - When runtime_mode is native_agent, ensures result.budget_usage contains
      {"native_agent": {..., "model_execution": effective_model_execution.model_dump(mode="json")}}
      without overwriting other keys in budget_usage or budget_usage["native_agent"].
    """
    if result is None or not isinstance(result, WorkerResult):
        return result
    effective_model_execution = result.model_execution or model_execution
    if effective_model_execution is None:
        return result

    if result.model_execution is None:
        result.model_execution = effective_model_execution

    mode_str = getattr(runtime_mode, "value", str(runtime_mode)).strip().lower()
    if mode_str in ("native_agent", "worker_runtime_mode.native_agent"):
        budget_usage = dict(result.budget_usage or {})
        native_agent_data = dict(budget_usage.get("native_agent") or {})
        if "model_execution" not in native_agent_data or not native_agent_data["model_execution"]:
            native_agent_data["model_execution"] = effective_model_execution.model_dump(mode="json")
        budget_usage["native_agent"] = native_agent_data
        result.budget_usage = budget_usage

    return result
