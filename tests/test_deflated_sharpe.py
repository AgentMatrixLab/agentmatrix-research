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


# ── Round 6: explicit units + strict input validation ───────────────────────

import math  # noqa: E402


def test_annualized_sr_with_periods_per_year_matches_daily_reference():
    # 252 daily obs, zero benchmark, single trial, skew 0, Pearson kurt 3.
    # Annualized SR 1.0 == daily SR 1/sqrt(252); DSR ≈ 0.84062388 → fail.
    v = check_deflated_sharpe(
        sr=1.0, n=252, n_trials=1, skew=0.0, kurtosis=3.0,
        sr_benchmark=0.0, periods_per_year=252,
    )
    assert abs(v.details["dsr"] - 0.84062388) < 1e-7
    assert v.status == STATUS_FAIL
    assert not v.passed


def test_periods_per_year_conversion_matches_manual_daily_input():
    daily = 1.0 / math.sqrt(252)
    v_annual = check_deflated_sharpe(
        sr=1.0, n=252, n_trials=1, skew=0.0, kurtosis=3.0,
        sr_benchmark=0.0, periods_per_year=252,
    )
    v_daily = check_deflated_sharpe(
        sr=daily, n=252, n_trials=1, skew=0.0, kurtosis=3.0, sr_benchmark=0.0,
    )
    assert abs(v_annual.details["dsr"] - v_daily.details["dsr"]) < 1e-12


def test_alpha_out_of_range_is_insufficient_evidence():
    for alpha in (0.0, 1.0, 1.5, -0.1):
        v = check_deflated_sharpe(
            sr=0.1, n=252, n_trials=1, sr_benchmark=0.0, alpha=alpha,
        )
        assert v.status == STATUS_INSUFFICIENT_EVIDENCE
        assert not v.passed
        assert "alpha" in v.issues[0]


def test_non_integer_counts_rejected_without_truncation():
    for kwargs in ({"n": 60.5}, {"n": float("inf")}, {"n": float("nan")}, {"n": 1}):
        v = check_deflated_sharpe(
            sr=0.1, n_trials=1, sr_benchmark=0.0, **kwargs,
        )
        assert v.status == STATUS_INSUFFICIENT_EVIDENCE
        assert not v.passed
    for kwargs in ({"n_trials": 0}, {"n_trials": 2.5}, {"n_trials": -1}):
        v = check_deflated_sharpe(
            sr=0.1, n=252, sr_benchmark=0.0, **kwargs,
        )
        assert v.status == STATUS_INSUFFICIENT_EVIDENCE
        assert not v.passed


def test_non_finite_statistics_rejected():
    def run(**kwargs):
        base = {"sr": 0.1, "n": 252, "n_trials": 1, "sr_benchmark": 0.0}
        base.update(kwargs)
        return check_deflated_sharpe(**base)

    cases = [
        {"sr": float("nan")},
        {"sr": float("inf")},
        {"sr": float("-inf")},
        {"skew": float("nan")},
        {"kurtosis": float("inf")},
        {"sr_benchmark": float("nan")},
        {"sr_variance": float("nan"), "sr_benchmark": None},
        {"sr_variance": -0.1, "sr_benchmark": None},
    ]
    for kwargs in cases:
        v = run(**kwargs)
        assert v.status == STATUS_INSUFFICIENT_EVIDENCE, kwargs
        assert not v.passed


def test_deflated_sharpe_ratio_raises_on_invalid_inputs():
    with pytest.raises(ValueError):
        deflated_sharpe_ratio(0.1, 60.5, 1, sr_benchmark=0.0)
    with pytest.raises(ValueError):
        deflated_sharpe_ratio(float("nan"), 252, 1, sr_benchmark=0.0)
    with pytest.raises(ValueError):
        deflated_sharpe_ratio(0.1, 252, 1, sr_benchmark=0.0, periods_per_year=0)


def test_distinct_verdicts_preserved():
    # not_applicable: nothing requested.
    assert check_deflated_sharpe().status == STATUS_NOT_APPLICABLE
    # insufficient_evidence: SR present, inputs missing.
    v = check_deflated_sharpe(sr=0.1)
    assert v.status == STATUS_INSUFFICIENT_EVIDENCE
    # fail: valid inputs, genuinely not significant.
    v = check_deflated_sharpe(
        sr=0.01, n=252, n_trials=1, skew=0.0, kurtosis=3.0, sr_benchmark=0.0,
    )
    assert v.status == STATUS_FAIL
    assert not v.passed
    # pass: valid inputs, clearly significant.
    v = check_deflated_sharpe(
        sr=0.2, n=252, n_trials=1, skew=0.0, kurtosis=3.0, sr_benchmark=0.0,
    )
    assert v.status == STATUS_PASS
    assert v.passed


# ── Round 7: unified invalid-input validation before comparison ─────────────

