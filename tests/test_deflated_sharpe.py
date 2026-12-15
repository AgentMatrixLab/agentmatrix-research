"""Tests for research_core.factor_lab.deflated_sharpe (DSR gate)."""

from __future__ import annotations

import math

import pytest

from research_core.factor_lab.deflated_sharpe import (
    STATUS_FAIL,
    STATUS_INSUFFICIENT_EVIDENCE,
    STATUS_NOT_APPLICABLE,
    STATUS_PASS,
    check_deflated_sharpe,
    deflated_sharpe_ratio,
    expected_max_sharpe,
)


# ---------------------------------------------------------------------------
# expected_max_sharpe
# ---------------------------------------------------------------------------

def test_expected_max_sharpe_single_trial_is_zero():
    assert expected_max_sharpe(sr_variance=0.25, n_trials=1) == 0.0


def test_expected_max_sharpe_increases_with_trials():
    vals = [expected_max_sharpe(0.25, n) for n in (2, 10, 100, 1000)]
    assert vals == sorted(vals)
    # Monotone growth but sub-linear: 10x trials shouldn't 10x the bar.
    assert vals[-1] < vals[0] * 100


def test_expected_max_sharpe_zero_variance_is_zero():
    assert expected_max_sharpe(0.0, n_trials=100) == 0.0


def test_expected_max_sharpe_rejects_bad_inputs():
    with pytest.raises(ValueError):
        expected_max_sharpe(0.25, n_trials=0)
    with pytest.raises(ValueError):
        expected_max_sharpe(-0.1, n_trials=5)


# ---------------------------------------------------------------------------
# deflated_sharpe_ratio
# ---------------------------------------------------------------------------

def test_dsr_perfect_skill_is_near_one():
    # Huge SR on a long sample with no selection pressure -> DSR ~ 1.
    dsr = deflated_sharpe_ratio(sr=2.0, n=252, n_trials=1, sr_variance=0.01)
    assert dsr > 0.999


def test_dsr_zero_skill_over_many_trials_is_below_half():
    # SR exactly at the expected max under the null -> statistic ~ 0 -> 0.5.
    sr0 = expected_max_sharpe(0.25, 100)
    dsr = deflated_sharpe_ratio(sr=sr0, n=252, n_trials=100, sr_variance=0.25)
    assert math.isclose(dsr, 0.5, abs_tol=1e-9)


def test_dsr_decreases_with_more_trials():
    dsr_few = deflated_sharpe_ratio(sr=0.5, n=252, n_trials=5, sr_variance=0.25)
    dsr_many = deflated_sharpe_ratio(
        sr=0.5, n=252, n_trials=500, sr_variance=0.25
    )
    assert dsr_few > dsr_many


def test_dsr_negative_kurtosis_effect_thick_tails():
    # Thick tails (Pearson kurtosis 9) lower the significance of the same SR.
    dsr_normal = deflated_sharpe_ratio(
        sr=0.5, n=252, n_trials=1, kurtosis=3.0, sr_variance=0.01
    )
    dsr_thick = deflated_sharpe_ratio(
        sr=0.5, n=252, n_trials=1, kurtosis=9.0, sr_variance=0.01
    )
    assert dsr_normal > dsr_thick


def test_dsr_explicit_benchmark_matches_default_when_aligned():
    sr0 = expected_max_sharpe(0.25, 100)
    a = deflated_sharpe_ratio(sr=0.8, n=500, n_trials=100, sr_variance=0.25)
    b = deflated_sharpe_ratio(
        sr=0.8, n=500, n_trials=100, sr_benchmark=sr0
    )
    assert math.isclose(a, b, abs_tol=1e-12)


def test_dsr_requires_benchmark_or_variance():
    with pytest.raises(ValueError):
        deflated_sharpe_ratio(sr=0.5, n=252, n_trials=10)


def test_dsr_rejects_short_sample():
    with pytest.raises(ValueError):
        deflated_sharpe_ratio(sr=0.5, n=1, n_trials=10, sr_variance=0.25)


def test_dsr_rejects_nonpositive_denominator():
    # SR=2, skew=1, kurtosis=1 -> 1 - 2 + 0 = -1 < 0.
    with pytest.raises(ValueError):
        deflated_sharpe_ratio(
            sr=2.0, n=252, n_trials=1, skew=1.0, kurtosis=1.0,
            sr_variance=0.01,
        )


# ---------------------------------------------------------------------------
# check_deflated_sharpe (gate wrapper)
# ---------------------------------------------------------------------------

def test_gate_not_applicable_without_sr():
    v = check_deflated_sharpe()
    assert v.status == STATUS_NOT_APPLICABLE
    assert v.passed is False


def test_gate_insufficient_evidence_on_missing_inputs():
    v = check_deflated_sharpe(sr=0.5)
    assert v.status == STATUS_INSUFFICIENT_EVIDENCE
    assert any("n_trials" in i for i in v.issues)
    v2 = check_deflated_sharpe(sr=0.5, n=252, n_trials=10)  # no sr_variance
    assert v2.status == STATUS_INSUFFICIENT_EVIDENCE


def test_gate_pass_on_strong_sr_few_trials():
    v = check_deflated_sharpe(
        sr=1.5, n=504, n_trials=2, sr_variance=0.01, alpha=0.05
    )
    assert v.status == STATUS_PASS
    assert v.passed is True
    assert v.details["dsr"] >= 0.95


def test_gate_fail_on_marginal_sr_many_trials():
    # SR right at the expected max under the null with 1000 trials.
    sr0 = expected_max_sharpe(0.25, 1000)
    v = check_deflated_sharpe(
        sr=sr0, n=252, n_trials=1000, sr_variance=0.25
    )
    assert v.status == STATUS_FAIL
    assert v.passed is False
    assert any("deflation" in i for i in v.issues)


def test_gate_to_dict_roundtrip():
    v = check_deflated_sharpe(
        sr=1.5, n=504, n_trials=2, sr_variance=0.01
    )
    d = v.to_dict()
    assert d["status"] == STATUS_PASS
    assert d["details"]["n_trials"] == 2
