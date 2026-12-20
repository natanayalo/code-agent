"""Matched-pair reliability comparison, fixed-seed bootstrap CIs, and sequential checks."""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from db.enums import CostUnit
from db.worker_reliability_models import BenchmarkPairOutcome
from evaluation.worker_reliability_policy import ReliabilityThresholds, WorkerReliabilityPolicy

DecisionStatus = Literal[
    "collecting_pilot",
    "pilot_complete_collecting",
    "collecting",
    "ready_for_review_adopt_candidate",
    "ready_for_review_retain_baseline",
    "inconclusive",
]


def _quantile(sorted_values: list[float], q: float) -> float:
    pos = (len(sorted_values) - 1) * q
    low = int(pos)
    high = min(low + 1, len(sorted_values) - 1)
    frac = pos - low
    return sorted_values[low] * (1.0 - frac) + sorted_values[high] * frac


class MatchedPairRecord(BaseModel):
    """Normalized matched-pair observation used by comparison estimator."""

    model_config = ConfigDict(extra="forbid")

    pair_group: str
    comparison_version: str
    is_valid_pair: bool = True
    exclusion_reason: str | None = None
    baseline_verified_delivery: bool = False
    candidate_verified_delivery: bool = False
    baseline_latency_seconds: float | None = None
    candidate_latency_seconds: float | None = None
    baseline_cost_value: float | None = None
    candidate_cost_value: float | None = None
    baseline_cost_unit: str = CostUnit.UNKNOWN.value
    candidate_cost_unit: str = CostUnit.UNKNOWN.value
    baseline_usage_available: bool = False
    candidate_usage_available: bool = False
    recorded_at: datetime | None = None


def pair_from_orm(row: BenchmarkPairOutcome) -> MatchedPairRecord:
    """Convert ORM BenchmarkPairOutcome to normalized MatchedPairRecord."""
    return MatchedPairRecord(
        pair_group=row.pair_group,
        comparison_version=row.comparison_version,
        is_valid_pair=row.is_valid_pair,
        exclusion_reason=row.exclusion_reason,
        baseline_verified_delivery=row.baseline_verified_delivery,
        candidate_verified_delivery=row.candidate_verified_delivery,
        baseline_latency_seconds=row.baseline_latency_seconds,
        candidate_latency_seconds=row.candidate_latency_seconds,
        baseline_cost_value=row.baseline_cost_value,
        candidate_cost_value=row.candidate_cost_value,
        baseline_cost_unit=row.baseline_cost_unit.value,
        candidate_cost_unit=row.candidate_cost_unit.value,
        baseline_usage_available=row.baseline_usage_available,
        candidate_usage_available=row.candidate_usage_available,
        recorded_at=row.recorded_at,
    )


class BootstrapInterval(BaseModel):
    """Bonferroni-adjusted paired bootstrap confidence interval."""

    model_config = ConfigDict(extra="forbid")

    point_estimate: float
    ci_low: float
    ci_high: float
    alpha: float
    confidence_level: float
    resamples: int


class ArmComparisonSummary(BaseModel):
    """Matched-pair summary metrics for baseline or candidate worker arm."""

    model_config = ConfigDict(extra="forbid")

    worker_type: str
    valid_pairs: int
    verified_delivery_count: int
    verified_delivery_rate: float
    cost_unit: str
    cost_coverage_rate: float
    usage_coverage_rate: float
    unknown_cost_count: int
    total_cost_value: float | None
    cost_per_verified_delivery: float | None