def test_non_numeric_variance_is_insufficient_not_crash():
    # Pre-fix: TypeError ('<' not supported between 'str' and 'int') at the
    # missing-inputs comparison. Post-fix: explainable insufficient_evidence.
    v = check_deflated_sharpe(sr=1, n=252, n_trials=1, sr_variance="unknown")
    assert v.status == STATUS_INSUFFICIENT_EVIDENCE
    assert not v.passed
    assert any("sr_variance" in issue for issue in v.issues)


def test_negative_variance_is_insufficient_with_reason():
    v = check_deflated_sharpe(sr=1, n=252, n_trials=1, sr_variance=-0.1)
    assert v.status == STATUS_INSUFFICIENT_EVIDENCE
    assert any("sr_variance must be >= 0" in issue for issue in v.issues)
    # Negative variance with an explicit benchmark is also rejected.
    v = check_deflated_sharpe(sr=1, n=252, n_trials=1, sr_variance=-0.1, sr_benchmark=0.0)
    assert v.status == STATUS_INSUFFICIENT_EVIDENCE


def test_missing_variance_and_benchmark_is_insufficient():
    v = check_deflated_sharpe(sr=1, n=252, n_trials=1)
    assert v.status == STATUS_INSUFFICIENT_EVIDENCE
    assert any("sr_variance" in issue and "sr_benchmark" in issue for issue in v.issues)


def test_legal_variance_and_zero_benchmark_still_pass_path():
    v = check_deflated_sharpe(sr=1, n=252, n_trials=1, sr_variance=0.01)
    assert v.status == STATUS_PASS
    v = check_deflated_sharpe(sr=1, n=252, n_trials=1, sr_benchmark=0.0)
    assert v.status == STATUS_PASS


def test_invalid_statistics_never_pass_or_crash():
    bad_cases = [
        dict(sr="oops", n=252, n_trials=1, sr_variance=0.01),
        dict(sr=float("inf"), n=252, n_trials=1, sr_variance=0.01),
        dict(sr=float("nan"), n=252, n_trials=1, sr_variance=0.01),
        dict(sr=1, n=252.5, n_trials=1, sr_variance=0.01),
        dict(sr=1, n=252, n_trials=0, sr_variance=0.01),
        dict(sr=1, n=252, n_trials=1, sr_variance=0.01, skew="x"),
        dict(sr=1, n=252, n_trials=1, sr_variance=0.01, kurtosis=float("nan")),
        dict(sr=1, n=252, n_trials=1, sr_variance=0.01, periods_per_year=0),
        dict(sr=1, n=252, n_trials=1, sr_variance=0.01, sr_benchmark="zero"),
    ]
    for kwargs in bad_cases:
        v = check_deflated_sharpe(**kwargs)
        assert v.status == STATUS_INSUFFICIENT_EVIDENCE, kwargs
        assert not v.passed, kwargs
        assert v.issues, kwargs


def test_distinct_verdicts_still_distinguishable():
    # not requested
    assert check_deflated_sharpe().status == STATUS_NOT_APPLICABLE
    # insufficient (missing inputs)
    assert check_deflated_sharpe(sr=0.1).status == STATUS_INSUFFICIENT_EVIDENCE
    # not significant (fail)
    v = check_deflated_sharpe(sr=0.01, n=252, n_trials=1, sr_benchmark=0.0)
    assert v.status == STATUS_FAIL and not v.passed
    # pass
    v = check_deflated_sharpe(sr=0.2, n=252, n_trials=1, sr_benchmark=0.0)
    assert v.status == STATUS_PASS and v.passed


# ── Round 8: the validated SR type must flow through to the result ──────────

def test_numeric_string_sr_matches_numeric_counterpart():
    # Contract: numeric strings are accepted, and the VALIDATED float is
    # used in calculation, reports and details — a string SR behaves
    # exactly like its numeric counterpart on both paths.
    for numeric, text in ((0, "0"), (1, "1")):
        v_num = check_deflated_sharpe(sr=numeric, n=252, n_trials=1, sr_variance=0)
        v_str = check_deflated_sharpe(sr=text, n=252, n_trials=1, sr_variance=0)
        assert v_str.status == v_num.status
        assert v_str.passed == v_num.passed
        assert v_str.issues == v_num.issues
        assert v_str.details["sr"] == v_num.details["sr"]
        assert isinstance(v_str.details["sr"], float)


def test_numeric_string_sr_fail_path_reports_without_crash():
    # The failing string path must produce the same explainable failure
    # reason as the numeric one (previously a ValueError on formatting).
    v = check_deflated_sharpe(sr="0", n=252, n_trials=1, sr_variance=0)
    assert v.status == STATUS_FAIL and not v.passed
    assert v.issues and "not significant" in v.issues[0]


def test_non_numeric_and_non_finite_sr_stay_insufficient():
    for bad in ("oops", None if False else float("inf"), float("nan")):
        v = check_deflated_sharpe(sr=bad, n=252, n_trials=1, sr_variance=0)
        assert v.status == STATUS_INSUFFICIENT_EVIDENCE, bad
        assert not v.passed
        assert v.issues
