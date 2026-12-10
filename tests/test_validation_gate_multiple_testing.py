"""Tests for multiple-testing defense in ValidationGate.batch_evaluate."""

import math

import pytest

from research_core.factor_lab.validation_gate import (
    ValidationGate,
    _ic_two_sided_pvalue,
)


def _factor(name, ic_mean, ic_ir=0.45, ic_std=0.10, n_obs=250, **kw):
    d = {
        "name": name,
        "ic_mean": ic_mean,
        "ic_ir": ic_ir,
        "ic_std": ic_std,
        "n_observations": n_obs,
    }
    d.update(kw)
    return d


def test_ic_pvalue_basic():
    # t = 0.05 / (0.10/sqrt(250)) = 7.9 -> tiny p
    p_strong = _ic_two_sided_pvalue(0.05, 0.10, 250)
    p_weak = _ic_two_sided_pvalue(0.005, 0.10, 250)
    assert 0.0 < p_weak < 1.0
    assert p_strong < p_weak
    assert _ic_two_sided_pvalue(0.0, 0.10, 250) > 0.5
    # invalid inputs -> None
    assert _ic_two_sided_pvalue(0.05, 0.0, 250) is None
    assert _ic_two_sided_pvalue(0.05, 0.10, 2) is None
    assert _ic_two_sided_pvalue(0.05, 0.10, None) is None


def test_default_behavior_unchanged():
    """multiple_testing=None must not alter any verdict."""
    factors = [_factor(f"f{i}", ic_mean=0.03) for i in range(10)]
    gate = ValidationGate()
    baseline = gate.batch_evaluate([dict(f) for f in factors])
    after = gate.batch_evaluate([dict(f) for f in factors])
    assert [v.passed for v in baseline] == [v.passed for v in after]
    for v in after:
        assert "ic_significance_corrected" not in v.gates


def test_noise_factors_fail_under_correction():
    """A batch of weak-IC factors passes raw gates but fails corrected."""
    # ic_mean=0.03, ic_std=0.10, n=250 -> t=4.74, raw p ~ 2e-6: strong alone.
    # With 100 simultaneous trials, Bonferroni x100 -> adjusted p ~ 2e-4,
    # still significant... use a weaker edge to demonstrate the flip.
    factors = [_factor(f"noise_{i}", ic_mean=0.021) for i in range(50)]
    gate = ValidationGate()
    raw = gate.batch_evaluate([dict(f) for f in factors])
    corrected = gate.batch_evaluate(
        [dict(f) for f in factors], multiple_testing="bonferroni"
    )
    # Raw gate: |0.021| >= 0.02 -> ic_significance passes.
    assert all(v.gates.get("ic_significance") for v in raw)
    # Corrected: 50 trials, BH-adjusted p for t=3.34 ~ 0.0008*50 = 0.04 < 0.05
    # -> borderline; use bonferroni on a weaker edge to force failure.
    weak = [_factor(f"weak_{i}", ic_mean=0.0205) for i in range(50)]
    corrected_weak = gate.batch_evaluate(
        [dict(f) for f in weak], multiple_testing="bonferroni"
    )
    assert not any(v.gates.get("ic_significance_corrected") for v in corrected_weak)
    assert all("no longer significant" in r for v in corrected_weak
               for r in v.fail_reasons)


def test_strong_factor_survives_correction():
    factors = [_factor("strong", ic_mean=0.05)] + [
        _factor(f"noise_{i}", ic_mean=0.0205) for i in range(49)
    ]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="fdr_bh")
    by_name = {v.factor_name: v for v in verdicts}
    assert by_name["strong"].gates["ic_significance_corrected"] is True
    assert by_name["strong"].passed


def test_n_trials_override_raises_bar():
    """Unrecorded trials (n_trials > batch size) tighten the correction."""
    # t = 0.025/(0.10/sqrt(250)) = 3.95 -> p ~ 7.8e-5:
    # significant alone, not after Bonferroni x1000.
    factors = [_factor("strong", ic_mean=0.025)]
    gate = ValidationGate()
    v_batch = gate.batch_evaluate(
        [dict(factors[0])], multiple_testing="bonferroni"
    )[0]
    v_many = gate.batch_evaluate(
        [dict(factors[0])], multiple_testing="bonferroni", n_trials=1000
    )[0]
    assert v_batch.gates["ic_significance_corrected"] is True
    assert v_many.gates["ic_significance_corrected"] is False


def test_missing_observations_skips_corrected_gate():
    factors = [{"name": "no_n", "ic_mean": 0.03, "ic_ir": 0.45, "ic_std": 0.10}]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="fdr_bh")
    assert "ic_significance_corrected" not in verdicts[0].gates
    assert verdicts[0].passed


def test_invalid_method_ignored():
    factors = [_factor("f0", ic_mean=0.03)]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="holm")
    assert "ic_significance_corrected" not in verdicts[0].gates
