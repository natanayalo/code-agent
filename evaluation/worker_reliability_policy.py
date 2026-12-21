"""Versioned WorkerReliabilityPolicy and cohort comparison_version derivation."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from db.enums import CanonicalStage
from evaluation.provider_reliability_models import ExecutionIdentity
from workers.codex_usage import CODEX_PRICING_VERSION
from workers.model_config import resolve_antigravity_model_config, resolve_codex_model_config

DEFAULT_POLICY_VERSION = "worker-reliability-policy-v1"
PILOT_CHECKPOINT = 20
SEQUENTIAL_CHECKPOINTS: tuple[int, ...] = (40, 80, 160)
DEFAULT_BOOTSTRAP_RESAMPLES = 10_000
DEFAULT_BOOTSTRAP_SEED = 20261218
DEFAULT_ALPHA = 0.05
DEFAULT_MIN_COST_COVERAGE_RATE = 0.90

ALL_COMPARE_STAGES: tuple[str, ...] = (
    CanonicalStage.SCOUT.value,
    CanonicalStage.INVESTIGATION.value,
    CanonicalStage.CODING.value,
    CanonicalStage.VERIFICATION.value,
    CanonicalStage.REVIEW.value,
)


class StrictPolicyModel(BaseModel):
    """Base model forbidding unexpected fields in reliability policies."""

    model_config = ConfigDict(extra="forbid")


class ReliabilityThresholds(StrictPolicyModel):
    """Statistical checkpoints and decision thresholds for paired comparisons."""

    pilot_size: int = Field(default=PILOT_CHECKPOINT, ge=1)
    checkpoints: tuple[int, ...] = Field(default=SEQUENTIAL_CHECKPOINTS, min_length=1)
    alpha: float = Field(default=DEFAULT_ALPHA, gt=0.0, lt=1.0)
    bootstrap_resamples: int = Field(default=DEFAULT_BOOTSTRAP_RESAMPLES, ge=100)
    bootstrap_seed: int = Field(default=DEFAULT_BOOTSTRAP_SEED)
    verified_delivery_gain_pp: float = Field(default=0.10, gt=0.0, le=1.0)
    cost_reduction_ratio: float = Field(default=0.15, gt=0.0, lt=1.0)
    non_inferiority_max_loss_pp: float = Field(default=0.05, ge=0.0, le=1.0)
    harm_loss_pp: float = Field(default=0.05, gt=0.0, le=1.0)
    min_cost_coverage_rate: float = Field(default=DEFAULT_MIN_COST_COVERAGE_RATE, gt=0.0, le=1.0)

    @property
    def bonferroni_alpha(self) -> float:
        """Per-checkpoint Bonferroni-adjusted two-sided alpha across planned looks."""
        return self.alpha / len(self.checkpoints)


def build_default_stage_configs(
    env: Mapping[str, str] | None = None,
) -> dict[str, dict[str, ExecutionIdentity]]:
    """Resolve current expected per-stage identities via workers.model_config."""
    codex_scout = resolve_codex_model_config(stage="scout", env=env)
    codex_investigation = resolve_codex_model_config(stage="investigation", env=env)
    codex_coding = resolve_codex_model_config(stage="coding", env=env)
    codex_verification = resolve_codex_model_config(stage="verification", env=env)
    codex_review = resolve_codex_model_config(stage="review", env=env)
    antigravity = resolve_antigravity_model_config(env=env)
    agy_identity = ExecutionIdentity(
        provider="antigravity",
        model=antigravity.model,
        reasoning_effort=antigravity.reasoning_effort,
    )
    return {
        "codex": {
            CanonicalStage.SCOUT.value: ExecutionIdentity(
                provider="codex",
                model=codex_scout.model,
                reasoning_effort=codex_scout.reasoning_effort,
            ),
            CanonicalStage.INVESTIGATION.value: ExecutionIdentity(
                provider="codex",
                model=codex_investigation.model,
                reasoning_effort=codex_investigation.reasoning_effort,
            ),
            CanonicalStage.CODING.value: ExecutionIdentity(
                provider="codex",
                model=codex_coding.model,
                reasoning_effort=codex_coding.reasoning_effort,
            ),
            CanonicalStage.VERIFICATION.value: ExecutionIdentity(
                provider="codex",
                model=codex_verification.model,
                reasoning_effort=codex_verification.reasoning_effort,
            ),
            CanonicalStage.REVIEW.value: ExecutionIdentity(
                provider="codex",
                model=codex_review.model,
                reasoning_effort=codex_review.reasoning_effort,
            ),
        },
        "antigravity": {stage: agy_identity for stage in ALL_COMPARE_STAGES},
    }


def _stable_digest(payload: Any, *, prefix: str = "") -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return f"{prefix}{digest[:20]}" if prefix else digest


class WorkerReliabilityPolicy(StrictPolicyModel):
    """Versioned reliability evaluation policy deriving cohort comparison_version."""

    policy_version: str = Field(default=DEFAULT_POLICY_VERSION, min_length=1)
    task_type: Literal["read_only_investigation", "mutation", "all"] = "read_only_investigation"
    mode: Literal["paired_benchmark", "live_operational"] = "paired_benchmark"
    baseline_worker: str = Field(default="codex", min_length=1)
    candidate_worker: str = Field(default="antigravity", min_length=1)
    baseline_identity_override: ExecutionIdentity | None = None
    candidate_identity_override: ExecutionIdentity | None = None
    stage_configs: dict[str, dict[str, ExecutionIdentity]] = Field(
        default_factory=build_default_stage_configs
    )
    pricing_version: dict[str, str | None] = Field(
        default_factory=lambda: {
            "codex": CODEX_PRICING_VERSION,
            "antigravity": None,
        }
    )
    thresholds: ReliabilityThresholds = Field(default_factory=ReliabilityThresholds)
    prompt_set_digest: str = Field(default="default-prompts-v1", min_length=1)
    acceptance_rules_digest: str = Field(default="default-acceptance-v1", min_length=1)

    @property
    def comparison_version(self) -> str:
        """Deterministic cohort version changing on any model, effort, pricing, or rule edit."""
        same_provider = self.baseline_worker == self.candidate_worker
        overridden: set[str] = set()
        if self.baseline_identity_override is not None and (
            not same_provider or self.candidate_identity_override is not None
        ):
            overridden.add(self.baseline_worker)
        if self.candidate_identity_override is not None and (
            not same_provider or self.baseline_identity_override is not None
        ):
            overridden.add(self.candidate_worker)
        canonical: dict[str, Any] = {
            "policy_version": self.policy_version,
            "task_type": self.task_type,
            "mode": self.mode,
            "baseline_worker": self.baseline_worker,
            "candidate_worker": self.candidate_worker,
            "stage_configs": {
                provider: {stage: ident.model_dump(mode="json") for stage, ident in stages.items()}
                for provider, stages in sorted(self.stage_configs.items())
                if provider not in overridden
            },
            "pricing_version": dict(sorted(self.pricing_version.items())),
            "thresholds": self.thresholds.model_dump(mode="json"),
            "prompt_set_digest": self.prompt_set_digest,
            "acceptance_rules_digest": self.acceptance_rules_digest,
        }
        if self.baseline_identity_override is not None:
            canonical["baseline_identity_override"] = self.baseline_identity_override.model_dump(
                mode="json"
            )
        if self.candidate_identity_override is not None:
            canonical["candidate_identity_override"] = self.candidate_identity_override.model_dump(
                mode="json"
            )
        return _stable_digest(canonical, prefix="cohort-")

    def expected_stage_configs_for_provider(self, provider: str) -> dict[str, ExecutionIdentity]:
        """Return expected stage->ExecutionIdentity mapping for a given provider."""
        return dict(self.stage_configs.get(provider, {}))

    def expected_stage_configs_for_arm(
        self, arm: Literal["baseline", "candidate"]
    ) -> dict[str, ExecutionIdentity]:
        """Return expected stage->ExecutionIdentity mapping for one benchmark arm."""
        override = (
            self.baseline_identity_override
            if arm == "baseline"
            else self.candidate_identity_override
        )
        if override is not None:
            return {stage: override for stage in ALL_COMPARE_STAGES}
        provider = self.baseline_worker if arm == "baseline" else self.candidate_worker
        return self.expected_stage_configs_for_provider(provider)

    @classmethod
    def _env_identity_override(
        cls,
        source: Mapping[str, str],
        provider: str,
        model_var: str,
        effort_var: str,
    ) -> ExecutionIdentity | None:
        model = (source.get(model_var) or "").strip()
        if not model:
            return None
        effort = (source.get(effort_var) or "").strip() or None
        return ExecutionIdentity(provider=provider, model=model, reasoning_effort=effort)

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        task_type: Literal["read_only_investigation", "mutation", "all"] = (
            "read_only_investigation"
        ),
        mode: Literal["paired_benchmark", "live_operational"] = "paired_benchmark",
        baseline_worker: str | None = None,
        candidate_worker: str | None = None,
        baseline_identity_override: ExecutionIdentity | None = None,
        candidate_identity_override: ExecutionIdentity | None = None,
        prompt_set_digest: str | None = None,
        acceptance_rules_digest: str | None = None,
    ) -> WorkerReliabilityPolicy:
        """Instantiate policy resolving current stage model configs from environment."""
        source = os.environ if env is None else env
        resolved_baseline = (
            baseline_worker
            or (source.get("CODE_AGENT_WORKER_RELIABILITY_BASELINE_WORKER") or "").strip()
            or "codex"
        )
        resolved_candidate = (
            candidate_worker
            or (source.get("CODE_AGENT_WORKER_RELIABILITY_CANDIDATE_WORKER") or "").strip()
            or "antigravity"
        )
        resolved_b_override = (
            baseline_identity_override
            if baseline_identity_override is not None
            else cls._env_identity_override(
                source,
                resolved_baseline,
                "CODE_AGENT_WORKER_RELIABILITY_BASELINE_MODEL",
                "CODE_AGENT_WORKER_RELIABILITY_BASELINE_EFFORT",
            )
        )
        resolved_c_override = (
            candidate_identity_override
            if candidate_identity_override is not None
            else cls._env_identity_override(
                source,
                resolved_candidate,
                "CODE_AGENT_WORKER_RELIABILITY_CANDIDATE_MODEL",
                "CODE_AGENT_WORKER_RELIABILITY_CANDIDATE_EFFORT",
            )
        )
        return cls(
            task_type=task_type,
            mode=mode,
            baseline_worker=resolved_baseline,
            candidate_worker=resolved_candidate,
            baseline_identity_override=resolved_b_override,
            candidate_identity_override=resolved_c_override,
            stage_configs=build_default_stage_configs(source),
            prompt_set_digest=prompt_set_digest
            or source.get("CODE_AGENT_WORKER_RELIABILITY_PROMPT_DIGEST", "default-prompts-v1"),
            acceptance_rules_digest=acceptance_rules_digest
            or source.get(
                "CODE_AGENT_WORKER_RELIABILITY_ACCEPTANCE_DIGEST", "default-acceptance-v1"
            ),
        )
