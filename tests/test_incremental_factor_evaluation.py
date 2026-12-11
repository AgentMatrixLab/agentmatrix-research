from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research_core.factor_lab.evaluation import (
    IncrementalEvaluationResult,
    incremental_factor_evaluation,
)


def _panel(
    values: np.ndarray,
    dates: pd.DatetimeIndex,
    codes: list[str],
) -> pd.DataFrame:
    """Long-panel from a (n_dates, n_codes) value matrix."""
    rows = []
    for d_idx, date in enumerate(dates):
        for c_idx, code in enumerate(codes):
            rows.append(
                {
                    "date": date,
                    "code": code,
                    "factor_value": float(values[d_idx, c_idx]),
                }
            )
    return pd.DataFrame(rows)


def _synthetic_data() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, np.ndarray]:
    """Deterministic setup: existing factor drives returns; candidate = existing + noise signal."""
    rng = np.random.default_rng(20261211)
    dates = pd.bdate_range("2026-01-05", periods=30)
    codes = [f"{i:06d}.XSHE" for i in range(1, 21)]

    existing_vals = rng.normal(0.0, 1.0, (len(dates), len(codes)))
    noise_signal = rng.normal(0.0, 1.0, (len(dates), len(codes)))
    candidate_vals = existing_vals + 0.5 * noise_signal

    # Next-period return driven by existing factor + a small noise-signal component.
    next_return = 0.01 * existing_vals + 0.004 * noise_signal
    # shift so that return at date t is driven by factor at date t (panel convention used here)
    candidate_df = _panel(candidate_vals, dates, codes)
    candidate_df["next_return"] = next_return.reshape(-1)

    existing_df = _panel(existing_vals, dates, codes)
    return candidate_df, existing_df, existing_vals, noise_signal


def test_incremental_ic_positive_when_candidate_has_extra_signal() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()
    result = incremental_factor_evaluation(
        candidate_df, {"existing": existing_df}
    )
    assert isinstance(result, IncrementalEvaluationResult)
    assert result.n_dates_used == 30
    assert result.n_dates_skipped == 0
    # Candidate keeps part of its raw IC after removing the existing factor,
    # because the noise component also drives returns.
    assert result.incremental_mean_rank_ic > 0.0
    assert 0.0 < result.incremental_ratio <= 1.0 + 1e-6
    # Existing factor explains the bulk of candidate variance.
    assert result.mean_r_squared > 0.5


def test_candidate_identical_to_existing_has_zero_incremental_ic() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()
    identical = existing_df.copy()
    identical["next_return"] = candidate_df["next_return"].to_numpy()
    result = incremental_factor_evaluation(
        identical, {"existing": existing_df}
    )
    # Residuals are (numerically) zero -> all cross-sections skipped.
    assert result.n_dates_used == 0
    assert result.n_dates_skipped == 30
    assert np.isnan(result.incremental_mean_rank_ic)
    assert any("No usable cross-sections" in w for w in result.warnings)


def test_pure_noise_candidate_against_existing() -> None:
    rng = np.random.default_rng(42)
    dates = pd.bdate_range("2026-02-02", periods=10)
    codes = [f"{i:06d}.XSHE" for i in range(1, 15)]
    existing_vals = rng.normal(0.0, 1.0, (len(dates), len(codes)))
    noise_vals = rng.normal(0.0, 1.0, (len(dates), len(codes)))
    returns = 0.01 * existing_vals

    existing_df = _panel(existing_vals, dates, codes)
    noise_df = _panel(noise_vals, dates, codes)
    noise_df["next_return"] = returns.reshape(-1)

    result = incremental_factor_evaluation(noise_df, {"existing": existing_df})
    assert result.n_dates_used == 10
    # With only 14 stocks, |incremental IC| is noisy; assert it is finite and
    # mean_r_squared near 0 (noise explains nothing of the existing factor).
    assert np.isfinite(result.incremental_mean_rank_ic)
    assert result.mean_r_squared < 0.2