class PairedComparisonResult(BaseModel):
    """Complete sequential comparison report under a pinned comparison_version."""

    model_config = ConfigDict(extra="forbid")

    comparison_version: str
    policy_version: str
    baseline_worker: str
    candidate_worker: str
    total_pairs_seen: int
    valid_pairs: int
    excluded_pairs: int
    exclusion_reasons: dict[str, int] = Field(default_factory=dict)
    pilot_completed: bool
    current_checkpoint: int | None
    next_checkpoint: int | None
    decision_checkpoint: int | None
    decision_status: DecisionStatus
    qualifies_for_review: bool
    trigger_reason: str | None = None
    recommended_action: Literal["none", "adopt_candidate", "retain_baseline"] = "none"
    bonferroni_alpha: float
    baseline: ArmComparisonSummary
    candidate: ArmComparisonSummary
    verified_delivery_diff: BootstrapInterval | None = None
    cost_ratio: BootstrapInterval | None = None
    cost_comparison_suppressed: bool = True
    cost_suppression_reason: str | None = None
    evidence_digest: str


def _has_priced_cost(cost_value: float | None, cost_unit: str, usage_available: bool) -> bool:
    return (
        usage_available
        and cost_value is not None
        and cost_value >= 0.0
        and cost_unit in {CostUnit.USD.value, CostUnit.STANDARD_CREDITS.value}
    )


def _is_complete_cost_pair(pair: MatchedPairRecord) -> bool:
    return (
        _has_priced_cost(
            pair.baseline_cost_value,
            pair.baseline_cost_unit,
            pair.baseline_usage_available,
        )
        and _has_priced_cost(
            pair.candidate_cost_value,
            pair.candidate_cost_unit,
            pair.candidate_usage_available,
        )
        and pair.baseline_cost_unit == pair.candidate_cost_unit
    )


def _summarize_arm(
    worker_type: str,
    pairs: Sequence[MatchedPairRecord],
    *,
    is_candidate: bool,
) -> ArmComparisonSummary:
    n = len(pairs)
    verified = 0
    priced_verified = 0
    priced_count = 0
    usage_count = 0
    total_cost = 0.0
    units: Counter[str] = Counter()

    for pair in pairs:
        v = pair.candidate_verified_delivery if is_candidate else pair.baseline_verified_delivery
        c_val = pair.candidate_cost_value if is_candidate else pair.baseline_cost_value
        c_unit = pair.candidate_cost_unit if is_candidate else pair.baseline_cost_unit
        u_avail = pair.candidate_usage_available if is_candidate else pair.baseline_usage_available
        if v:
            verified += 1
        if u_avail:
            usage_count += 1
        if _has_priced_cost(c_val, c_unit, u_avail):
            priced_count += 1
            total_cost += float(c_val or 0.0)
            units[c_unit] += 1
            if v:
                priced_verified += 1

    dominant_unit = units.most_common(1)[0][0] if len(units) == 1 else CostUnit.UNKNOWN.value
    has_cost = priced_count > 0 and len(units) == 1
    return ArmComparisonSummary(
        worker_type=worker_type,
        valid_pairs=n,
        verified_delivery_count=verified,
        verified_delivery_rate=round(verified / n, 4) if n else 0.0,
        cost_unit=dominant_unit,
        cost_coverage_rate=round(priced_count / n, 4) if n else 0.0,
        usage_coverage_rate=round(usage_count / n, 4) if n else 0.0,
        unknown_cost_count=n - priced_count,
        total_cost_value=round(total_cost, 6) if has_cost else None,
        cost_per_verified_delivery=(
            round(total_cost / priced_verified, 6) if has_cost and priced_verified > 0 else None
        ),
    )


def _check_cost_comparison_eligibility(
    baseline: ArmComparisonSummary,
    candidate: ArmComparisonSummary,
    thresholds: ReliabilityThresholds,
) -> str | None:
    if baseline.verified_delivery_count == 0 or candidate.verified_delivery_count == 0:
        return "zero_verified_deliveries"
    if (
        baseline.cost_unit == CostUnit.UNKNOWN.value
        or candidate.cost_unit == CostUnit.UNKNOWN.value
    ):
        return "unknown_cost_unit"
    if baseline.cost_unit != candidate.cost_unit:
        return f"cost_unit_mismatch:{baseline.cost_unit}_vs_{candidate.cost_unit}"
    if (
        baseline.cost_coverage_rate < thresholds.min_cost_coverage_rate
        or candidate.cost_coverage_rate < thresholds.min_cost_coverage_rate
    ):
        return (
            f"insufficient_cost_coverage:"
            f"baseline={baseline.cost_coverage_rate:.3f},"
            f"candidate={candidate.cost_coverage_rate:.3f}"
        )
    if (baseline.total_cost_value or 0.0) <= 0.0:
        return "zero_baseline_cost"
    return None


