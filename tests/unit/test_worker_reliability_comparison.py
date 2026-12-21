"""Checkpoint and accounting boundaries for paired reliability analysis."""

from datetime import UTC, datetime, timedelta

import pytest

from evaluation.worker_reliability_comparison import (
    BootstrapInterval,
    MatchedPairRecord,
    _evaluate_checkpoint_decision,
    _filter_cohort_pairs,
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


def test_cost_ratio_uses_complete_cost_pairs_without_missing_cost_discount():
    """91% coverage on candidate must not coerce missing costs to zero and discount cost_ratio."""
    policy = WorkerReliabilityPolicy(thresholds=ReliabilityThresholds(bootstrap_resamples=200))
    pairs = _pairs(policy, 100)
    for i in range(9):
        pairs[i] = pairs[i].model_copy(
            update={
                "candidate_cost_value": None,
                "candidate_usage_available": False,
                "candidate_verified_delivery": True,
                "baseline_verified_delivery": True,
            }
        )
    result = evaluate_paired_comparison(pairs, policy=policy)
    assert result.candidate.cost_coverage_rate == pytest.approx(0.91)
    assert result.baseline.cost_coverage_rate == pytest.approx(1.0)
    assert result.cost_comparison_suppressed is False
    assert result.cost_ratio is not None
    assert result.cost_ratio.point_estimate == pytest.approx(1.0)
    assert result.baseline.cost_per_verified_delivery == pytest.approx(1.0)
    assert result.candidate.cost_per_verified_delivery == pytest.approx(1.0)


def test_cost_ratio_suppresses_when_complete_cost_subset_has_zero_verified_deliveries():
    """If verified deliveries only appear in unpriced pairs, cost_ratio must suppress."""
    policy = WorkerReliabilityPolicy(thresholds=ReliabilityThresholds(bootstrap_resamples=200))
    pairs = _pairs(policy, 40, baseline_verified_delivery=False, candidate_verified_delivery=True)
    for i in range(4):
        pairs[i] = pairs[i].model_copy(
            update={
                "baseline_verified_delivery": True,
                "candidate_cost_value": None,
                "candidate_usage_available": False,
            }
        )
    result = evaluate_paired_comparison(pairs, policy=policy)
    assert result.baseline.verified_delivery_count == 4
    assert result.candidate.cost_coverage_rate == pytest.approx(0.90)
    assert result.cost_ratio is None
    assert result.cost_suppression_reason == "zero_verified_deliveries"
    assert result.verified_delivery_diff is not None
    assert result.verified_delivery_diff.point_estimate == pytest.approx(36 / 40)


def test_filter_cohort_pairs_orders_numeric_prefixes_and_recorded_at_deterministically():
    """Non-zero-padded numeric prefixes and recorded_at timestamps keep arrival order."""
    policy = WorkerReliabilityPolicy()
    base = {
        "comparison_version": policy.comparison_version,
        "baseline_verified_delivery": True,
        "candidate_verified_delivery": True,
    }
    numeric_pairs = [
        MatchedPairRecord(pair_group="10-beta", **base),
        MatchedPairRecord(pair_group="2-alpha", **base),
        MatchedPairRecord(pair_group="1-init", **base),
    ]
    ordered_numeric, _ = _filter_cohort_pairs(numeric_pairs, policy.comparison_version)
    assert [p.pair_group for p in ordered_numeric] == ["1-init", "2-alpha", "10-beta"]

    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    arrival_pairs = [
        MatchedPairRecord(pair_group="pair-10", recorded_at=t0 + timedelta(minutes=2), **base),
        MatchedPairRecord(pair_group="pair-2", recorded_at=t0 + timedelta(minutes=1), **base),
    ]
    ordered_arrival, _ = _filter_cohort_pairs(arrival_pairs, policy.comparison_version)
    assert [p.pair_group for p in ordered_arrival] == ["pair-2", "pair-10"]

    # Mixed numeric-prefix and timestamped pairs remain strictly comparable without TypeError
    mixed, _ = _filter_cohort_pairs([*arrival_pairs, *numeric_pairs], policy.comparison_version)
    assert [p.pair_group for p in mixed] == [
        "1-init",
        "2-alpha",
        "10-beta",
        "pair-2",
        "pair-10",
    ]


def test_policy_from_env_reads_os_environ_and_isolates_explicit_overrides(monkeypatch):
    """from_env(None) uses os.environ; explicit overrides ignore unrelated stage env changes."""
    for key in (
        "CODE_AGENT_WORKER_RELIABILITY_BASELINE_MODEL",
        "CODE_AGENT_WORKER_RELIABILITY_BASELINE_EFFORT",
        "CODE_AGENT_WORKER_RELIABILITY_CANDIDATE_MODEL",
        "CODE_AGENT_WORKER_RELIABILITY_CANDIDATE_EFFORT",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CODE_AGENT_CODEX_INVESTIGATION_MODEL", "gpt-6-luna")
    monkeypatch.setenv("CODE_AGENT_CODEX_INVESTIGATION_REASONING_EFFORT", "high")
    monkeypatch.setenv("CODE_AGENT_ANTIGRAVITY_MODEL", "gemini-helium")
    monkeypatch.setenv("CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT", "medium")
    default_high = WorkerReliabilityPolicy.from_env()
    assert default_high.stage_configs["codex"]["investigation"].reasoning_effort == "high"
    assert default_high.stage_configs["antigravity"]["investigation"].reasoning_effort == "medium"

    monkeypatch.setenv("CODE_AGENT_CODEX_INVESTIGATION_REASONING_EFFORT", "xhigh")
    monkeypatch.setenv("CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT", "high")
    default_changed = WorkerReliabilityPolicy.from_env()
    assert default_high.comparison_version != default_changed.comparison_version

    monkeypatch.setenv("CODE_AGENT_WORKER_RELIABILITY_BASELINE_MODEL", "gpt-6-luna")
    monkeypatch.setenv("CODE_AGENT_WORKER_RELIABILITY_BASELINE_EFFORT", "low")
    monkeypatch.setenv("CODE_AGENT_WORKER_RELIABILITY_CANDIDATE_MODEL", "gemini-helium")
    monkeypatch.setenv("CODE_AGENT_WORKER_RELIABILITY_CANDIDATE_EFFORT", "low")
    override_a = WorkerReliabilityPolicy.from_env()

    monkeypatch.setenv("CODE_AGENT_CODEX_INVESTIGATION_REASONING_EFFORT", "low")
    monkeypatch.setenv("CODE_AGENT_ANTIGRAVITY_REASONING_EFFORT", "xhigh")
    override_b = WorkerReliabilityPolicy.from_env()
    assert override_a.comparison_version == override_b.comparison_version

    monkeypatch.setenv("CODE_AGENT_WORKER_RELIABILITY_BASELINE_EFFORT", "medium")
    assert WorkerReliabilityPolicy.from_env().comparison_version != override_a.comparison_version
