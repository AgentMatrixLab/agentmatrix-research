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


def test_missing_observations_never_passes_under_correction():
    """Missing evidence must not be reported as a significant pass."""
    factors = [{"name": "no_n", "ic_mean": 0.03, "ic_ir": 0.45, "ic_std": 0.10}]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="fdr_bh")
    assert verdicts[0].gates["ic_significance_corrected"] is False
    # Final conclusion: not a pass.
    assert verdicts[0].passed is False
    assert any("not corrected" in r for r in verdicts[0].fail_reasons)


def test_small_sample_never_passes_under_correction():
    """A strong-looking IC on a tiny sample is unreliable, not significant."""
    factors = [_factor("tiny", ic_mean=0.05, n_obs=10)]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="bonferroni")
    assert verdicts[0].gates["ic_significance_corrected"] is False
    assert verdicts[0].passed is False
    assert any("small sample" in r for r in verdicts[0].fail_reasons)


def test_small_sample_passes_without_correction():
    """Without correction the behaviour is unchanged (backward compatible)."""
    factors = [_factor("tiny", ic_mean=0.05, n_obs=10)]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors))
    assert verdicts[0].passed is True
    assert "ic_significance_corrected" not in verdicts[0].gates


def test_duplicate_names_map_back_by_unique_trial_id():
    """Two factors sharing a name must not overwrite each other's results."""
    factors = [
        _factor("alpha", ic_mean=0.05),      # strong: survives correction
        _factor("alpha", ic_mean=0.0127),    # weak: p ~ 0.046, fails x2 correction
    ]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="bonferroni")
    # Position 0 keeps the strong factor's verdict, position 1 the weak one.
    assert verdicts[0].gates["ic_significance_corrected"] is True
    assert verdicts[0].passed is True
    assert verdicts[1].gates["ic_significance_corrected"] is False
    assert verdicts[1].passed is False
    assert any("no longer significant" in r for r in verdicts[1].fail_reasons)


def test_duplicate_trial_ids_are_made_unique():
    """Caller-supplied colliding trial IDs cannot merge two trials into one."""
    factors = [
        _factor("a", ic_mean=0.05, trial_id="same"),
        _factor("b", ic_mean=0.05, trial_id="same"),
    ]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="bonferroni")
    # Two distinct trials were corrected (m=2), both strong enough to survive.
    assert all(v.gates["ic_significance_corrected"] for v in verdicts)
    assert all(v.passed for v in verdicts)


def test_correction_failure_forces_final_fail():
    """A factor that passes raw gates but fails correction is finally failed."""
    factors = [_factor(f"weak_{i}", ic_mean=0.0205) for i in range(50)]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="bonferroni")
    assert all(v.passed is False for v in verdicts)


def test_default_trials_cover_whole_batch_not_only_pvalued_factors():
    """Factors without p-value evidence still count against the batch.

    10 testable factors (p ~ 1.3e-3 each) inside a 50-factor submission:
    counting only testable trials (m=10) would let them pass Bonferroni
    (1.3e-3 x 10 = 0.013 < 0.05); counting the whole batch (m=50) must not
    (1.3e-3 x 50 = 0.066 > 0.05).
    """
    testable = [_factor(f"t{i}", ic_mean=0.0203) for i in range(10)]
    untestable = [
        {"name": f"u{i}", "ic_mean": 0.0203, "ic_ir": 0.45, "ic_std": 0.10}
        for i in range(40)
    ]  # no n_observations -> no computable p-value
    factors = testable + untestable
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(list(factors), multiple_testing="bonferroni")
    for v in verdicts[:10]:
        assert v.passed is False
        assert any("over 50 trials" in r for r in v.fail_reasons)


def test_unknown_correction_method_raises():
    """A typo'd method name must fail loudly, not silently skip correction."""
    factors = [_factor("f0", ic_mean=0.03)]
    gate = ValidationGate()
    with pytest.raises(ValueError, match="multiple_testing"):
        gate.batch_evaluate(list(factors), multiple_testing="holm")
    # Only None disables correction.
    verdicts = gate.batch_evaluate(list(factors), multiple_testing=None)
    assert "ic_significance_corrected" not in verdicts[0].gates
    assert verdicts[0].passed


def test_placeholder_id_cannot_override_real_trial():
    """Regression: a caller trial_id equal to an internal padding key used to
    overwrite a real p-value, shrinking the correction count.

    3 simultaneous trials, raw p = 0.02 each. Bonferroni over the true batch
    (m=3) gives adjusted p = 0.06 -> NOT significant. The old collision made
    the correction run over only 2 entries: 0.02 x 2 = 0.04 -> wrongly
    significant. The final verdict must be not-passed, and the adjusted
    p-value must be 0.06, not 0.04.
    """
    t_p002 = 2.3263478740408408  # |z| with two-sided p = 0.02
    ic_mean = t_p002 * 0.10 / math.sqrt(250)
    raw_p = _ic_two_sided_pvalue(ic_mean, 0.10, 250)
    assert abs(raw_p - 0.02) < 1e-6

    factors = [
        _factor("a", ic_mean=ic_mean, trial_id="_unrecorded_trial_0"),
        _factor("b", ic_mean=ic_mean),
    ]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(
        list(factors), multiple_testing="bonferroni", n_trials=3
    )
    for verdict in verdicts:
        assert verdict.passed is False
        joined = " | ".join(verdict.fail_reasons)
        assert "adjusted p=0.0600" in joined
        assert "over 3 trials" in joined
        assert "adjusted p=0.0400" not in joined