def _compute_point_cost_ratio(
    b_ver: list[float],
    c_ver: list[float],
    b_cost: list[float],
    c_cost: list[float],
    complete_cost: list[bool],
) -> tuple[float | None, str | None]:
    bv_cost_total = sum(v for v, ok in zip(b_ver, complete_cost, strict=True) if ok)
    cv_cost_total = sum(v for v, ok in zip(c_ver, complete_cost, strict=True) if ok)
    bc_cost_total = sum(b_cost)
    cc_cost_total = sum(c_cost)
    if bv_cost_total <= 0.0 or cv_cost_total <= 0.0:
        return None, "zero_verified_deliveries"
    if bc_cost_total <= 0.0:
        return None, "zero_baseline_cost"
    return (cc_cost_total / cv_cost_total) / (bc_cost_total / bv_cost_total), None


def _make_interval(
    sorted_samples: list[float],
    point_estimate: float,
    thresholds: ReliabilityThresholds,
) -> BootstrapInterval:
    bonf_alpha = thresholds.bonferroni_alpha
    q_low = bonf_alpha / 2.0
    return BootstrapInterval(
        point_estimate=point_estimate,
        ci_low=_quantile(sorted_samples, q_low),
        ci_high=_quantile(sorted_samples, 1.0 - q_low),
        alpha=round(bonf_alpha, 6),
        confidence_level=round(1.0 - bonf_alpha, 6),
        resamples=thresholds.bootstrap_resamples,
    )


def _bootstrap_paired_estimates(
    pairs: Sequence[MatchedPairRecord],
    thresholds: ReliabilityThresholds,
    *,
    compute_cost_ratio: bool,
) -> tuple[BootstrapInterval | None, BootstrapInterval | None, str | None]:
    n = len(pairs)
    if n == 0:
        return None, None, "no_valid_pairs"

    resamples = thresholds.bootstrap_resamples
    rng = random.Random(thresholds.bootstrap_seed)
    b_ver = [1.0 if p.baseline_verified_delivery else 0.0 for p in pairs]
    c_ver = [1.0 if p.candidate_verified_delivery else 0.0 for p in pairs]
    complete_cost = [_is_complete_cost_pair(p) for p in pairs]
    b_cost = [
        float(p.baseline_cost_value or 0.0) if ok else 0.0
        for p, ok in zip(pairs, complete_cost, strict=True)
    ]
    c_cost = [
        float(p.candidate_cost_value or 0.0) if ok else 0.0
        for p, ok in zip(pairs, complete_cost, strict=True)
    ]

    point_diff = (sum(c_ver) - sum(b_ver)) / n
    point_ratio, cost_suppression = (
        _compute_point_cost_ratio(b_ver, c_ver, b_cost, c_cost, complete_cost)
        if compute_cost_ratio
        else (None, None)
    )

    diffs: list[float] = []
    ratios: list[float] = []
    indices = list(range(n))
    for _ in range(resamples):
        drawn = rng.choices(indices, k=n)
        bv = sum(b_ver[idx] for idx in drawn)
        cv = sum(c_ver[idx] for idx in drawn)
        diffs.append((cv - bv) / n)
        if point_ratio is None:
            continue
        bv_sub = sum(b_ver[idx] for idx in drawn if complete_cost[idx])
        cv_sub = sum(c_ver[idx] for idx in drawn if complete_cost[idx])
        bc_sub = sum(b_cost[idx] for idx in drawn if complete_cost[idx])
        cc_sub = sum(c_cost[idx] for idx in drawn if complete_cost[idx])
        if bv_sub > 0.0 and cv_sub > 0.0 and bc_sub > 0.0:
            ratios.append((cc_sub / cv_sub) / (bc_sub / bv_sub))

    diffs.sort()
    diff_interval = _make_interval(diffs, point_diff, thresholds)
    if not compute_cost_ratio or point_ratio is None:
        return diff_interval, None, cost_suppression
    if len(ratios) < int(resamples * 0.95):
        return diff_interval, None, "unstable_verified_delivery_denominator"
    ratios.sort()
    return diff_interval, _make_interval(ratios, point_ratio, thresholds), None