def test_insufficient_cross_section_dates_are_skipped() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()
    # Truncate one date's panel to a single stock -> below min_stocks (3).
    small = candidate_df[candidate_df["date"] != candidate_df["date"].iloc[0]].copy()
    truncated = candidate_df[candidate_df["date"] == candidate_df["date"].iloc[0]].head(1)
    candidate_df = pd.concat([truncated, small], ignore_index=True)

    result = incremental_factor_evaluation(
        candidate_df, {"existing": existing_df}
    )
    assert result.n_dates_used == 29
    assert result.n_dates_skipped == 1
    assert any("skipped" in w for w in result.warnings)


def test_no_overlapping_rows_returns_nan_result() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()
    candidate_df = candidate_df.copy()
    candidate_df["code"] = candidate_df["code"].str.replace(".XSHE", ".XSHG")
    result = incremental_factor_evaluation(
        candidate_df, {"existing": existing_df}
    )
    assert result.n_dates_used == 0
    assert np.isnan(result.incremental_mean_rank_ic)
    assert any("No overlapping" in w for w in result.warnings)


def test_empty_existing_factor_set_raises() -> None:
    candidate_df, _, _, _ = _synthetic_data()
    with pytest.raises(ValueError, match="existing_dfs must contain at least one factor"):
        incremental_factor_evaluation(candidate_df, {})


def test_collinear_existing_factors_skip_affected_dates() -> None:
    candidate_df, existing_df, existing_vals, _ = _synthetic_data()
    # A second existing factor identical to the first -> design matrix rank-deficient.
    duplicate_df = existing_df.rename(columns={"factor_value": "factor_value"})
    result = incremental_factor_evaluation(
        candidate_df, {"existing": existing_df, "copy": duplicate_df}
    )
    assert result.n_dates_used == 0
    assert result.n_dates_skipped == 30


def test_duplicate_date_code_keys_raise_with_source() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()

    # Duplicated (date, code) in the candidate table -> ValueError naming it.
    dup_candidate = pd.concat([candidate_df.head(3), candidate_df.head(3)], ignore_index=True)
    with pytest.raises(ValueError, match="candidate table has duplicated"):
        incremental_factor_evaluation(dup_candidate, {"existing": existing_df})

    # Duplicated (date, code) in an existing-factor table -> ValueError
    # naming that factor; no silent deduplication.
    dup_existing = pd.concat([existing_df.head(3), existing_df.head(3)], ignore_index=True)
    with pytest.raises(ValueError, match=r"existing factor 'existing' table has duplicated"):
        incremental_factor_evaluation(candidate_df, {"existing": dup_existing})


def test_coverage_accounting_30_dates_minus_one_reports_29_of_1() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()
    # Drop the last date from the existing factor: that candidate date has
    # no intersection after the join and must be counted as skipped.
    existing_missing = existing_df[existing_df["date"] != existing_df["date"].max()]

    result = incremental_factor_evaluation(candidate_df, {"existing": existing_missing})

    assert result.n_candidate_dates == 30
    assert result.n_dates_used == 29
    assert result.n_dates_skipped == 1
    assert result.n_dates_used + result.n_dates_skipped == result.n_candidate_dates
    assert result.skip_reasons.get("no_overlap") == 1


def test_all_nan_returns_date_is_distinguished_from_no_overlap() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()
    # One date's returns are all NaN: distinct skip reason from no-overlap.
    bad_date = candidate_df["date"].iloc[5]
    candidate_df = candidate_df.copy()
    candidate_df.loc[candidate_df["date"] == bad_date, "next_return"] = np.nan

    result = incremental_factor_evaluation(candidate_df, {"existing": existing_df})

    assert result.n_candidate_dates == 30
    assert result.n_dates_used == 29
    assert result.n_dates_skipped == 1
    assert result.skip_reasons.get("empty_returns") == 1
    assert result.n_dates_used + result.n_dates_skipped == result.n_candidate_dates


