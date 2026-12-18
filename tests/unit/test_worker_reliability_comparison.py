"""Checkpoint and accounting boundaries for paired reliability analysis."""

import pytest

from evaluation.worker_reliability_comparison import (
    BootstrapInterval,
    MatchedPairRecord,
    _evaluate_checkpoint_decision,
    evaluate_paired_comparison,
)
from evaluation.worker_reliability_policy import ReliabilityThresholds, WorkerReliabilityPolicy


def _interval(low: float, high: float) -> BootstrapInterval:
    return BootstrapInterval(
        point_estimate=(low + high) / 2,
        ci_low=low,
        ci_high=high,
        alpha=0.05 / 3,
        confidence_level=1 - 0.05 / 3,
        resamples=10_000,
    )


@pytest.mark.parametrize(
    ("delivery", "cost", "expected"),
    [
        ((0.10, 0.20), None, "verified_delivery_gain"),
        ((0.099, 0.20), None, None),
        ((-0.05, 0.10), (0.70, 0.85), "cost_reduction_non_inferior"),
        ((-0.051, 0.10), (0.70, 0.85), None),
        ((-0.05, 0.10), (0.70, 0.851), None),
        ((-0.20, -0.05), None, "correctness_harm"),
        ((-0.20, -0.049), None, None),
    ],
)
def test_decision_thresholds(delivery, cost, expected):
    decision = _evaluate_checkpoint_decision(
        _interval(*delivery), _interval(*cost) if cost else None, ReliabilityThresholds()
    )
    assert (decision[2] if decision else None) == expected


def _pairs(policy, size, **updates):
    values = {
        "comparison_version": policy.comparison_version,
        "baseline_verified_delivery": True,
        "candidate_verified_delivery": True,
        "baseline_cost_value": 1,
        "candidate_cost_value": 1,
        "baseline_cost_unit": "usd",
        "candidate_cost_unit": "usd",
        "baseline_usage_available": True,
        "candidate_usage_available": True,
        **updates,
    }
    return [MatchedPairRecord(pair_group=f"{index:03}", **values) for index in range(size)]


@pytest.mark.parametrize(
    ("count", "current", "next_count", "status"),
    [
        (19, None, 20, "collecting_pilot"),
        (20, 20, 40, "pilot_complete_collecting"),
        (39, 20, 40, "pilot_complete_collecting"),
        (40, 40, 80, "collecting"),
        (79, 40, 80, "collecting"),
        (80, 80, 160, "collecting"),
        (159, 80, 160, "collecting"),
        (160, 160, None, "inconclusive"),
    ],
)
def test_checkpoint_progress(count, current, next_count, status):
    policy = WorkerReliabilityPolicy(thresholds=ReliabilityThresholds(bootstrap_resamples=100))
    result = evaluate_paired_comparison(_pairs(policy, count), policy=policy)
    assert (result.current_checkpoint, result.next_checkpoint, result.decision_status) == (
        current,
        next_count,
        status,
    )


def test_cost_gates_and_cohort_changes():
    policy = WorkerReliabilityPolicy(thresholds=ReliabilityThresholds(bootstrap_resamples=100))
    zero = evaluate_paired_comparison(
        _pairs(policy, 40, baseline_verified_delivery=False), policy=policy
    )
    assert zero.cost_ratio is None
    assert zero.cost_suppression_reason == "zero_verified_deliveries"
    assert zero.decision_checkpoint == 40
    mixed = evaluate_paired_comparison(
        _pairs(policy, 40, candidate_cost_unit="standard_credits"), policy=policy
    )
    assert mixed.cost_ratio is None
    assert mixed.cost_suppression_reason.startswith("cost_unit_mismatch:")
    full = _pairs(policy, 40)
    full[:5] = [pair.model_copy(update={"candidate_cost_value": None}) for pair in full[:5]]
    incomplete = evaluate_paired_comparison(full, policy=policy)
    assert incomplete.candidate.unknown_cost_count == 5
    assert incomplete.cost_suppression_reason.startswith("insufficient_cost_coverage:")
    changed = policy.model_copy(update={"acceptance_rules_digest": "new-rules"})
    new_cohort = evaluate_paired_comparison(full, policy=changed)
    assert new_cohort.valid_pairs == 0
    assert new_cohort.exclusion_reasons == {"cohort_version_mismatch": 40}


def test_default_paired_bootstrap_uses_frozen_order_and_ten_thousand_resamples():
    policy = WorkerReliabilityPolicy()
    pairs = _pairs(policy, 40, candidate_cost_value=0.8)
    result = evaluate_paired_comparison(pairs, policy=policy)
    assert result == evaluate_paired_comparison(list(reversed(pairs)), policy=policy)
    assert result.verified_delivery_diff is not None
    assert result.cost_ratio is not None
    assert result.verified_delivery_diff.resamples == result.cost_ratio.resamples == 10_000
    assert result.cost_ratio.ci_high == pytest.approx(0.8)
    assert result.trigger_reason == "cost_reduction_non_inferior"