def _evaluate_checkpoint_decision(
    diff_ci: BootstrapInterval,
    ratio_ci: BootstrapInterval | None,
    thresholds: ReliabilityThresholds,
) -> tuple[DecisionStatus, bool, str, Literal["none", "adopt_candidate", "retain_baseline"]] | None:
    if diff_ci.ci_low >= thresholds.verified_delivery_gain_pp:
        return (
            "ready_for_review_adopt_candidate",
            True,
            "verified_delivery_gain",
            "adopt_candidate",
        )
    if (
        ratio_ci is not None
        and ratio_ci.ci_high <= (1.0 - thresholds.cost_reduction_ratio)
        and diff_ci.ci_low >= -thresholds.non_inferiority_max_loss_pp
    ):
        return (
            "ready_for_review_adopt_candidate",
            True,
            "cost_reduction_non_inferior",
            "adopt_candidate",
        )
    if diff_ci.ci_high <= -thresholds.harm_loss_pp:
        return (
            "ready_for_review_retain_baseline",
            True,
            "correctness_harm",
            "retain_baseline",
        )
    return None


_NUMERIC_GROUP_PREFIX = re.compile(r"^(\d+)-")


def _pair_sort_key(pair: MatchedPairRecord) -> tuple[int, int, str, str]:
    match = _NUMERIC_GROUP_PREFIX.match(pair.pair_group)
    if match:
        return (0, int(match.group(1)), "", pair.pair_group)
    if pair.recorded_at is not None:
        ts = (
            pair.recorded_at.astimezone(UTC)
            if pair.recorded_at.tzinfo is not None
            else pair.recorded_at.replace(tzinfo=UTC)
        )
        return (1, 0, ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), pair.pair_group)
    return (1, 0, "", pair.pair_group)


def _filter_cohort_pairs(
    pairs: Sequence[MatchedPairRecord | BenchmarkPairOutcome],
    comparison_version: str,
) -> tuple[list[MatchedPairRecord], Counter[str]]:
    valid: list[MatchedPairRecord] = []
    exclusions: Counter[str] = Counter()
    for raw in pairs:
        pair = pair_from_orm(raw) if isinstance(raw, BenchmarkPairOutcome) else raw
        if pair.comparison_version != comparison_version:
            exclusions["cohort_version_mismatch"] += 1
            continue
        if not pair.is_valid_pair:
            exclusions[pair.exclusion_reason or "invalid_pair"] += 1
            continue
        valid.append(pair)
    return sorted(valid, key=_pair_sort_key), exclusions


@dataclass(frozen=True)
class _ComparisonEstimate:
    baseline: ArmComparisonSummary
    candidate: ArmComparisonSummary
    delivery: BootstrapInterval | None
    cost: BootstrapInterval | None
    cost_suppression: str | None


def _estimate(
    pairs: Sequence[MatchedPairRecord], policy: WorkerReliabilityPolicy
) -> _ComparisonEstimate:
    baseline = _summarize_arm(policy.baseline_worker, pairs, is_candidate=False)
    candidate = _summarize_arm(policy.candidate_worker, pairs, is_candidate=True)
    suppression = _check_cost_comparison_eligibility(baseline, candidate, policy.thresholds)
    delivery, cost, bootstrap_suppression = _bootstrap_paired_estimates(
        pairs, policy.thresholds, compute_cost_ratio=suppression is None
    )
    return _ComparisonEstimate(
        baseline, candidate, delivery, cost, suppression or bootstrap_suppression
    )


