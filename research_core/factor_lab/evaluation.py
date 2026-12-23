"""
Factor IC Evaluation Pipeline — production-grade factor quality assessment.

Evaluates alpha factors across five dimensions:
  1. IC Analysis (Rank IC, Pearson IC, ICIR)
  2. IC Decay (how long does the signal last?)
  3. Turnover Analysis (how much does the portfolio change?)
  4. Sector/Industry Neutrality (is it just a sector bet?)
  5. Factor Correlation & Redundancy Detection

All methods work with the standard long-panel format (date, code, factor_value, [next_return]).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from dataclasses import dataclass, field
from typing import Any

from research_core.factor_lab.operators import cross_sectional_rank, safe_div


# ─── Data Structures ────────────────────────────────────────────

@dataclass(slots=True)
class ICResult:
    """Single-period IC statistics."""
    rank_ic: float
    pearson_ic: float
    ic_positive_ratio: float = 0.0
    n_stocks: int = 0
    n_dates: int = 0


@dataclass(slots=True)
class ICIREvaluation:
    """Multi-period IC analysis with decay and IR."""
    mean_rank_ic: float
    rank_icir: float
    mean_pearson_ic: float
    pearson_icir: float
    ic_std: float
    ic_positive_ratio: float
    ic_series: pd.Series = field(default_factory=pd.Series)
    decay_series: pd.Series = field(default_factory=pd.Series)
    n_dates: int = 0


@dataclass(slots=True)
class TurnoverResult:
    """Factor turnover statistics."""
    mean_turnover: float
    median_turnover: float
    turnover_series: pd.Series = field(default_factory=pd.Series)
    auto_corr: float = 0.0


@dataclass(slots=True)
class SectorNeutralityResult:
    """Sector neutrality test results."""
    raw_ic: float
    neutral_ic: float
    ic_retained_ratio: float  # neutral_ic / raw_ic — higher = more alpha left after stripping sectors
    sector_r_squared: float  # how much of factor variance is explained by sectors


@dataclass(slots=True)
class FactorEvaluationReport:
    """Complete factor evaluation report."""
    factor_name: str
    ic_eval: ICIREvaluation | None = None
    turnover: TurnoverResult | None = None
    sector_neutrality: SectorNeutralityResult | None = None
    correlation_with: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    status: str = "pending"  # pass / warn / fail


# ─── IC Analysis ────────────────────────────────────────────────

def compute_ic(
    df: pd.DataFrame,
    factor_col: str = "factor_value",
    return_col: str = "next_return",
    *,
    date_col: str = "date",
    method: str = "rank",
) -> pd.Series:
    """Compute cross-sectional IC for each date.

    Args:
        df: Long-panel with [date_col, factor_col, return_col].
        method: 'rank' (Spearman) or 'pearson'.

    Returns:
        Series of daily IC values indexed by date.
    """
    if method == "rank":
        ranked = df.copy()
        ranked["_factor_rank"] = cross_sectional_rank(ranked, factor_col, date_col=date_col)
        ranked["_return_rank"] = cross_sectional_rank(ranked, return_col, date_col=date_col)
        ic = ranked.groupby(date_col).apply(
            lambda g: g["_factor_rank"].corr(g["_return_rank"])
        )
    else:
        ic = df.groupby(date_col).apply(
            lambda g: g[factor_col].corr(g[return_col])
        )
    return ic.dropna()


def evaluate_ic(
    df: pd.DataFrame,
    factor_col: str = "factor_value",
    return_col: str = "next_return",
    *,
    date_col: str = "date",
    decay_horizons: list[int] | None = None,
) -> ICIREvaluation:
    """Full IC evaluation including decay analysis.

    Args:
        df: Long-panel sorted by (date, code).
        decay_horizons: List of lag periods to check IC persistence.
                        Default: [1, 3, 5, 10, 20].
    """
    if decay_horizons is None:
        decay_horizons = [1, 3, 5, 10, 20]

    rank_ic = compute_ic(df, factor_col, return_col, date_col=date_col, method="rank")
    pearson_ic = compute_ic(df, factor_col, return_col, date_col=date_col, method="pearson")

    mean_rank = float(rank_ic.mean())
    ic_std = float(rank_ic.std())
    rank_icir = mean_rank / ic_std if ic_std > 0 else 0.0
    pos_ratio = float((rank_ic > 0).mean())

    # IC Decay — shift factor forward and recompute IC
    decay_values = {}
    decay_values[0] = mean_rank
    for horizon in decay_horizons:
        df_shifted = df.copy()
        df_shifted[return_col] = df_shifted.groupby("code")[return_col].shift(-horizon)
        decay_ic = compute_ic(df_shifted, factor_col, return_col, date_col=date_col, method="rank")
        decay_values[horizon] = float(decay_ic.mean())

    decay_series = pd.Series(decay_values).sort_index()

    return ICIREvaluation(
        mean_rank_ic=mean_rank,
        rank_icir=rank_icir,
        mean_pearson_ic=float(pearson_ic.mean()),
        pearson_icir=float(pearson_ic.mean()) / float(pearson_ic.std()) if float(pearson_ic.std()) > 0 else 0.0,
        ic_std=ic_std,
        ic_positive_ratio=pos_ratio,
        ic_series=rank_ic,
        decay_series=decay_series,
        n_dates=len(rank_ic),
    )


# ─── Turnover Analysis ───────────────────────────────────────────

def compute_turnover(
    df: pd.DataFrame,
    factor_col: str = "factor_value",
    *,
    date_col: str = "date",
    code_col: str = "code",
    top_quantile: float = 0.2,
) -> TurnoverResult:
    """Compute factor turnover — how much does the top/bottom basket change day-to-day?

    Args:
        top_quantile: Fraction to use for top/bottom basket (e.g. 0.2 = top 20%).
    """
    df_sorted = df.sort_values([date_col, code_col]).copy()
    df_sorted["_rank"] = df_sorted.groupby(date_col)[factor_col].rank(pct=True)

    dates = sorted(df_sorted[date_col].unique())
    turnover_rates = []
    prev_top = None

    for d in dates:
        today = df_sorted[df_sorted[date_col] == d]
        top_codes = set(today[today["_rank"] >= (1 - top_quantile)][code_col])

        if prev_top is not None:
            if prev_top:
                stayed = len(top_codes & prev_top)
                turnover = 1.0 - stayed / len(prev_top)
            else:
                turnover = 1.0
            turnover_rates.append((d, turnover))
        prev_top = top_codes

    to_series = pd.Series(
        [t for _, t in turnover_rates],
        index=[d for d, _ in turnover_rates],
    )

    # Auto-correlation of factor values (proxy for signal stability)
    df_sorted["_prev_factor"] = df_sorted.groupby(code_col)[factor_col].shift(1)
    valid = df_sorted.dropna(subset=["_prev_factor"])
    auto_corr = float(valid[factor_col].corr(valid["_prev_factor"])) if len(valid) > 1 else 0.0

    return TurnoverResult(
        mean_turnover=float(to_series.mean()) if len(to_series) > 0 else 0.0,
        median_turnover=float(to_series.median()) if len(to_series) > 0 else 0.0,
        turnover_series=to_series,
        auto_corr=auto_corr,
    )


# ─── Sector Neutrality ───────────────────────────────────────────

def test_sector_neutrality(
    df: pd.DataFrame,
    factor_col: str = "factor_value",
    return_col: str = "next_return",
    sector_col: str = "sector",
    *,
    date_col: str = "date",
) -> SectorNeutralityResult:
    """Test if factor alpha survives sector neutralization.

    A factor that's just a sector bet will see its IC collapse after neutralization.
    A genuine alpha should retain most of its IC.

    Args:
        sector_col: Column with sector/industry labels.
    """
    if sector_col not in df.columns:
        return SectorNeutralityResult(
            raw_ic=0.0, neutral_ic=0.0,
            ic_retained_ratio=0.0, sector_r_squared=0.0,
        )

    raw_ic = compute_ic(df, factor_col, return_col, date_col=date_col, method="rank")

    # Sector-neutralize factor values
    df_neutral = df.copy()
    df_neutral[factor_col] = df_neutral[factor_col] - df_neutral.groupby(
        [date_col, sector_col]
    )[factor_col].transform("mean")

    neutral_ic = compute_ic(df_neutral, factor_col, return_col, date_col=date_col, method="rank")

    mean_raw = float(raw_ic.mean())
    mean_neutral = float(neutral_ic.mean())

    # How much of factor cross-sectional variance is explained by sectors?
    r_squares = []
    for date, group in df.groupby(date_col):
        if sector_col in group.columns and group[sector_col].nunique() > 1:
            try:
                import statsmodels.api as sm
                dummies = pd.get_dummies(group[sector_col], drop_first=True).astype(float)
                if dummies.shape[1] > 0 and len(dummies) > dummies.shape[1] + 1:
                    model = sm.OLS(group[factor_col].fillna(0), sm.add_constant(dummies)).fit()
                    r_squares.append(model.rsquared)
            except Exception:
                pass
    sector_r2 = float(np.mean(r_squares)) if r_squares else 0.0

    return SectorNeutralityResult(
        raw_ic=mean_raw,
        neutral_ic=mean_neutral,
        ic_retained_ratio=safe_div(
            pd.Series([mean_neutral]), pd.Series([mean_raw])
        ).iloc[0] if abs(mean_raw) > 1e-10 else 0.0,
        sector_r_squared=sector_r2,
    )


# ─── Factor Correlation & Redundancy ─────────────────────────────

def compute_factor_correlation(
    factor_dfs: dict[str, pd.DataFrame],
    *,
    date_col: str = "date",
    code_col: str = "code",
    factor_col: str = "factor_value",
) -> pd.DataFrame:
    """Cross-sectional correlation matrix across multiple factors.

    Args:
        factor_dfs: {factor_name: df} mapping. Each df must have [date, code, factor_value].

    Returns:
        DataFrame: correlation matrix (factor_name × factor_name).
    """
    names = list(factor_dfs.keys())
    merged = factor_dfs[names[0]][[date_col, code_col]].copy()

    for name in names:
        fdf = factor_dfs[name][[date_col, code_col, factor_col]].copy()
        fdf = fdf.rename(columns={factor_col: name})
        merged = merged.merge(fdf, on=[date_col, code_col], how="inner")

    corr_matrix = merged[names].corr()
    return corr_matrix


def flag_redundant_factors(
    corr_matrix: pd.DataFrame,
    threshold: float = 0.85,
) -> list[tuple[str, str, float]]:
    """Flag highly correlated factor pairs.

    Returns:
        List of (factor_a, factor_b, correlation) for pairs above threshold.
    """
    redundant = []
    names = list(corr_matrix.columns)
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            corr = abs(corr_matrix.iloc[i, j])
            if corr >= threshold:
                redundant.append((names[i], names[j], float(corr)))
    return sorted(redundant, key=lambda x: -x[2])


# ─── Incremental (Marginal) Factor Evaluation ───────────────────

#: Residual variance below ``RESIDUAL_VAR_EPS * var(candidate)`` is treated
#: as "fully explained by the existing set". The threshold is RELATIVE to
#: the candidate's own cross-sectional scale so the classification is
#: invariant to positive rescaling of the candidate (e.g. ×1e-8).
RESIDUAL_VAR_EPS = 1e-12


@dataclass(slots=True)
class IncrementalEvaluationResult:
    """Marginal contribution of a candidate factor given an existing factor set.

    The candidate is orthogonalized against the existing factors date by date
    (cross-sectional OLS residual); the residual IC measures the alpha that is
    NOT already captured by the existing set.
    """
    candidate_name: str
    existing_names: list[str]
    raw_mean_rank_ic: float  # candidate IC before orthogonalization (same dates)
    incremental_mean_rank_ic: float  # residual IC after orthogonalization
    incremental_ratio: float  # incremental / raw (NaN when raw is ~0)
    mean_r_squared: float  # avg share of candidate variance explained by existing set
    n_dates_used: int = 0
    n_dates_skipped: int = 0
    n_candidate_dates: int = 0  # coverage baseline: candidate dates BEFORE joins
    skip_reasons: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _require_unique_date_code(df: pd.DataFrame, source: str, *, date_col: str, code_col: str) -> None:
    """Reject duplicated (date, code) rows instead of silently joining them."""
    dup_mask = df.duplicated(subset=[date_col, code_col])
    if dup_mask.any():
        examples = df.loc[dup_mask, [date_col, code_col]].head(5).to_dict(orient="records")
        raise ValueError(
            f"{source} table has duplicated (date, code) rows — deduplicate "
            f"upstream before incremental evaluation. Examples: {examples}"
        )


def incremental_factor_evaluation(
    candidate_df: pd.DataFrame,
    existing_dfs: dict[str, pd.DataFrame],
    return_col: str = "next_return",
    *,
    date_col: str = "date",
    code_col: str = "code",
    factor_col: str = "factor_value",
) -> IncrementalEvaluationResult:
    """Evaluate the incremental (marginal) value of a candidate factor.

    For each date, the candidate factor is regressed cross-sectionally on the
    existing factor set (with intercept); the residuals are correlated
    (Spearman) with next-period returns to obtain the *incremental IC* —
    the predictive power left after the existing factors are accounted for.

    Input contract: both the candidate table and every existing-factor table
    must have unique (date, code) rows — duplicates raise ``ValueError``
    naming the offending table (no silent deduplication).

    Finite-value mask: before the per-date minimum-stock check, OLS and
    Spearman ranking, candidate values, all existing factor values and
    returns must be finite — rows with ``±inf`` (or NaN) in any of these
    columns are dropped, so results match a control with those rows
    explicitly removed.

    Coverage accounting: the baseline is the candidate's own dates BEFORE
    any join; ``n_dates_used + n_dates_skipped == n_candidate_dates`` always
    holds, and ``skip_reasons`` distinguishes whole-day no-intersection,
    all-NaN returns, insufficient valid stocks, collinear existing factors,
    constant candidate cross-sections and fully-explained cross-sections
    (residual variance negligible RELATIVE to the candidate's own scale).

    Args:
        candidate_df: Long-panel [date, code, factor_value, next_return].
        existing_dfs: {name: df} each with [date, code, factor_value].
        return_col: forward-return column in candidate_df.

    Returns:
        IncrementalEvaluationResult with raw vs incremental mean Rank IC,
        mean R² of the existing set, and per-date coverage counts.
    """
    if not existing_dfs:
        raise ValueError("existing_dfs must contain at least one factor")

    _require_unique_date_code(candidate_df, "candidate", date_col=date_col, code_col=code_col)
    for name, fdf in existing_dfs.items():
        _require_unique_date_code(fdf, f"existing factor {name!r}", date_col=date_col, code_col=code_col)

    existing_names = list(existing_dfs.keys())
    factor_cols = ["__candidate__", *existing_names]
    min_stocks = len(existing_names) + 2

    # Coverage baseline: the candidate's own dates BEFORE any join.
    candidate_dates = sorted(candidate_df[date_col].dropna().unique())
    n_candidate_dates = len(candidate_dates)

    cand = candidate_df[[date_col, code_col, factor_col, return_col]].rename(
        columns={factor_col: "__candidate__"}
    )
    merged = cand
    for name, fdf in existing_dfs.items():
        merged = merged.merge(
            fdf[[date_col, code_col, factor_col]].rename(columns={factor_col: name}),
            on=[date_col, code_col],
            how="inner",
        )
    if merged.empty:
        return IncrementalEvaluationResult(
            candidate_name="candidate",
            existing_names=existing_names,
            raw_mean_rank_ic=float("nan"),
            incremental_mean_rank_ic=float("nan"),
            incremental_ratio=float("nan"),
            mean_r_squared=float("nan"),
            n_dates_used=0,
            n_dates_skipped=n_candidate_dates,
            n_candidate_dates=n_candidate_dates,
            skip_reasons={"no_overlap": n_candidate_dates} if n_candidate_dates else {},
            warnings=["No overlapping (date, code) rows between candidate and existing factors"],
        )

    # Coerce factor and return columns to numeric ONCE, before any per-date
    # check: object columns holding pd.NA (or non-numeric strings) and
    # nullable Float64 columns must behave exactly like float64 + NaN, so
    # the finite mask below — not the dtype — decides which rows are usable.
    # Non-numeric values coerce to NaN and are dropped by the finite mask;
    # ±inf survives coercion and is dropped there too.
    numeric_cols = factor_cols + [return_col]
    for col in numeric_cols:
        merged[col] = pd.to_numeric(merged[col], errors="coerce")

    raw_ics: list[float] = []
    incr_ics: list[float] = []
    r_squareds: list[float] = []
    n_skipped = 0
    skip_reasons: dict[str, int] = {}

    def _skip(reason: str) -> None:
        nonlocal n_skipped
        n_skipped += 1
        skip_reasons[reason] = skip_reasons.get(reason, 0) + 1

    merged_by_date = {date: group for date, group in merged.groupby(date_col, sort=True)}
    for date in candidate_dates:
        group = merged_by_date.get(date)
        if group is None or group.empty:
            _skip("no_overlap")  # whole-day no intersection after joins
            continue
        if group[return_col].notna().sum() == 0:
            _skip("empty_returns")  # every return on this date is NaN
            continue
        if np.isfinite(group[return_col].to_numpy(dtype=float)).sum() == 0:
            _skip("empty_returns")  # every return on this date is non-finite
            continue
        valid = group.dropna(subset=factor_cols + [return_col])
        # Finite-value mask BEFORE the min-stock check, OLS and Spearman
        # ranking: candidate values, all existing factor values and returns
        # must be finite; ±inf rows are dropped exactly like explicit NaN
        # rows, so results match a control with those rows removed.
        finite_mask = np.isfinite(
            valid[factor_cols + [return_col]].to_numpy(dtype=float)
        ).all(axis=1)
        valid = valid[finite_mask]
        if len(valid) < min_stocks:
            _skip("insufficient_stocks")
            continue
        y = valid["__candidate__"].to_numpy(dtype=float)
        var_y = float(np.var(y))
        if not np.isfinite(var_y) or var_y <= 0.0:
            _skip("constant_candidate")  # constant candidate cross-section
            continue
        X = np.column_stack(
            [np.ones(len(valid))] + [valid[name].to_numpy(dtype=float) for name in existing_names]
        )
        coefficients, _, rank, _ = np.linalg.lstsq(X, y, rcond=None)
        if rank < X.shape[1]:
            _skip("collinear_existing")  # existing factors collinear on this cross-section
            continue
        residuals = y - X @ coefficients
        # Negligibility is judged RELATIVE to the candidate's own scale so
        # the classification survives positive rescaling of the candidate.
        if float(np.var(residuals)) <= RESIDUAL_VAR_EPS * var_y:
            _skip("fully_explained")  # candidate fully explained by existing set
            continue

        explained = float(np.var(X @ coefficients) / var_y)
        r_squareds.append(min(max(explained, 0.0), 1.0))

        residual_ic = pd.Series(residuals, index=valid.index).corr(valid[return_col], method="spearman")
        raw_ic = valid["__candidate__"].corr(valid[return_col], method="spearman")
        if not np.isnan(residual_ic):
            incr_ics.append(float(residual_ic))
            raw_ics.append(float(raw_ic))
        else:
            _skip("nan_ic")

    warnings: list[str] = []
    if not incr_ics:
        return IncrementalEvaluationResult(
            candidate_name="candidate",
            existing_names=existing_names,
            raw_mean_rank_ic=float("nan"),
            incremental_mean_rank_ic=float("nan"),
            incremental_ratio=float("nan"),
            mean_r_squared=float("nan"),
            n_dates_used=0,
            n_dates_skipped=n_skipped,
            n_candidate_dates=n_candidate_dates,
            skip_reasons=skip_reasons,
            warnings=["No usable cross-sections after joins and filters"],
        )

    raw_mean = float(np.mean(raw_ics))
    incr_mean = float(np.mean(incr_ics))
    ratio = incr_mean / raw_mean if abs(raw_mean) > 1e-9 else float("nan")
    if np.isnan(ratio):
        warnings.append("Raw mean Rank IC is ~0; incremental_ratio is not meaningful")
    if skip_reasons:
        breakdown = ", ".join(f"{reason}={count}" for reason, count in sorted(skip_reasons.items()))
        warnings.append(f"{n_skipped} candidate date(s) skipped: {breakdown}")

    return IncrementalEvaluationResult(
        candidate_name="candidate",
        existing_names=existing_names,
        raw_mean_rank_ic=raw_mean,
        incremental_mean_rank_ic=incr_mean,
        incremental_ratio=ratio,
        mean_r_squared=float(np.mean(r_squareds)),
        n_dates_used=len(incr_ics),
        n_dates_skipped=n_skipped,
        n_candidate_dates=n_candidate_dates,
        skip_reasons=skip_reasons,
        warnings=warnings,
    )


# ─── Full Evaluation ────────────────────────────────────────────

def evaluate_factor(
    df: pd.DataFrame,
    factor_name: str,
    factor_col: str = "factor_value",
    return_col: str = "next_return",
    *,
    date_col: str = "date",
    code_col: str = "code",
    sector_col: str = "sector",
    decay_horizons: list[int] | None = None,
    ic_threshold: float = 0.02,
    turnover_warn: float = 0.7,
) -> FactorEvaluationReport:
    """Run the full factor evaluation suite.

    Args:
        df: Long-panel with [date, code, factor_value, next_return, (sector)].
        ic_threshold: Minimum |mean Rank IC| to pass.
        turnover_warn: Turnover rate above which to warn.

    Returns:
        FactorEvaluationReport with all results and pass/warn/fail status.
    """
    report = FactorEvaluationReport(factor_name=factor_name)
    warnings = []

    # 1. IC analysis
    try:
        report.ic_eval = evaluate_ic(df, factor_col, return_col, date_col=date_col, decay_horizons=decay_horizons)
        if abs(report.ic_eval.mean_rank_ic) < ic_threshold:
            warnings.append(f"Rank IC |{report.ic_eval.mean_rank_ic:.4f}| < {ic_threshold} — may be too weak")
        if report.ic_eval.rank_icir < 0.3:
            warnings.append(f"ICIR {report.ic_eval.rank_icir:.2f} < 0.3 — signal too noisy")
    except Exception as e:
        warnings.append(f"IC evaluation failed: {e}")

    # 2. Turnover
    try:
        report.turnover = compute_turnover(df, factor_col, date_col=date_col, code_col=code_col)
        if report.turnover.mean_turnover > turnover_warn:
            warnings.append(f"Mean turnover {report.turnover.mean_turnover:.2%} > {turnover_warn:.0%} — may be too costly")
    except Exception as e:
        warnings.append(f"Turnover evaluation failed: {e}")

    # 3. Sector neutrality
    if sector_col in df.columns:
        try:
            report.sector_neutrality = test_sector_neutrality(
                df, factor_col, return_col, sector_col, date_col=date_col
            )
            if report.sector_neutrality.ic_retained_ratio < 0.3:
                warnings.append(
                    f"Sector neutrality: only {report.sector_neutrality.ic_retained_ratio:.0%} "
                    f"of IC retained — factor may be mostly a sector bet"
                )
        except Exception as e:
            warnings.append(f"Sector neutrality test failed: {e}")

    # Determine status
    fail_count = sum(1 for w in warnings if "failed" in w.lower() or "too weak" in w.lower())
    if fail_count > 1:
        report.status = "fail"
    elif warnings:
        report.status = "warn"
    else:
        report.status = "pass"

    report.warnings = warnings
    return report


def evaluation_summary(report: FactorEvaluationReport) -> str:
    """One-line summary string for a factor evaluation."""
    ic = report.ic_eval
    parts = [f"[{report.status.upper()}] {report.factor_name}"]

    if ic:
        parts.append(f"IC={ic.mean_rank_ic:.4f}")
        parts.append(f"ICIR={ic.rank_icir:.2f}")
        parts.append(f"+ve%={ic.ic_positive_ratio:.0%}")

    if report.turnover:
        parts.append(f"TO={report.turnover.mean_turnover:.0%}")

    if report.sector_neutrality:
        parts.append(f"SecR²={report.sector_neutrality.sector_r_squared:.0%}")

    if report.warnings:
        parts.append(f"⚠️×{len(report.warnings)}")

    return " | ".join(parts)


def compute_forward_returns(df, periods=1, price_col="close", date_col="date", code_col="code"):
    """Compute forward returns for factor evaluation."""
    df_sorted = df.sort_values([code_col, date_col]).copy()
    df_sorted["_fwd_price"] = df_sorted.groupby(code_col)[price_col].shift(-periods)
    df_sorted["next_return"] = (df_sorted["_fwd_price"] - df_sorted[price_col]) / df_sorted[price_col].replace(0, np.nan)
    return df_sorted["next_return"]


# Backward-compatible shims for existing service.py imports


def _daily_spearman(frame: pd.DataFrame, factor_col: str, return_col: str, minimum_cross_section: int) -> pd.Series:
    values: dict[pd.Timestamp, float] = {}
    for date, group in frame.groupby("date", sort=True):
        valid = group[[factor_col, return_col]].dropna()
        if len(valid) < minimum_cross_section:
            continue
        values[pd.Timestamp(date)] = float(valid[factor_col].corr(valid[return_col], method="spearman"))
    return pd.Series(values, dtype=float).dropna().sort_index()


def _daily_long_short_spreads(
    frame: pd.DataFrame,
    factor_col: str,
    return_col: str,
    *,
    minimum_half_size: int = 2,
) -> pd.Series:
    """Top-half minus bottom-half mean return per date, ranked by factor value.

    Membership is frozen by the factor alone (rows with a missing return stay
    selected; their returns are simply excluded from the leg means). Ties are
    broken by code — never by input row order — so a shuffled panel splits
    identically. With an odd cross-section the median name is excluded. A
    constant cross-section has no directional information and contributes no
    spread. A date contributes only when each half holds at least
    ``minimum_half_size`` valid returns; dates that cannot form two halves are
    simply absent.
    """
    spreads: dict[pd.Timestamp, float] = {}
    for date, group in frame.groupby("date", sort=True):
        valid = group[[factor_col, return_col, "code"]].dropna(subset=[factor_col])
        if valid[factor_col].nunique() == 1:
            continue
        valid = valid.sort_values([factor_col, "code"], kind="mergesort")
        ranks = valid[factor_col].rank(method="first")
        half = len(valid) // 2
        if half < minimum_half_size:
            continue
        bottom = valid.loc[ranks <= half, return_col].dropna()
        top = valid.loc[ranks > len(valid) - half, return_col].dropna()
        if len(bottom) < minimum_half_size or len(top) < minimum_half_size:
            continue
        spreads[pd.Timestamp(date)] = float(top.mean() - bottom.mean())
    return pd.Series(spreads, dtype=float).sort_index()


def build_factor_evaluation_report(
    panel: pd.DataFrame,
    factor_frame: pd.DataFrame,
    *,
    factor_names: list[str],
    library: str,
) -> dict[str, Any]:
    """Legacy wrapper — compatible with service.py callers. Returns per-factor IC summary."""
    for name, frame in (("panel", panel), ("factor_frame", factor_frame)):
        if frame[["date", "code"]].duplicated().any():
            raise ValueError(
                f"{name} contains duplicate (date, code) keys; refusing to evaluate an ambiguous cross-section"
            )
    # Forward returns are keyed by (date, code) and merged back onto the factor
    # values, so a shuffled panel or a non-contiguous index can never pair a
    # return with the wrong observation.
    price_frame = panel[["date", "code", "close"]].sort_values(["code", "date"]).reset_index(drop=True)
    price_frame["forward_return_1d"] = compute_forward_returns(price_frame, price_col="close")
    forward_returns = price_frame[["date", "code", "forward_return_1d"]]

    metrics: dict[str, dict[str, Any]] = {}
    for fname in factor_names:
        if fname not in factor_frame.columns:
            continue
        merged = panel[["date", "code", "close"]].merge(
            factor_frame[["date", "code", fname]], on=["date", "code"], how="left"
        )
        merged = merged.merge(forward_returns, on=["date", "code"], how="left")
        ic_series = _daily_spearman(merged, fname, "forward_return_1d", minimum_cross_section=3)
        long_short_series = _daily_long_short_spreads(merged, fname, "forward_return_1d")
        n_total = int(panel["code"].nunique() * panel["date"].nunique())
        n_obs = int(merged[fname].notna().sum())
        metrics[fname] = {
            "coverage_ratio": round(n_obs / max(n_total, 1), 4),
            "rank_ic_mean": round(float(ic_series.mean()), 6) if len(ic_series) > 0 else 0.0,
            "rank_ic_ir": round(float(ic_series.mean() / max(ic_series.std(), 1e-9)), 6) if len(ic_series) > 0 else 0.0,
            # The long-short spread is a return difference, not a RankIC mean;
            # it is None (never a silent 0) when no date can form two halves.
            "long_short_mean": round(float(long_short_series.mean()), 6) if len(long_short_series) > 0 else None,
            # Required by validation.py:build_validation_report
            "non_null_count": n_obs,
            "cross_section_count": int(panel["date"].nunique()),
        }
    return {
        "library": library,
        "dataset": {
            "rows": int(len(panel)),
            "codes": int(panel["code"].nunique()),
            "dates": int(panel["date"].nunique()),
        },
        "summary": {"metrics": metrics, "factor_count": len(metrics)},
    }


def build_alpha101_evaluation_report(df, factor_frame, *, factor_names=None, **kwargs):
    """Legacy wrapper for alpha101 evaluation. Delegates to build_factor_evaluation_report."""
    if factor_names is None:
        factor_names = kwargs.pop("factor_names", [])
    return build_factor_evaluation_report(
        df, factor_frame, factor_names=list(factor_names), library=kwargs.get("library", "Alpha101")
    )


__all__ = [
    "ICResult", "ICIREvaluation", "TurnoverResult",
    "SectorNeutralityResult", "FactorEvaluationReport",
    "compute_ic", "evaluate_ic", "compute_turnover",
    "test_sector_neutrality", "compute_factor_correlation",
    "flag_redundant_factors", "incremental_factor_evaluation",
    "evaluate_factor", "evaluation_summary",
    "build_factor_evaluation_report", "build_alpha101_evaluation_report",
    "compute_forward_returns",
]