def test_internal_namespace_trial_id_cannot_collide():
    """Even a trial_id equal to an internal correction key cannot shrink the
    correction count: 3 trials stay 3 trials."""
    t_p002 = 2.3263478740408408
    ic_mean = t_p002 * 0.10 / math.sqrt(250)
    factors = [
        _factor("a", ic_mean=ic_mean, trial_id="__gate0_pad_0"),
        _factor("b", ic_mean=ic_mean, trial_id="__gate0_trial_1"),
    ]
    gate = ValidationGate()
    verdicts = gate.batch_evaluate(
        list(factors), multiple_testing="bonferroni", n_trials=3
    )
    for verdict in verdicts:
        assert verdict.passed is False
        joined = " | ".join(verdict.fail_reasons)
        assert "adjusted p=0.0600" in joined
        assert "adjusted p=0.0400" not in joined


@pytest.mark.parametrize("method", ["bonferroni", "fdr_bh"])
@pytest.mark.parametrize(
    "field, bad_value",
    [
        ("ic_mean", float("inf")),
        ("ic_mean", float("-inf")),
        ("ic_mean", float("nan")),
        ("ic_std", float("inf")),
        ("ic_std", float("nan")),
        ("ic_std", 0.0),
        ("ic_std", -0.1),
        ("n_observations", float("nan")),
        ("n_observations", float("inf")),
        ("n_observations", 60.5),
        ("n_observations", 0),
        ("n_observations", -5),
    ],
)
def test_invalid_ic_evidence_never_passes_under_correction(method, field, bad_value):
    """Records with non-finite ic_mean, non-finite/non-positive ic_std or a
    non-integer observation count must fail the corrected gate with a
    stated reason — under both Bonferroni and FDR-BH."""
    gate = ValidationGate()
    record = _factor("bad", ic_mean=0.05)
    record[field] = bad_value

    verdict = gate.batch_evaluate([record], multiple_testing=method)[0]

    assert verdict.passed is False
    assert verdict.gates.get("ic_significance_corrected") is False
    assert any("invalid IC p-value evidence" in r for r in verdict.fail_reasons)


@pytest.mark.parametrize("method", ["bonferroni", "fdr_bh"])
def test_invalid_records_do_not_affect_legal_batch_mates(method):
    """A legal record in the same batch keeps a finite adjusted p-value and
    its own conclusion; the invalid record's bad values must not poison the
    correction math."""
    gate = ValidationGate()
    legal = _factor("legal", ic_mean=0.05)
    bad = _factor("bad", ic_mean=float("nan"), ic_std=0.10)

    verdicts = gate.batch_evaluate([legal, bad], multiple_testing=method)

    legal_v, bad_v = verdicts
    assert bad_v.passed is False
    assert bad_v.gates.get("ic_significance_corrected") is False
    assert any("invalid IC p-value evidence" in r for r in bad_v.fail_reasons)
    # The legal record is unaffected: its corrected gate is significant
    # with a finite adjusted p — no nan leaked into the correction math.
    assert legal_v.passed is True
    assert legal_v.gates.get("ic_significance_corrected") is True
    corrected_reason = next(
        r for r in legal_v.pass_reasons if "correction" in r
    )
    assert "nan" not in corrected_reason.lower()
    assert all("nan" not in r.lower() for r in legal_v.fail_reasons)
    assert all("adjusted p=nan" not in r.lower() for r in bad_v.fail_reasons)
    # Batch-wide trial count is preserved (m=2), matching a clean batch.
    solo = gate.batch_evaluate(
        [dict(legal), _factor("other", ic_mean=0.001)], multiple_testing=method
    )
    assert solo[0].passed is True


def test_pvalue_helper_rejects_non_finite_inputs():
    assert _ic_two_sided_pvalue(float("inf"), 0.1, 60) is None
    assert _ic_two_sided_pvalue(float("nan"), 0.1, 60) is None
    assert _ic_two_sided_pvalue(0.05, float("nan"), 60) is None
    assert _ic_two_sided_pvalue(0.05, float("inf"), 60) is None
    assert _ic_two_sided_pvalue(0.05, 0.1, float("nan")) is None


