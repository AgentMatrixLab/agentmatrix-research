#!/usr/bin/env python3
"""
Deflated Sharpe Ratio (DSR) — Bailey & López de Prado (2014).

Selecting the best factor out of N tried inflates its measured Sharpe
ratio: the winner is partly the luckiest of N draws. The DSR discounts a
factor's Sharpe by the expected maximum Sharpe achievable by pure chance
across N independent trials, then asks whether the observed Sharpe is
still statistically significant.

Two functions:

  - ``expected_max_sharpe(sr_variance, n_trials)``: E[max SR] under the
    null that all N trials are zero-skill, using the standard
    extreme-value approximation
        SR0 = sqrt(V[SR]) * ((1 - γ) * Z(1 - 1/N) + γ * Z(1 - 1/(N·e)))
    with γ = 0.5772... (Euler–Mascheroni constant).

  - ``deflated_sharpe_ratio(sr, n, n_trials, skew, kurtosis, ...)``:
        DSR = Φ( (SR - SR0) * sqrt(n - 1)
                 / sqrt(1 - skew·SR + (kurt - 1)/4 · SR²) )
    where ``kurtosis`` is the *Pearson* (non-excess) kurtosis, i.e. the
    fourth standardised moment (normal ≈ 3, not 0).

``check_deflated_sharpe`` wraps both into a four-way verdict matching the
Gate 0 style (pass / fail / insufficient_evidence / not_applicable) so it
can drop straight into the submission pipeline.

References: Bailey & López de Prado, "The Deflated Sharpe Ratio:
Correcting for Selection Bias, Backtest Overfitting and Non-Normality"
(Journal of Portfolio Management, 2014).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

# Verdict status values (aligned with data_integrity.Gate 0 style).
STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_INSUFFICIENT_EVIDENCE = "insufficient_evidence"
STATUS_NOT_APPLICABLE = "not_applicable"

# Euler–Mascheroni constant used by the expected-maximum approximation.
EULER_GAMMA = 0.5772156649015329

# Default significance level for the DSR test.
DEFAULT_ALPHA = 0.05


def _norm_cdf(x: float) -> float:
    """Standard normal CDF via math.erf (no scipy dependency)."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Standard normal quantile via inverse-erf bisection (no scipy)."""
    if not 0.0 < p < 1.0:
        raise ValueError(f"p must be in (0, 1), got {p}")
    # Bisection on the CDF: robust, plenty precise for p in (1e-12, 1-1e-12).
    lo, hi = -40.0, 40.0
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if _norm_cdf(mid) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def expected_max_sharpe(sr_variance: float, n_trials: int) -> float:
    """Expected maximum Sharpe ratio across ``n_trials`` zero-skill trials.

    Parameters
    ----------
    sr_variance:
        Variance of the *across-trial* SR estimates, V[SR] (per-trial
        estimation variance of the Sharpe ratio).
    n_trials:
        Number of independent trials N. Must be >= 2 (N=1 has no
        selection effect and yields 0.0).
    """
    if n_trials < 1:
        raise ValueError(f"n_trials must be >= 1, got {n_trials}")
    if sr_variance < 0:
        raise ValueError(f"sr_variance must be >= 0, got {sr_variance}")
    if n_trials == 1:
        return 0.0
    n = float(n_trials)
    z1 = _norm_ppf(1.0 - 1.0 / n)
    z2 = _norm_ppf(1.0 - 1.0 / (n * math.e))
    sr0 = math.sqrt(sr_variance) * ((1.0 - EULER_GAMMA) * z1 + EULER_GAMMA * z2)
    return max(sr0, 0.0)


def _ensure_finite(value: float, name: str) -> float:
    """Return ``value`` as float, raising when it is not finite."""
    try:
        v = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number, got {value!r}") from exc
    if not math.isfinite(v):
        raise ValueError(f"{name} must be finite, got {v}")
    return v


