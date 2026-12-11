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
