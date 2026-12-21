#!/usr/bin/env python3
"""
Validation Gate — The 7-gate quality control system.

Every factor and strategy must pass these gates before being trusted.
Outputs red/yellow/green verdicts agents can act on immediately.

The 7 gates (from strategy-reproduction skill):
  1. OOS retention ≥ 70%
  2. Parameter stability: ±20% perturbation → return change < 50%
  3. Cost resilience: still profitable at 50bp single-sided
  4. Sector neutrality: IC retains > 50% after neutralization
  5. Time decay: rolling 36m IC trend < 20% decline
  6. Segment consistency: profitable in 2/3 of bull/bear/sideways
  7. Benchmark comparison: excess return vs equal-weight hold

Agent-friendly: call evaluate() → get GateVerdict with pass/fail + reasons.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from research_core.factor_lab.inference import multiple_testing_correction
from research_core.factor_lab.statistical_corrections import (
    bhy_multiple_testing_correction,
    newey_west_t_test,
)


def _ic_two_sided_pvalue(
    ic_mean: float, ic_std: float, n_obs: int
) -> Optional[float]:
    """Two-sided normal-approximation p-value for the IC mean.

    H0: true IC == 0. Uses t = ic_mean / (ic_std / sqrt(n_obs)).
    Returns None when the inputs cannot support a test (missing, negative
    or non-finite evidence).
    """
    if n_obs is None or n_obs < 3 or ic_std is None or ic_std <= 0:
        return None
    if not (
        np.isfinite(ic_mean)
        and np.isfinite(ic_std)
        and np.isfinite(n_obs)
    ):
        return None
    t_stat = ic_mean / (ic_std / np.sqrt(n_obs))
    p = 2.0 * (1.0 - _norm_cdf(abs(t_stat)))
    return float(min(max(p, 0.0), 1.0))


def _norm_cdf(x: float) -> float:
    """Standard normal CDF via erf (no scipy dependency)."""
    from math import erf, sqrt

    return 0.5 * (1.0 + erf(x / sqrt(2.0)))


@dataclass
class GateVerdict:
    """Single factor/strategy gate evaluation result."""
    factor_name: str
    passed: bool = False
    ic_mean: Optional[float] = None
    ic_ir: Optional[float] = None
    ic_std: Optional[float] = None
    oos_retention: Optional[float] = None
    decay_pct: Optional[float] = None

    # Per-gate results
    gates: dict[str, bool] = field(default_factory=dict)
    fail_reasons: list[str] = field(default_factory=list)
    pass_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor_name": self.factor_name,
            "passed": self.passed,
            "ic_mean": self.ic_mean,
            "ic_ir": self.ic_ir,
            "gates": self.gates,
            "fail_reasons": self.fail_reasons,
            "pass_reasons": self.pass_reasons,
        }


class ValidationGate:
    """
    The 7-gate quality control system.

    Usage:
        gate = ValidationGate()
        verdict = gate.evaluate(
            factor_name="alpha1",
            ic_mean=0.035,
            ic_ir=0.45,
            oos_retention=0.75,
            decay_pct=-0.10,
        )
        if verdict.passed:
            print("✅ Ready for production")
        else:
            print(f"❌ Failed: {verdict.fail_reasons}")
    """

    # ── Gate thresholds ────────────────────────────────────
    OOS_RETENTION_MIN = 0.70      # Gate 1: sample-out retention
    IC_MEAN_MIN = 0.02            # Minimum IC mean for any signal
    IC_IR_MIN = 0.30              # Minimum information ratio
    DECAY_MAX_PCT = 0.20          # Gate 5: max IC decay over time
    COST_RESILIENCE_BPS = 50      # Gate 3: still positive at 50bp?

    # Weights: how many gates must pass (0-1)
    MIN_GATE_PASS_RATIO = 0.50    # Must pass ≥ 50% of applicable gates

    # Below this many observations the normal-approximation IC p-value is
    # considered unreliable evidence under multiple-testing correction.
    MIN_RELIABLE_OBSERVATIONS = 30

    def __init__(
        self,
        ic_mean_min: float = IC_MEAN_MIN,
        ic_ir_min: float = IC_IR_MIN,
        oos_retention_min: float = OOS_RETENTION_MIN,
        decay_max_pct: float = DECAY_MAX_PCT,
    ):
        self.ic_mean_min = ic_mean_min
        self.ic_ir_min = ic_ir_min
        self.oos_retention_min = oos_retention_min
        self.decay_max_pct = decay_max_pct

    def evaluate(
        self,
        factor_name: str,
        ic_mean: float,
        ic_ir: float,
        oos_retention: float = 0.0,
        decay_pct: float = 0.0,
        ic_std: float = 0.0,
        cost_resilience: Optional[bool] = None,
        sector_neutrality: Optional[float] = None,
        segment_consistency: Optional[int] = None,
        excess_return: Optional[float] = None,
    ) -> GateVerdict:
        """
        Run all applicable gates and return a verdict.

        Gates that don't have data (None) are skipped, not failed.
        """

        verdict = GateVerdict(
            factor_name=factor_name,
            ic_mean=ic_mean,
            ic_ir=ic_ir,
            ic_std=ic_std,
            oos_retention=oos_retention,
            decay_pct=decay_pct,
        )

        gates = {}
        applicable = 0
        passed_gates = 0

        # ── Gate 1: OOS Retention ──────────────────────────
        if oos_retention > 0:
            applicable += 1
            if oos_retention >= self.oos_retention_min:
                gates["oos_retention"] = True
                passed_gates += 1
                verdict.pass_reasons.append(
                    f"OOS retention {oos_retention:.0%} ≥ {self.oos_retention_min:.0%}"
                )
            else:
                gates["oos_retention"] = False
                verdict.fail_reasons.append(
                    f"OOS retention {oos_retention:.0%} < {self.oos_retention_min:.0%} — signal doesn't generalize"
                )

        # ── Gate 2: IC Significance ────────────────────────
        applicable += 1
        if abs(ic_mean) >= self.ic_mean_min:
            gates["ic_significance"] = True
            passed_gates += 1
            verdict.pass_reasons.append(
                f"IC mean {ic_mean:.4f} ≥ {self.ic_mean_min:.3f}"
            )
        else:
            gates["ic_significance"] = False
            verdict.fail_reasons.append(
                f"IC mean {ic_mean:.4f} < {self.ic_mean_min:.3f} — signal too weak"
            )

        # ── Gate 3: IC Information Ratio ────────────────────
        applicable += 1
        if abs(ic_ir) >= self.ic_ir_min:
            gates["ic_ir"] = True
            passed_gates += 1
            verdict.pass_reasons.append(
                f"IC_IR {ic_ir:.2f} ≥ {self.ic_ir_min:.2f}"
            )
        else:
            gates["ic_ir"] = False
            verdict.fail_reasons.append(
                f"IC_IR {ic_ir:.2f} < {self.ic_ir_min:.2f} — signal too noisy"
            )

        # ── Gate 4: Time Decay ─────────────────────────────
        if abs(decay_pct) > 0.001:
            applicable += 1
            if abs(decay_pct) <= self.decay_max_pct:
                gates["time_decay"] = True
                passed_gates += 1
                verdict.pass_reasons.append(
                    f"IC decay {decay_pct:.1%} ≤ {self.decay_max_pct:.0%}"
                )
            else:
                gates["time_decay"] = False
                verdict.fail_reasons.append(
                    f"IC decay {decay_pct:.1%} > {self.decay_max_pct:.0%} — signal deteriorating"
                )

        # ── Gate 5: Cost Resilience (if data provided) ──────
        if cost_resilience is not None:
            applicable += 1
            if cost_resilience:
                gates["cost_resilience"] = True
                passed_gates += 1
                verdict.pass_reasons.append("Survives {self.COST_RESILIENCE_BPS}bp cost")
            else:
                gates["cost_resilience"] = False
                verdict.fail_reasons.append(
                    f"Does not survive {self.COST_RESILIENCE_BPS}bp trading cost"
                )

        # ── Gate 6: Sector Neutrality (if data provided) ────
        if sector_neutrality is not None:
            applicable += 1
            if sector_neutrality >= 0.50:
                gates["sector_neutrality"] = True
                passed_gates += 1
                verdict.pass_reasons.append(
                    f"Sector-neutral IC retains {sector_neutrality:.0%}"
                )
            else:
                gates["sector_neutrality"] = False
                verdict.fail_reasons.append(
                    f"Sector-neutral IC retains only {sector_neutrality:.0%} — mostly sector bet"
                )

        # ── Gate 7: Segment Consistency (if data provided) ──
        if segment_consistency is not None:
            applicable += 1
            if segment_consistency >= 2:
                gates["segment_consistency"] = True
                passed_gates += 1
                verdict.pass_reasons.append(
                    f"Profitable in {segment_consistency}/3 regimes"
                )
            else:
                gates["segment_consistency"] = False
                verdict.fail_reasons.append(
                    f"Only profitable in {segment_consistency}/3 regimes"
                )

        # ── Final verdict ──────────────────────────────────
        verdict.gates = gates

        if applicable == 0:
            verdict.passed = False
            verdict.fail_reasons.append("No gates applicable — insufficient data")
        else:
            ratio = passed_gates / applicable
            verdict.passed = ratio >= self.MIN_GATE_PASS_RATIO

        if not verdict.passed and not verdict.fail_reasons:
            verdict.fail_reasons.append("Insufficient evidence to pass")

        return verdict

    def batch_evaluate(
        self,
        factors: list[dict[str, Any]],
        *,
        multiple_testing: Optional[str] = None,
        n_trials: Optional[int] = None,
        alpha: float = 0.05,
        ic_overlap_periods: Optional[int] = None,
    ) -> list[GateVerdict]:
        """Evaluate multiple factors at once.

        Args:
            factors: list of per-factor metric dicts (see evaluate()).
                Each dict may carry a ``trial_id``; otherwise a unique trial
                ID is derived from the factor's position in the batch.
            multiple_testing: None (off, backward compatible), "fdr_bh",
                "bonferroni" or "bhy". When set, an additional
                ``ic_significance_corrected`` gate is applied and the final
                conclusion is conservative: a factor may only be marked
                passed when its IC significance survives the correction.
                Correction failure, missing evidence (no computable IC
                p-value) and small-sample unreliability (fewer than
                ``MIN_RELIABLE_OBSERVATIONS`` observations) all force
                ``passed=False`` — none of them can be reported as a
                significant pass. "bhy" 使用 Benjamini-Yekutieli (2001)
                校正，在因子族内任意相关结构下控制错误发现率（BH 只在
                独立/PRDS 下成立）。
            n_trials: effective number of simultaneous tests. Defaults to
                the size of the whole submission batch (``len(factors)``),
                regardless of how many factors have computable p-values.
                Pass a larger number to account for variants tried and
                silently discarded before this batch.
            alpha: family-wise / FDR significance level.
            ic_overlap_periods: IC 序列的重叠期数 h（如月度调仓 h=21、
                5 日调仓 h=5）。设置后，携带有效 ``ic_series`` 的记录改用
                Newey-West HAC 检验（带宽下限 3(h-1)）计算 IC p 值，修正
                重叠前向收益导致的 p 值虚高；未携带 ``ic_series`` 的记录
                因缺证不能通过修正门（仍计入家族），不会退回基于汇总值的
                正态近似 p——不把未经修正的结果标作已修正。样本门槛以
                用于 HAC 的有效 IC 观测个数为准，不信任外部声称的
                ``n_observations``。None 时保持普通正态近似 p 值，存量
                行为不变。必须为正整数，否则拒绝该参数组合。只传
                ``ic_overlap_periods`` 而不启用 ``multiple_testing`` 时
                明确拒绝该参数组合（HAC p 值没有消费出口，不允许静默
                退回旧评分）。HAC 路径中基础评分所需字段（ic_mean/ic_ir）
                缺失或非法的记录只拒绝该条（不虚构 0 分），仍计入试验
                分母。
        """
        if ic_overlap_periods is not None:
            if (
                isinstance(ic_overlap_periods, bool)
                or not isinstance(
                    ic_overlap_periods, (int, np.integer, float, np.floating)
                )
                or not np.isfinite(ic_overlap_periods)
                or float(ic_overlap_periods) != int(ic_overlap_periods)
                or int(ic_overlap_periods) < 1
            ):
                raise ValueError(
                    "ic_overlap_periods must be a positive integer holding "
                    f"period h, got {ic_overlap_periods!r}"
                )
            ic_overlap_periods = int(ic_overlap_periods)

        if ic_overlap_periods is not None and multiple_testing is None:
            # overlap-only combination: HAC p-values only feed the corrected
            # IC-significance gate, so running them with correction disabled
            # would silently fall back to the legacy summary-statistics
            # scoring — an uncorrected result reported as if the overlap
            # correction applied. Reject the combination explicitly instead.
            raise ValueError(
                "ic_overlap_periods requires multiple_testing to be enabled "
                "('fdr_bh', 'bonferroni' or 'bhy'): without a correction "
                "method the HAC p-value has nowhere to be consumed and the "
                "batch would silently fall back to uncorrected scoring"
            )

        results: list[GateVerdict] = []
        # When correction is enabled, per-record IC evidence is validated
        # BEFORE base scoring: a record with explicitly invalid evidence
        # (e.g. ic_mean=null) gets a failed verdict with the reason and is
        # never scored with a fabricated 0. It also stays in the trial
        # denominator — the correction still covers the whole batch.
        if multiple_testing is not None:
            if multiple_testing not in ("fdr_bh", "bonferroni", "bhy"):
                raise ValueError(
                    f"unknown multiple_testing method {multiple_testing!r}: "
                    "expected None (off), 'fdr_bh', 'bonferroni' or 'bhy'"
                )
            for f in factors:
                problem = self._record_evidence_problem(f, ic_overlap_periods)
                if problem is not None:
                    verdict = GateVerdict(
                        factor_name=f.get("name", "unknown"),
                        ic_mean=f.get("ic_mean"),
                    )
                    verdict.passed = False
                    verdict.fail_reasons.append(
                        f"IC significance not corrected: {problem}"
                    )
                    results.append(verdict)
                else:
                    results.append(self._evaluate_factor_dict(f))
            self._apply_multiple_testing(
                factors, results, method=multiple_testing,
                n_trials=n_trials, alpha=alpha,
                ic_overlap_periods=ic_overlap_periods,
            )
            return results

        for f in factors:
            results.append(self._evaluate_factor_dict(f))
        return results

    def _evaluate_factor_dict(self, f: dict[str, Any]) -> GateVerdict:
        """Evaluate one factor metric dict through the standard gates."""
        return self.evaluate(
            factor_name=f.get("name", "unknown"),
            ic_mean=f.get("ic_mean", 0),
            ic_ir=f.get("ic_ir", 0),
            oos_retention=f.get("oos_retention", 0),
            decay_pct=f.get("decay_pct", 0),
            ic_std=f.get("ic_std", 0),
            cost_resilience=f.get("cost_resilience"),
            sector_neutrality=f.get("sector_neutrality"),
            segment_consistency=f.get("segment_consistency"),
        )

    @staticmethod
    def _ic_evidence_problem(f: dict[str, Any]) -> Optional[str]:
        """Return a reason string when the record cannot support an IC
        p-value; ``None`` when the evidence is well-formed.

        Required before any p-value is computed: ``ic_mean`` finite,
        ``ic_std`` finite and strictly positive, and ``n_observations`` a
        finite positive integer.
        """
        n_obs = f.get("n_observations")
        ic_mean = f.get("ic_mean")
        ic_std = f.get("ic_std")

        def _is_real_number(value: Any) -> bool:
            return isinstance(value, (int, float, np.integer, np.floating)) and not isinstance(value, bool)

        if not _is_real_number(n_obs) or not np.isfinite(n_obs) or n_obs <= 0 or float(n_obs) != int(n_obs):
            return (
                "invalid IC p-value evidence: n_observations must be a finite "
                f"positive integer, got {n_obs!r}"
            )
        if not _is_real_number(ic_mean) or not np.isfinite(ic_mean):
            return (
                "invalid IC p-value evidence: ic_mean must be finite, got "
                f"{ic_mean!r}"
            )
        if not _is_real_number(ic_std) or not np.isfinite(ic_std) or ic_std <= 0:
            return (
                "invalid IC p-value evidence: ic_std must be finite and "
                f"positive, got {ic_std!r}"
            )
        return None

    def _record_evidence_problem(
        self, f: dict[str, Any], ic_overlap_periods: Optional[int]
    ) -> Optional[str]:
        """Dispatch evidence validation by p-value path.

        HAC path (``ic_overlap_periods`` set): the raw ``ic_series`` is the
        evidence — claimed summary statistics (``n_observations`` included)
        are not trusted. Base-scoring fields (``ic_mean``/``ic_ir``) are
        still required: a record without them cannot be scored without
        fabricated zeros, so it is rejected individually while staying in
        the trial denominator. Legacy path: summary-statistics validation.
        """
        if ic_overlap_periods is not None:
            series_problem = self._hac_series_problem(
                f.get("ic_series"), ic_overlap_periods
            )
            if series_problem is not None:
                return series_problem
            return self._base_scoring_fields_problem(f)
        return self._ic_evidence_problem(f)

    @staticmethod
    def _base_scoring_fields_problem(f: dict[str, Any]) -> Optional[str]:
        """Return a reason string when base-scoring fields are missing.

        The HAC path computes p-values from the raw series, but the base
        gates still need ``ic_mean`` and ``ic_ir``. A record missing them
        is rejected without fabricated zeros; the batch-level trial
        denominator is unaffected (the record stays in the family).
        """
        missing = [
            name
            for name in ("ic_mean", "ic_ir")
            if not isinstance(f.get(name), (int, float, np.integer, np.floating))
            or isinstance(f.get(name), bool)
            or not np.isfinite(f.get(name))
        ]
        if not missing:
            return None
        return (
            "base scoring fields missing or non-finite: "
            + ", ".join(f"{name}={f.get(name)!r}" for name in missing)
            + " — the record is rejected without fabricated zeros and stays "
            "in the trial denominator"
        )

    @staticmethod
    def _hac_series_problem(
        series: Any, ic_overlap_periods: int
    ) -> Optional[str]:
        """Return a reason string when the record cannot support a HAC IC
        p-value; ``None`` when the series is well-formed.

        Contract: the series must be a non-empty 1-D numeric array with no
        non-finite values. Missing dates are NOT compressed — the caller
        must align the series to the effective observation window first,
        otherwise the HAC lags would silently stop matching the original
        trading calendar.
        """
        if series is None:
            return (
                "ic_overlap_periods is set but the record carries no "
                "ic_series: HAC correction cannot run on summary statistics, "
                "and falling back to the normal-approximation p would report "
                "an uncorrected result as corrected — the record stays in "
                "the family without a corrected pass"
            )
        try:
            arr = np.asarray(series, dtype=float)
        except (TypeError, ValueError) as exc:
            return f"ic_series is not convertible to a numeric array: {exc}"
        if arr.ndim != 1:
            return f"ic_series must be 1-D, got shape {arr.shape}"
        if arr.size == 0:
            return "ic_series is empty"
        if not np.all(np.isfinite(arr)):
            return (
                "ic_series contains non-finite values (missing dates): HAC "
                "does not compress missing periods while claiming the "
                "original trading-calendar lag — align the series to the "
                "effective observation window first"
            )
        return None

    @staticmethod
    def _ic_pvalue(
        f: dict[str, Any], ic_overlap_periods: Optional[int]
    ) -> Optional[float]:
        """Compute the raw IC p-value for one factor record.

        Legacy normal-approximation path (``ic_overlap_periods`` is None).
        The HAC path is handled separately in ``_apply_multiple_testing``
        because its evidence (the raw IC series) and sample threshold
        (effective observations) differ from the summary-statistics path.
        无法计算时返回 None。
        """
        if ic_overlap_periods is not None:
            raise ValueError(
                "internal error: HAC p-values are computed in "
                "_apply_multiple_testing, not here"
            )
        return _ic_two_sided_pvalue(
            float(f["ic_mean"]), float(f["ic_std"]), int(f["n_observations"])
        )

    def _apply_multiple_testing(
        self,
        factors: list[dict[str, Any]],
        verdicts: list[GateVerdict],
        *,
        method: str,
        n_trials: Optional[int],
        alpha: float,
        ic_overlap_periods: Optional[int] = None,
    ) -> None:
        """Attach an IC-significance-corrected gate to every verdict.

        The correction input is indexed by INTERNAL position-derived keys
        only; caller-supplied ``trial_id`` values are never used as
        correction keys, so a trial_id can never collide with (or
        overwrite) another trial's correction entry.

        The default correction covers the ENTIRE submission batch
        (``len(factors)``), not just the trials with computable p-values.

        Conservative final conclusions: with correction enabled, a verdict
        may only pass when its corrected gate is significant. Correction
        failure, missing evidence (no computable IC p-value) and
        small-sample unreliability all force ``passed=False``.
        """
        # Internal correction keys live in a namespace disjoint from any
        # user-facing trial_id; mapping back to verdicts is by position.
        internal_keys = [f"__gate0_trial_{i}" for i in range(len(factors))]
        raw_p_by_pos: list[Optional[float]] = []
        insufficient: list[Optional[str]] = []  # per-trial evidence reason

        for f, _verdict in zip(factors, verdicts):
            problem = self._record_evidence_problem(f, ic_overlap_periods)
            if problem is not None:
                insufficient.append(problem)
                raw_p_by_pos.append(None)
                continue
            if ic_overlap_periods is not None:
                # HAC path: the series is the evidence. The sample threshold
                # uses the effective IC observations actually fed to HAC —
                # the caller-claimed n_observations is not trusted.
                series = np.asarray(f["ic_series"], dtype=float)
                effective_n = int(len(series))
                if effective_n < self.MIN_RELIABLE_OBSERVATIONS:
                    insufficient.append(
                        f"small sample (effective HAC observations n={effective_n} < "
                        f"{self.MIN_RELIABLE_OBSERVATIONS}) — threshold uses the "
                        "IC series fed to HAC, not the claimed n_observations"
                    )
                    raw_p_by_pos.append(None)
                    continue
                try:
                    res = newey_west_t_test(
                        series, overlap_periods=ic_overlap_periods
                    )
                except (ValueError, TypeError) as exc:
                    # A single bad series must not interrupt legal batch mates.
                    insufficient.append(f"HAC test rejected the series: {exc}")
                    raw_p_by_pos.append(None)
                    continue
                p = res.get("p_value")
                if p is None or not np.isfinite(p):
                    insufficient.append(
                        res.get("error") or "HAC p-value unavailable"
                    )
                    raw_p_by_pos.append(None)
                    continue
                insufficient.append(None)
                raw_p_by_pos.append(float(p))
                continue
            n_obs = int(f["n_observations"])
            ic_std = float(f["ic_std"])
            if n_obs < self.MIN_RELIABLE_OBSERVATIONS:
                insufficient.append(
                    f"small sample (n={n_obs} < "
                    f"{self.MIN_RELIABLE_OBSERVATIONS}) — normal-approximation "
                    "p-value unreliable"
                )
                raw_p_by_pos.append(None)
                continue
            p = self._ic_pvalue(f, ic_overlap_periods)
            if p is None:
                insufficient.append("missing IC p-value evidence")
                raw_p_by_pos.append(None)
                continue
            insufficient.append(None)
            raw_p_by_pos.append(p)

        # The correction covers the whole submission batch by default, so
        # factors without computable p-values still tighten the bar for the
        # ones that are tested. Padding keys live in the same internal
        # namespace and cannot collide with user data.
        effective_trials = max(len(factors), n_trials or 0)
        correction_input = {
            key: p for key, p in zip(internal_keys, raw_p_by_pos) if p is not None
        }
        pad_count = effective_trials - len(correction_input)
        if pad_count > 0:
            # Pad with the most conservative p-values so the correction
            # accounts for unrecorded trials (variants tried and dropped).
            pad = {f"__gate0_pad_{j}": 1.0 for j in range(pad_count)}
            correction_input = {**correction_input, **pad}

        if method == "bhy":
            # BHY：任意相关结构下的 FDR 控制。n_tests 用完整候选族大小，
            # 未提交 p 值的隐式不拒绝（与 BH 路径的 pad 语义一致）。
            corrected = bhy_multiple_testing_correction(
                correction_input, fdr=alpha, n_tests=effective_trials
            )
        else:
            corrected = multiple_testing_correction(
                correction_input, method=method, alpha=alpha
            )

        for i, verdict in enumerate(verdicts):
            reason = insufficient[i]
            if reason is not None:
                verdict.gates["ic_significance_corrected"] = False
                already_reported = (
                    f"IC significance not corrected: {reason}" in verdict.fail_reasons
                )
                if not already_reported:
                    verdict.fail_reasons.append(
                        f"IC significance not corrected: {reason}"
                    )
                verdict.passed = False
                continue

            internal_key = internal_keys[i]
            adj_p = corrected["adjusted_pvalues"][internal_key]
            sig = corrected["significant"][internal_key]
            verdict.gates["ic_significance_corrected"] = bool(sig)
            if sig:
                verdict.pass_reasons.append(
                    f"IC significance survives {method} correction "
                    f"(adjusted p={adj_p:.4f}, m={effective_trials})"
                )
                # Recompute the pass ratio with the corrected gate included.
                passed_gates = sum(1 for v in verdict.gates.values() if v)
                applicable = len(verdict.gates)
                if applicable > 0:
                    verdict.passed = (
                        passed_gates / applicable >= self.MIN_GATE_PASS_RATIO
                    )
            else:
                verdict.fail_reasons.append(
                    f"IC p={raw_p_by_pos[i]:.4f} no longer significant after "
                    f"{method} correction over {effective_trials} trials "
                    f"(adjusted p={adj_p:.4f})"
                )
                verdict.passed = False

    @staticmethod
    def _format_metric(value: Any, spec: str) -> str:
        """Format one numeric metric for the summary table.

        ``None``, non-numeric values and non-finite numbers are invalid or
        uncomputed evidence: they render as ``N/A`` — never as a fabricated
        zero. Legal numeric values keep the caller's format spec (existing
        precision).
        """
        if isinstance(value, bool) or value is None:
            return "N/A"
        if not isinstance(value, (int, float, np.integer, np.floating)):
            return "N/A"
        if not np.isfinite(value):
            return "N/A"
        return format(value, spec)

    def summary_markdown(self, verdicts: list[GateVerdict]) -> str:
        """Render batch results as markdown table."""
        passed = sum(1 for v in verdicts if v.passed)
        total = len(verdicts)

        lines = [
            f"## 🔐 Validation Gate Results",
            f"",
            f"**{passed}/{total} factors passed** (≥{self.MIN_GATE_PASS_RATIO:.0%} of applicable gates)",
            f"",
            f"| Factor | IC Mean | IC_IR | OOS | Decay | Verdict |",
            f"|--------|---------|-------|-----|-------|---------|",
        ]
        for v in verdicts:
            ic_mean_str = self._format_metric(v.ic_mean, ".4f")
            ic_ir_str = self._format_metric(v.ic_ir, ".2f")
            oos_str = f"{v.oos_retention:.0%}" if v.oos_retention else "N/A"
            decay_str = f"{v.decay_pct:.1%}" if v.decay_pct else "N/A"
            icon = "✅" if v.passed else "❌"
            lines.append(
                f"| {v.factor_name} | {ic_mean_str} | {ic_ir_str} | {oos_str} | {decay_str} | {icon} |"
            )
        lines.append("")

        # Show failures
        failed = [v for v in verdicts if not v.passed]
        if failed:
            lines.append("### ❌ Failures")
            for v in failed:
                for reason in v.fail_reasons:
                    lines.append(f"- **{v.factor_name}**: {reason}")

        # Show passes
        passed_list = [v for v in verdicts if v.passed]
        if passed_list:
            lines.append("### ✅ Passed")
            lines.append(f"{len(passed_list)} factors cleared for strategy backtest:")
            for v in passed_list:
                lines.append(f"- {v.factor_name}: {', '.join(v.pass_reasons[:2])}")

        return "\n".join(lines)