def test_scale_invariance_of_incremental_ic() -> None:
    """Candidate × 1e-8 must not change usable dates or the incremental
    Rank IC: the fully-explained threshold is relative to the candidate's
    own scale, and Spearman IC is rank-based."""
    candidate_df, existing_df, _, _ = _synthetic_data()
    scaled = candidate_df.copy()
    scaled["factor_value"] = scaled["factor_value"] * 1e-8

    base = incremental_factor_evaluation(candidate_df, {"existing": existing_df})
    tiny = incremental_factor_evaluation(scaled, {"existing": existing_df})

    assert tiny.n_dates_used == base.n_dates_used == 30
    assert tiny.n_dates_skipped == base.n_dates_skipped
    assert abs(tiny.incremental_mean_rank_ic - base.incremental_mean_rank_ic) < 1e-8
    assert abs(tiny.raw_mean_rank_ic - base.raw_mean_rank_ic) < 1e-8
    assert abs(tiny.mean_r_squared - base.mean_r_squared) < 1e-8


def test_constant_candidate_cross_section_is_skipped_separately() -> None:
    candidate_df, existing_df, _, _ = _synthetic_data()
    # One date's candidate values are all identical (constant cross-section).
    flat_date = candidate_df["date"].iloc[3]
    candidate_df = candidate_df.copy()
    candidate_df.loc[candidate_df["date"] == flat_date, "factor_value"] = 7.0

    result = incremental_factor_evaluation(candidate_df, {"existing": existing_df})

    assert result.n_candidate_dates == 30
    assert result.n_dates_used == 29
    assert result.skip_reasons.get("constant_candidate") == 1
    assert result.n_dates_used + result.n_dates_skipped == result.n_candidate_dates


@pytest.mark.parametrize("injection", ["candidate", "existing", "return"])
@pytest.mark.parametrize("inf_value", [np.inf, -np.inf])
def test_infinite_values_match_row_dropped_control(injection, inf_value) -> None:
    """Injecting ±inf into one cell must give exactly the same result as a
    control where that row is explicitly dropped — for candidate values,
    existing factor values and returns alike."""
    candidate_df, existing_df, _, _ = _synthetic_data()
    target = candidate_df.index[
        (candidate_df["date"] == candidate_df["date"].iloc[0])
        & (candidate_df["code"] == candidate_df["code"].iloc[0])
    ]

    cand_injected = candidate_df.copy()
    exist_injected = existing_df.copy()
    if injection == "candidate":
        cand_injected.loc[target, "factor_value"] = inf_value
    elif injection == "existing":
        exist_injected.loc[target, "factor_value"] = inf_value
    else:
        cand_injected.loc[target, "next_return"] = inf_value

    result = incremental_factor_evaluation(cand_injected, {"existing": exist_injected})
    control = incremental_factor_evaluation(
        candidate_df.drop(index=target), {"existing": existing_df.drop(index=target)}
    )

    assert result.n_dates_used == control.n_dates_used
    assert result.n_dates_skipped == control.n_dates_skipped
    assert result.incremental_mean_rank_ic == pytest.approx(
        control.incremental_mean_rank_ic, abs=1e-12
    )
    assert result.raw_mean_rank_ic == pytest.approx(control.raw_mean_rank_ic, abs=1e-12)


def test_insufficient_stocks_after_mask_skips_only_that_date() -> None:
    """When the finite mask leaves too few stocks on one date, only that
    date is skipped (insufficient_stocks); other dates still return results
    and used + skipped == n_candidate_dates."""
    candidate_df, existing_df, _, _ = _synthetic_data()
    day = candidate_df["date"].unique()[5]
    day_mask = candidate_df["date"] == day
    # Keep only 2 rows on that date (min_stocks = 1 existing + 2 = 3).
    drop_idx = candidate_df.index[day_mask][2:]
    candidate_df = candidate_df.drop(index=drop_idx)
    existing_df = existing_df.drop(index=drop_idx)
    # The remaining 2 rows: one carries +inf so the mask leaves 1 stock.
    keep_last = candidate_df.index[candidate_df["date"] == day][-1]
    candidate_df.loc[keep_last, "factor_value"] = np.inf

    result = incremental_factor_evaluation(candidate_df, {"existing": existing_df})

    assert result.n_candidate_dates == 30
    assert result.n_dates_used == 29
    assert result.n_dates_skipped == 1
    assert result.n_dates_used + result.n_dates_skipped == result.n_candidate_dates
    assert result.skip_reasons == {"insufficient_stocks": 1}


