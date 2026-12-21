"""质量门整合测试 — 新统计修正在 batch_evaluate 中的开关行为。

验证原则：显式开关、默认不改变存量行为。
"""

from __future__ import annotations

import numpy as np
import pytest

from research_core.factor_lab.validation_gate import (
    ValidationGate,
    _ic_two_sided_pvalue,
)

RNG = np.random.default_rng(20261217)


def _factor(name, ic_mean, ic_std, n, **extra):
    d = {
        "name": name,
        "ic_mean": ic_mean,
        "ic_std": ic_std,
        "n_observations": n,
        "ic_ir": abs(ic_mean) / ic_std if ic_std > 0 else 0,
    }
    d.update(extra)
    return d


class TestBatchEvaluateNewOptions:
    def test_default_behavior_unchanged(self):
        """不传新参数时，结果与旧路径一致。"""
        gate = ValidationGate()
        factors = [_factor("a", 0.05, 0.10, 100), _factor("b", 0.01, 0.20, 100)]
        r_old = gate.batch_evaluate(
            [dict(f) for f in factors], multiple_testing="fdr_bh"
        )
        r_new = gate.batch_evaluate(
            [dict(f) for f in factors], multiple_testing="fdr_bh",
            ic_overlap_periods=None,
        )
        assert [v.passed for v in r_old] == [v.passed for v in r_new]

    def test_bhy_method_accepted(self):
        """bhy 方法可被接受并给出修正结论。"""
        gate = ValidationGate()
        factors = [
            _factor("strong", 0.10, 0.05, 200),
            _factor("weak", 0.01, 0.30, 200),
        ]
        results = gate.batch_evaluate(
            [dict(f) for f in factors], multiple_testing="bhy"
        )
        assert len(results) == 2
        assert all("ic_significance_corrected" in v.gates for v in results)

    def test_bhy_more_conservative_than_bh(self):
        """同批因子，BHY 的调整 p 值不低于 BH（更保守）。"""
        gate = ValidationGate()
        factors = [_factor(f"f{i}", 0.05, 0.15, 100) for i in range(5)]
        bh = gate.batch_evaluate([dict(f) for f in factors], multiple_testing="fdr_bh")
        bhy = gate.batch_evaluate([dict(f) for f in factors], multiple_testing="bhy")
        # BHY 至少不会比 BH 更宽松
        assert sum(v.passed for v in bhy) <= sum(v.passed for v in bh)

    def test_overlap_periods_changes_pvalue(self):
        """ic_overlap_periods 设置后，带 ic_series 的记录走 Newey-West。"""
        gate = ValidationGate()
        ic_series = np.convolve(
            RNG.normal(0, 0.01, 300 + 21), np.ones(21), mode="valid"
        ) * 2.0
        f = _factor(
            "monthly", float(np.mean(ic_series)), float(np.std(ic_series, ddof=1)),
            len(ic_series), ic_series=ic_series,
        )
        r_plain = gate.batch_evaluate(
            [dict(f)], multiple_testing="fdr_bh", ic_overlap_periods=None
        )[0]
        r_nw = gate.batch_evaluate(
            [dict(f)], multiple_testing="fdr_bh", ic_overlap_periods=21
        )[0]
        # 重叠修正后 p 值应更保守（不更显著）
        assert r_nw.gates["ic_significance_corrected"] is False or (
            r_plain.gates["ic_significance_corrected"] is False
        )

    def test_invalid_method_rejected(self):
        gate = ValidationGate()
        with pytest.raises(ValueError):
            gate.batch_evaluate([_factor("a", 0.05, 0.1, 50)], multiple_testing="holm")

    def test_overlap_without_series_fails_not_fallback(self):
        """带 overlap 但无 ic_series：因缺证不能通过，仍计入家族。

        修前该场景退回基于汇总值的正态近似 p（把未经修正的结果标作
        已修正）；修后必须显式缺证失败，且家族分母仍覆盖该记录。
        """
        gate = ValidationGate()
        f = _factor("a", 0.05, 0.10, 100)
        r = gate.batch_evaluate([dict(f)], multiple_testing="bhy", ic_overlap_periods=21)
        assert len(r) == 1
        assert r[0].passed is False
        assert r[0].gates["ic_significance_corrected"] is False
        assert any("no ic_series" in reason for reason in r[0].fail_reasons)

    def test_overlap_without_series_stays_in_family(self):
        """缺证记录仍计入家族：合法同伴的校正分母不被缩小。"""
        gate = ValidationGate()
        ic_series = np.convolve(
            RNG.normal(0, 0.01, 300 + 21), np.ones(21), mode="valid"
        ) * 2.0 + 0.1  # 强信号：HAC 后仍显著
        legal = _factor(
            "legal", float(np.mean(ic_series)), float(np.std(ic_series, ddof=1)),
            len(ic_series), ic_series=ic_series,
        )
        no_series = _factor("no_series", 0.05, 0.10, 100)
        verdicts = gate.batch_evaluate(
            [dict(legal), dict(no_series)],
            multiple_testing="bhy", ic_overlap_periods=21,
        )
        by_name = {v.factor_name: v for v in verdicts}
        assert by_name["no_series"].passed is False
        # 合法记录的校正分母 m=2（缺证记录未被剔除）
        assert by_name["legal"].passed is True
        assert any("m=2" in r for r in by_name["legal"].pass_reasons)

    def test_bad_series_does_not_interrupt_legal_mates(self):
        """单条坏序列（含缺失/非一维）不中断同批合法记录。"""
        gate = ValidationGate()
        ic_series = np.convolve(
            RNG.normal(0, 0.01, 300 + 21), np.ones(21), mode="valid"
        ) * 2.0 + 0.1  # 强信号：HAC 后仍显著
        legal = _factor(
            "legal", float(np.mean(ic_series)), float(np.std(ic_series, ddof=1)),
            len(ic_series), ic_series=ic_series,
        )
        with_nan = _factor(
            "with_nan", 0.05, 0.10, 100,
            ic_series=np.array([0.01] * 50 + [np.nan] + [0.01] * 50),
        )
        verdicts = gate.batch_evaluate(
            [dict(legal), dict(with_nan)],
            multiple_testing="bhy", ic_overlap_periods=21,
        )
        by_name = {v.factor_name: v for v in verdicts}
        assert by_name["with_nan"].passed is False
        assert any("non-finite" in r for r in by_name["with_nan"].fail_reasons)
        assert by_name["legal"].passed is True
        assert by_name["legal"].gates["ic_significance_corrected"] is True

    def test_sample_threshold_uses_effective_hac_observations(self):
        """样本门槛以用于 HAC 的有效 IC 观测为准，不信任外部 n_observations。"""
        gate = ValidationGate()
        # 声称 n=252，但序列只有 3 个有效观测
        f = _factor(
            "tiny", 0.1, 0.05, 252, ic_ir=2.0,
            ic_series=np.array([0.1, 0.101, 0.099]),
        )
        r = gate.batch_evaluate([dict(f)], multiple_testing="bhy", ic_overlap_periods=21)
        assert r[0].passed is False
        assert r[0].gates["ic_significance_corrected"] is False
        assert any(
            "effective HAC observations n=3" in reason
            for reason in r[0].fail_reasons
        )

    def test_hac_pvalue_actually_feeds_bhy(self):
        """用有效序列证明 HAC 的 p 确实送入 BHY，而非仅检查返回对象存在。"""
        gate = ValidationGate()
        rng = np.random.default_rng(20261220)
        ic_series = np.convolve(
            rng.normal(0, 0.01, 252 + 21), np.ones(21), mode="valid"
        ) * 2.0
        f = _factor(
            "monthly", float(np.mean(ic_series)), float(np.std(ic_series, ddof=1)),
            len(ic_series), ic_series=ic_series,
        )
        verdict = gate.batch_evaluate(
            [dict(f)], multiple_testing="bhy", ic_overlap_periods=21
        )[0]

        # 直接对该记录跑 HAC，把 HAC p 送入 BHY（m=1, c(1)=1 → 调整 p = 原 p）
        from research_core.factor_lab.statistical_corrections import (
            bhy_multiple_testing_correction,
            newey_west_t_test,
        )
        hac = newey_west_t_test(ic_series, overlap_periods=21)
        bhy = bhy_multiple_testing_correction({"k": hac["p_value"]})
        assert verdict.gates["ic_significance_corrected"] == bhy["significant"]["k"]
        # 调整 p 与 HAC p 在展示精度内一致（m=1 时 BHY 不改变 p）
        joined = " | ".join(
            verdict.pass_reasons + verdict.fail_reasons
        )
        assert f"adjusted p={hac['p_value']:.4f}" in joined

    def test_hac_path_vs_legacy_default_path(self):
        """验收对照：汇总值 mean=.1, std=.05, ir=2, n=252，分别给无序列、
        仅 [.1,.101,.099]、合格序列，与旧默认路径（不传 overlap）对照。"""
        gate = ValidationGate()
        rng = np.random.default_rng(7)
        z = rng.normal(size=252)
        qualified = 0.1 + 0.05 * (z - z.mean()) / z.std(ddof=1)

        def _rec(**kw):
            base = {
                "name": kw.pop("name", "f"),
                "ic_mean": 0.1, "ic_std": 0.05, "ic_ir": 2.0,
                "n_observations": 252,
            }
            base.update(kw)
            return base

        # (1) 无序列 + overlap → 缺证失败（旧默认路径下通过）
        r_old = gate.batch_evaluate([_rec()], multiple_testing="bhy")[0]
        r_hac = gate.batch_evaluate(
            [_rec()], multiple_testing="bhy", ic_overlap_periods=21
        )[0]
        assert r_old.passed is True          # 旧默认路径：正态近似，通过
        assert r_hac.passed is False         # HAC 路径：缺证，不能通过

        # (2) 仅 3 观测序列 → 有效样本门槛失败
        r_short = gate.batch_evaluate(
            [_rec(ic_series=np.array([0.1, 0.101, 0.099]))],
            multiple_testing="bhy", ic_overlap_periods=21,
        )[0]
        assert r_short.passed is False
        assert any("effective HAC observations n=3" in r for r in r_short.fail_reasons)

        # (3) 合格序列 → HAC p 计算，修正门生效
        r_ok = gate.batch_evaluate(
            [_rec(ic_series=qualified)],
            multiple_testing="bhy", ic_overlap_periods=21,
        )[0]
        assert "ic_significance_corrected" in r_ok.gates
        # 与旧默认路径对照：HAC 修正后不比正态近似更显著
        from research_core.factor_lab.statistical_corrections import newey_west_t_test
        hac_p = newey_west_t_test(qualified, overlap_periods=21)["p_value"]
        normal_p = _ic_two_sided_pvalue(0.1, 0.05, 252)
        assert hac_p >= normal_p

    def test_invalid_overlap_periods_rejected(self):
        """非法持有期参数组合被明确拒绝。"""
        gate = ValidationGate()
        for bad in (0, -5, 2.5, "21", True):
            with pytest.raises(ValueError):
                gate.batch_evaluate(
                    [_factor("a", 0.05, 0.1, 50)],
                    multiple_testing="bhy", ic_overlap_periods=bad,
                )