@pytest.mark.parametrize("method", ["bonferroni", "fdr_bh"])
@pytest.mark.parametrize("bad_first", [True, False])
def test_null_ic_mean_fails_before_scoring_keeps_denominator(method, bad_first):
    """With correction enabled, a record with explicit ic_mean=null gets a
    failed verdict with the reason BEFORE base scoring (never scored with a
    fabricated 0), verdicts come back in input order, the legal record's
    conclusion is unchanged, and the trial denominator still covers both
    records (m=2)."""
    bad = _factor("bad", ic_mean=None)
    good = _factor("good", ic_mean=0.05)
    factors = [dict(bad), dict(good)] if bad_first else [dict(good), dict(bad)]

    verdicts = ValidationGate().batch_evaluate(factors, multiple_testing=method)

    expected_order = ["bad", "good"] if bad_first else ["good", "bad"]
    assert [v.factor_name for v in verdicts] == expected_order

    by_name = {v.factor_name: v for v in verdicts}
    # Bad record: failed verdict with the reason; ic_mean is NOT faked as 0.
    assert by_name["bad"].passed is False
    assert by_name["bad"].ic_mean is None
    assert any(
        "ic_mean must be finite" in r for r in by_name["bad"].fail_reasons
    )
    assert by_name["bad"].gates["ic_significance_corrected"] is False
    # Legal record: conclusion unchanged and significant after correction.
    assert by_name["good"].passed is True
    assert by_name["good"].gates["ic_significance_corrected"] is True
    # Denominator still covers the whole batch (m=2), bad record included.
    assert any("m=2" in r for r in by_name["good"].pass_reasons)


def _summary_data_rows(report: str) -> list[str]:
    """Table data rows (excluding header and separator)."""
    return [
        line for line in report.splitlines()
        if line.startswith("| ")
        and "Factor" not in line
        and not set(line) <= {"|", "-", " "}
    ]


@pytest.mark.parametrize("method", ["bonferroni", "fdr_bh"])
@pytest.mark.parametrize("bad_first", [True, False])
def test_summary_markdown_renders_mixed_batch(method, bad_first):
    """batch_evaluate returns one pass + one fail in input order with the
    correction denominator m=2; passing the SAME verdicts to
    summary_markdown yields a full string with two table rows, a 1/2 pass
    count and the failure reason visible."""
    bad = _factor("broken", ic_mean=None)
    good = _factor("clean", ic_mean=0.05)
    factors = [dict(bad), dict(good)] if bad_first else [dict(good), dict(bad)]

    verdicts = ValidationGate().batch_evaluate(factors, multiple_testing=method)

    expected_order = ["broken", "clean"] if bad_first else ["clean", "broken"]
    assert [v.factor_name for v in verdicts] == expected_order
    by_name = {v.factor_name: v for v in verdicts}
    assert by_name["broken"].passed is False
    assert by_name["clean"].passed is True
    assert any("m=2" in r for r in by_name["clean"].pass_reasons)

    report = ValidationGate().summary_markdown(verdicts)
    assert isinstance(report, str) and report
    data_rows = _summary_data_rows(report)
    assert len(data_rows) == 2
    assert "**1/2 factors passed**" in report
    assert "### ❌ Failures" in report
    assert any("ic_mean must be finite" in line for line in report.splitlines())
    # The broken record's IC fields show N/A, never a fabricated zero.
    broken_row = next(line for line in data_rows if "broken" in line)
    assert "N/A" in broken_row
    assert "0.0000" not in broken_row
    # The legal record keeps the existing precision.
    clean_row = next(line for line in data_rows if "clean" in line)
    assert "0.0500" in clean_row


@pytest.mark.parametrize(
    "bad_kwargs",
    [
        {"ic_mean": "oops"},           # non-numeric text mean
        {"ic_mean": float("inf")},     # non-finite mean
        {"ic_std": 0.0},               # legal mean, ic_std=0 -> ic_ir=None
    ],
)
def test_summary_markdown_na_for_invalid_fields(bad_kwargs):
    """The report must not crash on invalid/uncomputed IC fields: they show
    N/A (not zero), legal IC values keep their precision, and rendering the
    report leaves the verdicts unchanged."""
    good = _factor("clean", ic_mean=0.05)
    bad_kwargs = {"ic_mean": 0.05, **bad_kwargs}
    bad = _factor("broken", **bad_kwargs)

    verdicts = ValidationGate().batch_evaluate(
        [dict(good), dict(bad)], multiple_testing="bonferroni"
    )
    before = [v.to_dict() for v in verdicts]

    report = ValidationGate().summary_markdown(verdicts)  # must not raise

    after = [v.to_dict() for v in verdicts]
    assert before == after
    data_rows = _summary_data_rows(report)
    broken_row = next(line for line in data_rows if "broken" in line)
    assert "N/A" in broken_row
    assert "0.0000" not in broken_row
    clean_row = next(line for line in data_rows if "clean" in line)
    assert "0.0500" in clean_row