def _object_na_returns_panel(candidate_df: pd.DataFrame, row_index: int) -> pd.DataFrame:
    """Same panel with next_return as object dtype holding pd.NA in one row."""
    obj = candidate_df.copy()
    obj["next_return"] = obj["next_return"].astype(object)
    obj.loc[obj.index[row_index], "next_return"] = pd.NA
    return obj


@pytest.mark.parametrize("representation", ["object", "nullable_float64"])
def test_pd_na_returns_match_row_dropped_control(representation) -> None:
    """A returns column carrying pd.NA must give the same result whether it
    is stored as object dtype or nullable Float64, and both must match a
    control with that row explicitly removed (abs error <= 1e-8)."""
    candidate_df, existing_df, _, _ = _synthetic_data()
    target = candidate_df.index[0]

    if representation == "object":
        injected = _object_na_returns_panel(candidate_df, 0)
    else:
        injected = candidate_df.copy()
        injected["next_return"] = injected["next_return"].astype("Float64")
        injected.loc[injected.index[0], "next_return"] = pd.NA

    control = incremental_factor_evaluation(
        candidate_df.drop(index=[target]), {"existing": existing_df.drop(index=[target])}
    )
    result = incremental_factor_evaluation(injected, {"existing": existing_df})

    # Reference value from the control computation (not hardcoded).
    assert control.incremental_mean_rank_ic == pytest.approx(0.3473015873, abs=1e-8)
    assert result.n_dates_used == control.n_dates_used == 30
    assert result.n_dates_skipped == control.n_dates_skipped == 0
    assert abs(result.raw_mean_rank_ic - control.raw_mean_rank_ic) <= 1e-8
    assert abs(result.incremental_mean_rank_ic - control.incremental_mean_rank_ic) <= 1e-8


def test_non_numeric_returns_whole_day_is_empty_returns() -> None:
    """A whole day of non-numeric return strings coerces to NaN and must be
    reported as empty_returns, not no_overlap."""
    candidate_df, existing_df, _, _ = _synthetic_data()
    bad_date = candidate_df["date"].iloc[7]
    candidate_df = candidate_df.copy()
    returns = candidate_df["next_return"].astype(object)
    returns[candidate_df["date"] == bad_date] = "oops"
    candidate_df["next_return"] = returns

    result = incremental_factor_evaluation(candidate_df, {"existing": existing_df})

    assert result.n_candidate_dates == 30
    assert result.n_dates_used == 29
    assert result.n_dates_skipped == 1
    assert result.skip_reasons.get("empty_returns") == 1
    assert result.n_dates_used + result.n_dates_skipped == result.n_candidate_dates


def test_all_inf_returns_date_is_empty_returns() -> None:
    """A whole day of non-finite returns is empty_returns, not no_overlap."""
    candidate_df, existing_df, _, _ = _synthetic_data()
    bad_date = candidate_df["date"].iloc[2]
    candidate_df = candidate_df.copy()
    candidate_df.loc[candidate_df["date"] == bad_date, "next_return"] = np.inf

    result = incremental_factor_evaluation(candidate_df, {"existing": existing_df})

    assert result.n_dates_used == 29
    assert result.n_dates_skipped == 1
    assert result.skip_reasons.get("empty_returns") == 1
    assert result.n_dates_used + result.n_dates_skipped == result.n_candidate_dates


def test_mask_exactly_reaching_min_stocks_still_uses_the_date() -> None:
    """When the finite mask leaves exactly min_stocks rows on a date, that
    date is still used (not skipped as insufficient_stocks)."""
    candidate_df, existing_df, _, _ = _synthetic_data()
    day = candidate_df["date"].unique()[5]
    day_mask = candidate_df["date"] == day
    # Keep exactly min_stocks = 3 rows on that date.
    drop_idx = candidate_df.index[day_mask][3:]
    candidate_df = candidate_df.drop(index=drop_idx)
    existing_df = existing_df.drop(index=drop_idx)

    result = incremental_factor_evaluation(candidate_df, {"existing": existing_df})

    assert result.n_candidate_dates == 30
    assert result.n_dates_used == 30
    assert result.n_dates_skipped == 0
    assert result.n_dates_used + result.n_dates_skipped == result.n_candidate_dates