def _evidence_digest(
    pairs: Sequence[MatchedPairRecord], exclusions: Counter[str], cohort_version: str
) -> str:
    evidence = {
        "comparison_version": cohort_version,
        "pairs": [pair.model_dump(mode="json") for pair in pairs],
        "exclusions": dict(exclusions),
    }
    return hashlib.sha256(
        json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def evaluate_paired_comparison(
    pairs: Sequence[MatchedPairRecord | BenchmarkPairOutcome],
    *,
    policy: WorkerReliabilityPolicy,
) -> PairedComparisonResult:
    """Run deterministic matched-pair filtering and group-sequential bootstrap evaluation."""
    thresholds = policy.thresholds
    cohort_version = policy.comparison_version
    valid_pairs, exclusions = _filter_cohort_pairs(pairs, cohort_version)
    n_valid = len(valid_pairs)

    checkpoints = tuple(sorted(thresholds.checkpoints))
    pilot_completed = n_valid >= thresholds.pilot_size
    decision_status: DecisionStatus = (
        "pilot_complete_collecting" if pilot_completed else "collecting_pilot"
    )
    qualifies = False
    trigger_reason: str | None = None
    recommended_action: Literal["none", "adopt_candidate", "retain_baseline"] = "none"
    decision_checkpoint: int | None = None
    current_checkpoint: int | None = thresholds.pilot_size if pilot_completed else None
    next_checkpoint: int | None = thresholds.pilot_size if not pilot_completed else checkpoints[0]
    estimate: _ComparisonEstimate | None = None

    for idx, cp in enumerate(checkpoints):
        if n_valid < cp:
            break
        current_checkpoint = cp
        next_checkpoint = checkpoints[idx + 1] if idx + 1 < len(checkpoints) else None
        estimate = _estimate(valid_pairs[:cp], policy)
        if estimate.delivery is None:
            continue
        decision = _evaluate_checkpoint_decision(estimate.delivery, estimate.cost, thresholds)
        if decision is not None:
            decision_status, qualifies, trigger_reason, recommended_action = decision
            decision_checkpoint = cp
            break
        decision_status = "inconclusive" if cp == checkpoints[-1] else "collecting"
        if cp == checkpoints[-1]:
            decision_checkpoint = cp

    if estimate is None or (decision_checkpoint is None and n_valid != current_checkpoint):
        estimate = _estimate(valid_pairs, policy)

    return PairedComparisonResult(
        comparison_version=cohort_version,
        policy_version=policy.policy_version,
        baseline_worker=policy.baseline_worker,
        candidate_worker=policy.candidate_worker,
        total_pairs_seen=n_valid + sum(exclusions.values()),
        valid_pairs=n_valid,
        excluded_pairs=sum(exclusions.values()),
        exclusion_reasons=dict(sorted(exclusions.items())),
        pilot_completed=pilot_completed,
        current_checkpoint=current_checkpoint,
        next_checkpoint=next_checkpoint,
        decision_checkpoint=decision_checkpoint,
        decision_status=decision_status,
        qualifies_for_review=qualifies,
        trigger_reason=trigger_reason,
        recommended_action=recommended_action,
        bonferroni_alpha=round(thresholds.bonferroni_alpha, 6),
        baseline=estimate.baseline,
        candidate=estimate.candidate,
        verified_delivery_diff=estimate.delivery,
        cost_ratio=estimate.cost,
        cost_comparison_suppressed=estimate.cost_suppression is not None,
        cost_suppression_reason=estimate.cost_suppression,
        evidence_digest=_evidence_digest(valid_pairs, exclusions, cohort_version),
    )
