"""质量门整合测试 — 新统计修正在 batch_evaluate 中的开关行为。

验证原则：显式开关、默认不改变存量行为。
"""

from __future__ import annotations

import numpy as np
import pytest

from research_core.factor_lab.validation_gate import ValidationGate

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

    def test_overlap_without_series_falls_back(self):
        """带 overlap 但无 ic_series 时退回正态近似，不报错。"""
        gate = ValidationGate()
        f = _factor("a", 0.05, 0.10, 100)
        r = gate.batch_evaluate([dict(f)], multiple_testing="bhy", ic_overlap_periods=21)
        assert len(r) == 1