def _ensure_count(value: Any, name: str, minimum: int) -> int:
    """Return ``value`` as an exact integer count, rejecting non-integers."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite integer >= {minimum}, got {value!r}")
    v = float(value)
    if not math.isfinite(v) or v != int(v):
        raise ValueError(f"{name} must be a finite integer >= {minimum}, got {value!r}")
    v = int(v)
    if v < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {v}")
    return v


def deflated_sharpe_ratio(
    sr: float,
    n: int,
    n_trials: int,
    *,
    skew: float = 0.0,
    kurtosis: float = 3.0,
    sr_benchmark: float | None = None,
    sr_variance: float | None = None,
    periods_per_year: float | None = None,
) -> float:
    """Probability that the true SR exceeds the deflated benchmark.

    Parameters
    ----------
    sr:
        Observed Sharpe. Per-period by default; annualized when
        ``periods_per_year`` is given (see below).
    n:
        Number of return observations used to estimate ``sr``.
    n_trials:
        Number of independent trials N tried before this one won.
    skew:
        Sample skewness of returns.
    kurtosis:
        *Pearson* kurtosis (fourth standardised moment; normal ≈ 3).
    sr_benchmark:
        Benchmark SR. Defaults to the expected maximum SR under the null
        with ``n_trials`` trials (requires ``sr_variance`` then). Same
        unit convention as ``sr``.
    sr_variance:
        Across-trial variance of SR estimates, V[SR]; required when
        ``sr_benchmark`` is not supplied. Same unit convention as ``sr``.
    periods_per_year:
        Optional explicit unit declaration. When given, ``sr``,
        ``sr_benchmark`` and ``sr_variance`` are ANNUALIZED and are
        converted to per-period values here: SR and benchmark are divided
        by ``sqrt(periods_per_year)``, the variance by
        ``periods_per_year``. Example: 252 daily observations with an
        annualized SR of 1.0 → pass ``periods_per_year=252`` and the
        function uses the daily SR ``1/sqrt(252)``. When omitted, every
        input must already be per-period. Units are never inferred from
        magnitude.
    """
    n = _ensure_count(n, "n", 2)
    n_trials = _ensure_count(n_trials, "n_trials", 1)
    sr = _ensure_finite(sr, "sr")
    skew = _ensure_finite(skew, "skew")
    kurtosis = _ensure_finite(kurtosis, "kurtosis")
    if sr_benchmark is not None:
        sr_benchmark = _ensure_finite(sr_benchmark, "sr_benchmark")
    if sr_variance is not None:
        sr_variance = _ensure_finite(sr_variance, "sr_variance")
        if sr_variance < 0:
            raise ValueError(f"sr_variance must be >= 0, got {sr_variance}")

    if periods_per_year is not None:
        ppy = _ensure_finite(periods_per_year, "periods_per_year")
        if ppy <= 0:
            raise ValueError(f"periods_per_year must be > 0, got {ppy}")
        # Annualized → per-period: SR scales with 1/sqrt(periods), the
        # across-trial SR variance scales with 1/periods.
        sr = sr / math.sqrt(ppy)
        if sr_benchmark is not None:
            sr_benchmark = sr_benchmark / math.sqrt(ppy)
        if sr_variance is not None:
            sr_variance = sr_variance / ppy

    if sr_benchmark is None:
        if sr_variance is None:
            raise ValueError(
                "either sr_benchmark or sr_variance must be provided"
            )
        sr_benchmark = expected_max_sharpe(sr_variance, n_trials)

    denom = 1.0 - skew * sr + (kurtosis - 1.0) / 4.0 * sr * sr
    if denom <= 0:
        raise ValueError(
            f"non-positive variance denominator ({denom:.6g}); "
            "SR/skew/kurtosis combination is out of range"
        )
    stat = (sr - sr_benchmark) * math.sqrt(n - 1) / math.sqrt(denom)
    return _norm_cdf(stat)


@dataclass
class DSRVerdict:
    """Four-way verdict for one deflated-Sharpe check."""

    status: str  # pass / fail / insufficient_evidence / not_applicable
    passed: bool = False
    issues: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "passed": self.passed,
            "issues": list(self.issues),
            "details": dict(self.details),
        }


def check_deflated_sharpe(
    *,
    sr: Optional[float] = None,
    n: Optional[int] = None,
    n_trials: Optional[int] = None,
    sr_variance: Optional[float] = None,
    skew: float = 0.0,
    kurtosis: float = 3.0,
    alpha: float = DEFAULT_ALPHA,
    sr_benchmark: Optional[float] = None,
    periods_per_year: Optional[float] = None,
) -> DSRVerdict:
    """Gate-style wrapper: is the observed SR significant after deflation?

    Four-way status:
      - ``not_applicable``: no SR supplied at all (nothing to test).
      - ``insufficient_evidence``: SR present but missing inputs
        (``n``, ``n_trials``/``sr_variance``) needed to run the test, or
        present inputs are invalid (non-finite statistics, non-integer
        counts, ``alpha`` outside (0, 1)) — never a silent pass.
      - ``pass`` / ``fail``: DSR >= 1 - alpha, or below.

    ``sr``, ``sr_benchmark`` and ``sr_variance`` are per-period unless
    ``periods_per_year`` is given (annualized inputs, converted here —
    see :func:`deflated_sharpe_ratio`).
    """
    if sr is None:
        return DSRVerdict(
            status=STATUS_NOT_APPLICABLE,
            passed=False,
            issues=["no Sharpe ratio supplied"],
            details={},
        )

    # Unified input validation BEFORE any comparison, conversion or
    # formatting: wrong types or non-finite values yield an explainable
    # insufficient_evidence verdict instead of a TypeError crash (e.g.
    # comparing a string sr_variance against 0). Unrelated internal
    # exceptions are not swallowed — only ValueError from these
    # validators is turned into evidence issues.
    invalid: list[str] = []
    try:
        sr_val = _ensure_finite(sr, "sr")
    except ValueError as exc:
        invalid.append(str(exc))
        sr_val = None
    if n is not None:
        try:
            _ensure_count(n, "n", 2)
        except ValueError as exc:
            invalid.append(str(exc))
    if n_trials is not None:
        try:
            _ensure_count(n_trials, "n_trials", 1)
        except ValueError as exc:
            invalid.append(str(exc))
    if sr_variance is not None:
        try:
            var_val = _ensure_finite(sr_variance, "sr_variance")
            if var_val < 0:
                invalid.append(f"sr_variance must be >= 0, got {sr_variance!r}")
        except ValueError as exc:
            invalid.append(str(exc))
    if sr_benchmark is not None:
        try:
            sr_benchmark = _ensure_finite(sr_benchmark, "sr_benchmark")
        except ValueError as exc:
            invalid.append(str(exc))
    try:
        _ensure_finite(skew, "skew")
        _ensure_finite(kurtosis, "kurtosis")
    except ValueError as exc:
        invalid.append(str(exc))
    if periods_per_year is not None:
        try:
            ppy_val = _ensure_finite(periods_per_year, "periods_per_year")
            if ppy_val <= 0:
                invalid.append(f"periods_per_year must be > 0, got {ppy_val}")
        except ValueError as exc:
            invalid.append(str(exc))
    if invalid:
        return DSRVerdict(
            status=STATUS_INSUFFICIENT_EVIDENCE,
            passed=False,
            issues=invalid,
            details={"sr": sr},
        )

    # Consistent contract: numeric strings are accepted, and the VALIDATED
    # float is used everywhere downstream — calculation, success/failure
    # reports and ``details`` — so a string SR can never reach the
    # failure-message formatting (``SR={sr:.4f}``) or the results dict in
    # raw form.
    sr = sr_val

    missing: list[str] = []
    if n is None:
        missing.append("n (number of return observations, >= 2)")
    if n_trials is None:
        missing.append("n_trials (number of independent trials, >= 1)")
    if sr_benchmark is None and sr_variance is None:
        missing.append("sr_variance (across-trial SR variance) or sr_benchmark")
    if missing:
        return DSRVerdict(
            status=STATUS_INSUFFICIENT_EVIDENCE,
            passed=False,
            issues=[f"missing or invalid inputs: {', '.join(missing)}"],
            details={"sr": sr},
        )

    if not (isinstance(alpha, (int, float)) and 0.0 < float(alpha) < 1.0):
        return DSRVerdict(
            status=STATUS_INSUFFICIENT_EVIDENCE,
            passed=False,
            issues=[f"alpha must be in (0, 1), got {alpha!r}"],
            details={"sr": sr},
        )

    try:
        dsr = deflated_sharpe_ratio(
            sr,
            n,  # type: ignore[arg-type]
            n_trials,  # type: ignore[arg-type]
            skew=skew,
            kurtosis=kurtosis,
            sr_benchmark=sr_benchmark,
            sr_variance=sr_variance,
            periods_per_year=periods_per_year,
        )
    except ValueError as exc:
        return DSRVerdict(
            status=STATUS_INSUFFICIENT_EVIDENCE,
            passed=False,
            issues=[str(exc)],
            details={"sr": sr},
        )

    threshold = 1.0 - alpha
    passed = dsr >= threshold
    details = {
        "sr": sr,
        "n": n,
        "n_trials": n_trials,
        "sr_benchmark": sr_benchmark
        if sr_benchmark is not None
        else expected_max_sharpe(
            _ensure_finite(sr_variance, "sr_variance"), int(n_trials)  # type: ignore[arg-type]
        ),
        "dsr": dsr,
        "alpha": alpha,
        "threshold": threshold,
        "periods_per_year": periods_per_year,
    }
    issues: list[str] = []
    if not passed:
        issues.append(
            f"DSR={dsr:.4f} below threshold {threshold:.4f}: "
            f"SR={sr:.4f} not significant after deflation over "
            f"{n_trials} trials"
        )
    return DSRVerdict(
        status=STATUS_PASS if passed else STATUS_FAIL,
        passed=passed,
        issues=issues,
        details=details,
    )