class TestOverlapOnlyCombination:
    def test_overlap_only_rejected_not_silent_legacy(self):
        """只传 ic_overlap_periods 而不启用 multiple_testing：明确拒绝，
        不静默走旧评分。"""
        gate = ValidationGate()
        with pytest.raises(ValueError, match="ic_overlap_periods requires"):
            gate.batch_evaluate(
                [_factor("a", 0.05, 0.1, 50)], ic_overlap_periods=21
            )

    def test_overlap_with_correction_still_accepted(self):
        """对照：overlap + 修正方法组合仍被接受。"""
        gate = ValidationGate()
        ic_series = np.convolve(
            RNG.normal(0, 0.01, 300 + 21), np.ones(21), mode="valid"
        ) * 2.0
        f = _factor(
            "monthly", float(np.mean(ic_series)), float(np.std(ic_series, ddof=1)),
            len(ic_series), ic_series=ic_series,
        )
        verdicts = gate.batch_evaluate(
            [dict(f)], multiple_testing="bhy", ic_overlap_periods=21
        )
        assert len(verdicts) == 1
        assert "ic_significance_corrected" in verdicts[0].gates


class TestHacPathBaseScoringFields:
    """HAC 路径：基础评分字段缺失时只拒绝该条，保留试验分母。"""

    def _good_series(self, seed=20261221):
        rng = np.random.default_rng(seed)
        series = np.convolve(
            rng.normal(0, 0.01, 252 + 21), np.ones(21), mode="valid"
        ) * 2.0 + 0.1
        return series

    def _good_record(self, name="good", series=None):
        series = self._good_series() if series is None else series
        return {
            "name": name,
            "ic_mean": float(np.mean(series)),
            "ic_std": float(np.std(series, ddof=1)),
            "ic_ir": 2.0,
            "n_observations": len(series),
            "ic_series": series,
        }

    def test_missing_base_fields_rejects_record_without_fabricated_zero(self):
        gate = ValidationGate()
        bad = {"name": "no_base", "ic_series": self._good_series()}
        r = gate.batch_evaluate(
            [dict(bad)], multiple_testing="bhy", ic_overlap_periods=21
        )
        assert r[0].passed is False
        # 不虚构 0 分：verdict 不携带伪造的 ic_mean=0
        assert r[0].ic_mean is None
        assert any(
            "base scoring fields missing" in reason for reason in r[0].fail_reasons
        )
        assert r[0].gates["ic_significance_corrected"] is False

    def test_missing_base_fields_keep_trial_denominator(self):
        """坏记录仍在分母：合法同伴的校正 m 不缩小。"""
        gate = ValidationGate()
        good = self._good_record("good")
        bad = {"name": "no_base", "ic_series": self._good_series(seed=99)}
        verdicts = gate.batch_evaluate(
            [dict(good), dict(bad)],
            multiple_testing="bhy", ic_overlap_periods=21,
        )
        by_name = {v.factor_name: v for v in verdicts}
        assert by_name["no_base"].passed is False
        assert by_name["good"].passed is True
        # 分母 m=2：缺基础字段的记录未被剔除出家族
        assert any("m=2" in r for r in by_name["good"].pass_reasons)

    def test_order_invariance_good_bad_both_orders(self):
        """好坏记录交换顺序（好在前/坏在前）均能正确返回，结果与顺序无关。"""
        gate = ValidationGate()
        good = self._good_record("good")
        bad = {"name": "no_base", "ic_series": self._good_series(seed=99)}

        r_good_first = gate.batch_evaluate(
            [dict(good), dict(bad)],
            multiple_testing="bhy", ic_overlap_periods=21,
        )
        r_bad_first = gate.batch_evaluate(
            [dict(bad), dict(good)],
            multiple_testing="bhy", ic_overlap_periods=21,
        )
        by_name_gf = {v.factor_name: v for v in r_good_first}
        by_name_bf = {v.factor_name: v for v in r_bad_first}
        assert by_name_gf["good"].passed == by_name_bf["good"].passed is True
        assert by_name_gf["no_base"].passed == by_name_bf["no_base"].passed is False
        # 顺序不影响好记录的校正结论与理由
        assert (
            by_name_gf["good"].gates["ic_significance_corrected"]
            == by_name_bf["good"].gates["ic_significance_corrected"]
        )
        assert (
            by_name_gf["good"].pass_reasons == by_name_bf["good"].pass_reasons
        )

    def test_nonfinite_base_fields_rejected(self):
        """ic_mean=NaN / ic_ir=None 同样只拒绝该条。"""
        gate = ValidationGate()
        rec = self._good_record("bad_mean")
        rec["ic_mean"] = float("nan")
        r = gate.batch_evaluate(
            [dict(rec)], multiple_testing="bhy", ic_overlap_periods=21
        )
        assert r[0].passed is False
        assert any(
            "base scoring fields missing" in reason for reason in r[0].fail_reasons
        )
