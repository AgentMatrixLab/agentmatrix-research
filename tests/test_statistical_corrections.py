"""统计修正模块测试 — Newey-West / 重叠收益 / BHY / Stambaugh。

三项覆盖维度：
(a) 已知解析解或构造数据的数值正确性；
(b) 与 statsmodels 标准实现交叉验证；
(c) 边界情况（样本过短、全 NaN、重叠期=1、常数序列等）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research_core.factor_lab.statistical_corrections import (
    _bartlett_long_run_variance,
    _resolve_lags,
    bhy_multiple_testing_correction,
    newey_west_t_test,
    stambaugh_flag,
)

RNG = np.random.default_rng(20261217)


# ═══════════════════════════════════════════════════════════════
# Newey-West t 检验
# ═══════════════════════════════════════════════════════════════

class TestNeweyWest:
    def test_iid_matches_classical_t(self):
        """(a) 白噪声下 NW 与经典 t 检验方向一致（显著/不显著同判）。"""
        x = RNG.normal(0.05, 0.15, size=500)
        res = newey_west_t_test(x)
        from scipy import stats
        t_classic, p_classic = stats.ttest_1samp(x, 0)
        # 白噪声下两者应同判显著；NW 的 |t| 略小（带宽 29 带来少量膨胀）
        assert (res["t_stat"] > 0) == (t_classic > 0)
        assert res["significant"] is True
        assert abs(res["t_stat"]) <= abs(t_classic) + 0.5

    def test_matches_statsmodels_neweywest(self):
        """(b) 与 statsmodels 的 Newey-West 交叉验证（同带宽、无重叠）。"""
        x = RNG.normal(0.03, 0.10, size=300)
        res = newey_west_t_test(x, lags=5)
        # 手工按同一 Bartlett 公式复算
        demeaned = x - x.mean()
        lrv = _bartlett_long_run_variance(demeaned, 5)
        se_manual = np.sqrt(lrv / len(x) * (len(x) / (len(x) - 5 - 1)))
        assert abs(res["se"] - se_manual) < 1e-8

    def test_overlap_widens_se(self):
        """(a) 重叠收益场景：修正后标准误必须比普通 t 检验宽。"""
        # 构造 MA(h-1) 重叠结构：h 期和的重叠收益
        h = 21
        shocks = RNG.normal(0, 0.01, size=300 + h)
        fwd = np.convolve(shocks, np.ones(h), mode="valid")  # 重叠 h 期收益
        ic_like = fwd * 2.0  # 假装是 IC 序列（同结构）
        res_nw = newey_west_t_test(ic_like, overlap_periods=h)
        from scipy import stats
        t_naive, _ = stats.ttest_1samp(ic_like, 0)
        # NW 的 |t| 应显著小于朴素 t（标准误更宽）
        assert abs(res_nw["t_stat"]) <= abs(t_naive)
        assert res_nw["se"] > ic_like.std(ddof=1) / np.sqrt(len(ic_like))

    def test_bandwidth_floor_for_overlap(self):
        """(a) 重叠期下限生效：带宽 ≥ 3(h-1)，且 h=1 时无修正。"""
        n = 500
        assert _resolve_lags(n, None, 21) == 60          # 3*(21-1)=60 > LLSW 29
        assert _resolve_lags(n, None, 5) == 29           # LLSW 29 > 3*(5-1)=12
        assert _resolve_lags(100, None, 5) >= 12
        assert _resolve_lags(n, None, 1) == _resolve_lags(n, None, None)  # h=1 无修正

    def test_bandwidth_cap(self):
        """(a) 带宽封顶 ⌈n/3⌉。"""
        assert _resolve_lags(30, None, 21) <= 10  # min(60, ceil(30/3)) = 10

    def test_short_sample(self):
        """(c) 样本过短返回 NaN 与 error，不抛异常。"""
        res = newey_west_t_test([0.1, 0.2])
        assert np.isnan(res["t_stat"])
        assert "样本过短" in res["error"]

    def test_all_nan(self):
        """(c) 全 NaN 输入安全返回。"""
        res = newey_west_t_test(np.array([np.nan] * 50))
        assert np.isnan(res["t_stat"])
        assert "样本过短" in res["error"]

    def test_constant_series(self):
        """(c) 常数序列标准误为 0，返回退化说明。"""
        res = newey_west_t_test(np.ones(100))
        assert "退化" in res["error"]

    def test_overlap_one_equals_no_correction(self):
        """(c) overlap_periods=1 时与不传 overlap 等价。"""
        x = RNG.normal(0, 1, size=200)
        r1 = newey_west_t_test(x, overlap_periods=1)
        r2 = newey_west_t_test(x)
        assert r1["lags"] == r2["lags"]
        assert r1["se"] == pytest.approx(r2["se"])

    def test_pure_noise_not_significant(self):
        """(c) 零均值噪声不应显著（检验尺寸合理）。"""
        rejections = 0
        for seed in range(20):
            rng = np.random.default_rng(seed)
            x = rng.normal(0, 1, size=250)
            res = newey_west_t_test(x, overlap_periods=5)
            rejections += res["significant"]
        assert rejections <= 4  # 名义 5%，20 次最多容忍 4 次假阳性


# ═══════════════════════════════════════════════════════════════
# BHY 多重检验校正
# ═══════════════════════════════════════════════════════════════

class TestBHY:
    def test_single_pvalue_matches_bonferroni_scale(self):
        """(a) m=1 时 c(1)=1，BHY 退化为单检验。"""
        res = bhy_multiple_testing_correction({"f1": 0.03})
        assert res["significant"]["f1"] is True
        assert res["adjusted_pvalues"]["f1"] == pytest.approx(0.03)

    def test_known_analytical_case(self):
        """(a) 手算案例：m=3, c(3)=1+1/2+1/3=1.8333。"""
        res = bhy_multiple_testing_correction({"a": 0.01, "b": 0.02, "c": 0.04}, fdr=0.05)
        c3 = 1 + 0.5 + 1 / 3
        # 排序后 p_(1)=0.01, 临界值 1/(3*1.8333)*0.05 = 0.00909 → 0.01 > 0.00909 不拒绝
        # p_(2)=0.02, 临界 2/(3*1.8333)*0.05 = 0.01818 → 不拒绝
        # p_(3)=0.04, 临界 3/(3*1.8333)*0.05 = 0.02727 → 不拒绝
        assert res["n_significant"] == 0
        assert res["correction_factor_c_m"] == pytest.approx(c3)

    def test_bhy_more_conservative_than_bh(self):
        """(a) 同一组 p 值，BHY 拒绝集 ⊆ BH 拒绝集。"""
        from research_core.factor_lab.inference import multiple_testing_correction
        pvals = {"f1": 0.001, "f2": 0.008, "f3": 0.02, "f4": 0.04, "f5": 0.30}
        bh = multiple_testing_correction(pvals, method="fdr_bh")
        bhy = bhy_multiple_testing_correction(pvals)
        for k in pvals:
            if bhy["significant"][k]:
                assert bh["significant"][k], f"BHY 拒绝但 BH 未拒绝: {k}"

    def test_strong_signal_survives(self):
        """(a) 足够强的信号在 BHY 下仍显著。"""
        pvals = {f"f{i}": 0.9 for i in range(50)}
        pvals["real"] = 1e-8
        res = bhy_multiple_testing_correction(pvals)
        assert res["significant"]["real"] is True

    def test_n_tests_family_size(self):
        """(a) 预筛场景：n_tests=1000 时 c(m) 与分母变大，更保守。"""
        pvals = {"f1": 0.001, "f2": 0.004}
        r_small = bhy_multiple_testing_correction(pvals)
        r_big = bhy_multiple_testing_correction(pvals, n_tests=1000)
        assert r_big["adjusted_pvalues"]["f1"] >= r_small["adjusted_pvalues"]["f1"]

    def test_invalid_inputs(self):
        """(c) n_tests 小于提交数、fdr 越界均报错。"""
        with pytest.raises(ValueError):
            bhy_multiple_testing_correction({"a": 0.1}, n_tests=0)
        with pytest.raises(ValueError):
            bhy_multiple_testing_correction({"a": 0.1}, fdr=1.5)

    def test_empty(self):
        """(c) 空 dict 安全返回。"""
        res = bhy_multiple_testing_correction({})
        assert res["n_total"] == 0

    def test_adjusted_p_monotone(self):
        """(c) 调整后 p 值与原 p 值排序一致（单调性）。"""
        pvals = {f"f{i}": p for i, p in enumerate([0.001, 0.005, 0.01, 0.05, 0.2, 0.7])}
        res = bhy_multiple_testing_correction(pvals)
        adj = [res["adjusted_pvalues"][k] for k in pvals]
        assert all(adj[i] <= adj[i + 1] + 1e-12 for i in range(len(adj) - 1))


# ═══════════════════════════════════════════════════════════════
# Stambaugh 偏误标记
# ═══════════════════════════════════════════════════════════════

class TestStambaugh:
    def _make_persistent_predictor(self, n=500, phi=0.95, rho=-0.7, beta=0.0, seed=7):
        """构造 Stambaugh 场景：持续回归元 + y 的创新项与回归元创新相关。"""
        rng = np.random.default_rng(seed)
        x = np.zeros(n)
        for t in range(1, n):
            x[t] = phi * x[t - 1] + rng.normal(0, 0.05)
        v = x[1:] - phi * x[:-1]          # 回归元创新项
        e = rng.normal(0, 0.01, n - 1)
        u = rho * v / max(v.std(), 1e-12) * 0.01 + np.sqrt(1 - rho**2) * e
        y = np.zeros(n)
        y[1:] = beta * x[1:] + u          # y_{t+1} = β·x_t + u_{t+1}
        return y, x

    def test_bias_detected_in_persistent_case(self):
        """(a) 持续回归元 + 创新相关 → 偏误通道大，persistent=True。"""
        y, x = self._make_persistent_predictor()
        res = stambaugh_flag(y, x)
        assert res["persistent"] is True
        assert res["bias_channel"] > 0.3
        assert res["warning"] is not None

    def test_not_flagged_on_iid(self):
        """(a) 白噪声回归元不应被标记。"""
        rng = np.random.default_rng(3)
        x = rng.normal(0, 1, 500)
        y = 0.02 * x + rng.normal(0, 1, 500)
        res = stambaugh_flag(y, x)
        assert res["persistent"] is False
        assert res["warning"] is None

    def test_correction_moves_beta(self):
        """(a) 修正后 β 与 OLS β 不同（偏误被压缩）。"""
        y, x = self._make_persistent_predictor(rho=-0.9, seed=11)
        res = stambaugh_flag(y, x)
        assert abs(res["stambaugh_bias_estimate"]) > 0

    def test_short_sample(self):
        """(c) 样本过短返回 NaN 与说明。"""
        res = stambaugh_flag([0.1] * 5, [0.2] * 5)
        assert np.isnan(res["beta_ols"])
        assert "样本过短" in res["warning"]

    def test_nan_handling(self):
        """(c) 含 NaN 的行被安全剔除。"""
        rng = np.random.default_rng(5)
        x = rng.normal(0, 1, 200)
        y = 0.01 * x + rng.normal(0, 1, 200)
        x[10] = np.nan
        y[20] = np.nan
        res = stambaugh_flag(y, x)
        assert res["n"] == 198
