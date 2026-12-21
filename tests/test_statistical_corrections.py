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
        """(b) 真正独立的 HAC 协方差断言：仅截距回归、相同带宽/核、关闭
        库自身小样本修正，再对项目额外尺度和自由度分别验证。

        注：项目的额外有限样本尺度 n/(n-L-1) 与 HAR 自由度不是
        statsmodels 默认值（statsmodels use_correction=False 时两者皆无），
        故分别单独验证。
        """
        x = RNG.normal(0.03, 0.10, size=300)
        n, L = len(x), 5
        res = newey_west_t_test(x, lags=L)

        # 独立参考：仅截距回归的 Newey-West 夹心协方差，
        # (1/n) 归一化自协方差 + Bartlett 权重（测试内独立实现）。
        u = x - x.mean()
        S = np.dot(u, u) / n
        for j in range(1, L + 1):
            S += 2 * (1 - j / (L + 1)) * np.dot(u[j:], u[:-j]) / n
        v_ref = S / n  # (X'X)^{-1} S (X'X)^{-1}，X'X = n

        # statsmodels 对账（可用时）：同带宽、同 Bartlett 核、
        # use_correction=False 关闭库自身小样本修正。
        try:
            import statsmodels.api as sm_api
        except ImportError:
            sm_api = None
        if sm_api is not None:
            fit = sm_api.OLS(x, np.ones((n, 1))).fit(
                cov_type="HAC",
                cov_kwds={"maxlags": L, "use_correction": False},
            )
            assert float(fit.bse[0]) == pytest.approx(np.sqrt(v_ref), rel=1e-10)

        # 项目的额外尺度 n/(n-L-1)（不是 statsmodels 默认）单独验证
        scale = n / (n - L - 1)
        assert res["se"] == pytest.approx(np.sqrt(v_ref * scale), rel=1e-10)

        # 项目的 HAR 自由度（不是 statsmodels 默认的正态）单独验证
        from scipy import stats as sstats
        from research_core.factor_lab.statistical_corrections import _har_dof
        dof = _har_dof(n, L, None)
        t_ref = x.mean() / np.sqrt(v_ref * scale)
        p_ref = 2.0 * sstats.t.sf(abs(t_ref), df=dof)
        assert res["p_value"] == pytest.approx(p_ref, rel=1e-9)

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
        """(c) 含非有限值的序列按缺失日期契约拒绝，不压缩后冒称原日历。"""
        res = newey_west_t_test(np.array([np.nan] * 50))
        assert np.isnan(res["t_stat"])
        assert res["significant"] is False
        assert "非有限值" in res["error"]
        # 部分缺失同样拒绝：不静默压缩缺失期
        mixed = np.array([0.1] * 30 + [np.nan] + [0.1] * 30)
        res2 = newey_west_t_test(mixed)
        assert "非有限值" in res2["error"]

    def test_constant_series(self):
        """(c) 完全常量序列（含浮点伪变异）标准误为 0，返回退化说明。"""
        for vals in (np.ones(100), [.1] * 100, [1.0] * 100):
            res = newey_west_t_test(vals)
            assert "退化" in res["error"]
            assert res["significant"] is False

    def test_scale_invariance_no_absolute_threshold(self):
        """(c) 非常量序列及其正数倍同判：不用固定绝对阈值误伤不同量纲。"""
        base = RNG.normal(0.02, 0.1, size=200)
        for factor in (1e-9, 1e6):
            scaled = base * factor
            r0 = newey_west_t_test(base)
            r1 = newey_west_t_test(scaled)
            assert r0["significant"] == r1["significant"]
            assert r1["t_stat"] == pytest.approx(r0["t_stat"], rel=1e-9)
            assert r1["p_value"] == pytest.approx(r0["p_value"], rel=1e-9)

    def test_pvalue_full_precision_not_rounded(self):
        """(c) p 值保留浮点全精度：内部用于 BHY，舍入仅限展示层。"""
        x = RNG.normal(0.03, 0.10, size=300)
        res = newey_west_t_test(x, lags=5)
        # 与 8 位舍入值不同 → 返回的不是舍入后的展示值
        assert res["p_value"] != round(res["p_value"], 8)
        # 与独立重算的全精度 p 值一致
        from scipy import stats as sstats
        from research_core.factor_lab.statistical_corrections import _har_dof
        dof = _har_dof(len(x), 5, None)
        p_ref = 2.0 * sstats.t.sf(abs(res["t_stat"]), df=dof)
        assert res["p_value"] == pytest.approx(p_ref, rel=1e-9)

    def test_significance_threshold_both_sides(self):
        """(c) 阈值两侧判定：p 恰在 0.05 两侧时 significant 严格翻转。"""
        # BHY 单检验（m=1, c(1)=1）下调整 p = 原 p，直接测边界
        below = bhy_multiple_testing_correction({"a": 0.05 - 1e-9})
        above = bhy_multiple_testing_correction({"a": 0.05 + 1e-9})
        assert below["significant"]["a"] is True
        assert above["significant"]["a"] is False
        # HAC 路径：significant 与 p < 0.05 严格一致（含近阈值样本）
        for seed in range(30):
            rng = np.random.default_rng(seed)
            series = rng.normal(0.005, 0.1, size=120)
            res = newey_west_t_test(series)
            assert res["significant"] == (res["p_value"] < 0.05)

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

    def test_rejects_out_of_range_and_non_finite_pvalues(self):
        """(c) 拒绝 [0,1] 之外的 p 值及非有限值，不产生显著判定。"""
        for bad in (-0.1, 1.5, float("nan"), float("inf"), float("-inf")):
            with pytest.raises(ValueError):
                bhy_multiple_testing_correction({"bad": bad}, n_tests=10)
        # 修前 {"bad": -.1}, n_tests=10 返回负的调整 p 且判显著
        with pytest.raises(ValueError):
            bhy_multiple_testing_correction({"bad": -0.1}, n_tests=10)

    def test_n_tests_must_be_valid_family_size(self):
        """(c) n_tests 必须为正整数家族大小。"""
        for bad in (0, -5, 2.5, float("nan"), "10", True):
            with pytest.raises(ValueError):
                bhy_multiple_testing_correction({"a": 0.02}, n_tests=bad)

    def test_family_size_vs_submitted_accounting(self):
        """(a) 区分总试验数与实际提交数。"""
        res = bhy_multiple_testing_correction({"a": 0.02}, n_tests=10)
        assert res["n_total"] == 10          # 总家族
        assert res["n_submitted"] == 1       # 实际提交
        # 未提交的候选隐式不拒绝：调整 p 按 m·c(m) 缩放
        c10 = float(np.sum(1.0 / np.arange(1, 11)))
        assert res["adjusted_pvalues"]["a"] == pytest.approx(
            min(10 * c10 * 0.02, 1.0)
        )

    def test_empty_submission_with_declared_family_audit(self):
        """(c) 空提交但显式声明非空家族：返回审计结果，无显著判定。"""
        res = bhy_multiple_testing_correction({}, n_tests=10)
        assert res["n_total"] == 10
        assert res["n_submitted"] == 0
        assert res["adjusted_pvalues"] == {}
        assert res["significant"] == {}
        assert res["n_significant"] == 0
        assert "audit_note" in res

    def test_independent_by_reference_including_padded_family(self):
        """(a) 正常值用独立 BY 参考对照，包括补齐 1 的完整家族。"""
        def by_reference(pvals, m, fdr=0.05):
            """独立实现的 BY 调整 p 值（后缀最小值单调化）。"""
            names = list(pvals)
            p = np.array([pvals[k] for k in names])
            c_m = float(np.sum(1.0 / np.arange(1, m + 1)))
            order = np.argsort(p)
            adj_sorted = np.minimum((m * c_m / np.arange(1, len(p) + 1)) * p[order], 1.0)
            for i in range(len(p) - 2, -1, -1):
                adj_sorted[i] = min(adj_sorted[i], adj_sorted[i + 1])
            adj = np.ones(len(p))
            adj[order] = adj_sorted
            return {k: float(a) for k, a in zip(names, adj)}

        # 普通家族
        pvals = {"f1": 0.001, "f2": 0.008, "f3": 0.02, "f4": 0.04, "f5": 0.30}
        res = bhy_multiple_testing_correction(dict(pvals))
        ref = by_reference(pvals, m=len(pvals))
        for k in pvals:
            assert res["adjusted_pvalues"][k] == pytest.approx(ref[k], rel=1e-12)

        # 补齐 1 的完整家族：5 个真实 p + 5 个 p=1.0 凑满 m=10
        padded = {**pvals, **{f"pad{i}": 1.0 for i in range(5)}}
        res_pad = bhy_multiple_testing_correction(dict(padded), n_tests=10)
        ref_pad = by_reference(padded, m=10)
        for k in padded:
            assert res_pad["adjusted_pvalues"][k] == pytest.approx(
                ref_pad[k], rel=1e-12
            )
        assert res_pad["n_total"] == 10
        assert res_pad["n_submitted"] == 10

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
        """构造 Stambaugh 场景（已前移标签约定）：y[t] 为在 t 期观察 x[t]
        后实现的下一期收益，其创新项与回归元创新 v[t]=x[t+1]-φ·x[t] 相关。"""
        rng = np.random.default_rng(seed)
        x = np.zeros(n)
        for t in range(1, n):
            x[t] = phi * x[t - 1] + rng.normal(0, 0.05)
        v = x[1:] - phi * x[:-1]          # 期间 t 的回归元创新（t=0..n-2）
        e = rng.normal(0, 0.01, n - 1)
        u = rho * v / max(v.std(), 1e-12) * 0.01 + np.sqrt(1 - rho**2) * e
        y = np.zeros(n)
        y[:-1] = beta * x[:-1] + u        # y[t] = β·x_t + u_t（t=0..n-2）
        return y, x

    def test_spec_pairing_case_next_period_innovation(self):
        """(a) 规格案例：预测误差与下一期创新来自同一项 → ρ̂≈1。

        固定种子 42，1501 个正态创新，x[0]=0; x[t]=.95·x[t-1]+e[t]，
        输入 x[:-1], y=e[1:]（已前移标签）。错位版本 rho_hat=.080441。
        """
        rng = np.random.default_rng(42)
        e = rng.normal(size=1501)
        x = np.zeros(1501)
        for t in range(1, 1501):
            x[t] = 0.95 * x[t - 1] + e[t]
        res = stambaugh_flag(e[1:], x[:-1])
        assert res["rho_hat"] == pytest.approx(1.0, abs=0.01)
        assert res["rho_hat"] != pytest.approx(0.080441, abs=0.01)
        assert res["persistent"] is True

    def test_independent_reference_matrix(self):
        """(a) 用独立参考矩阵验证系数和创新相关，不以 persistent=True
        或"校正前后不同"代替数值对账。"""
        y, x = self._make_persistent_predictor(n=400, phi=0.9, rho=-0.6, seed=23)
        res = stambaugh_flag(y, x)

        # 独立复算：AR(1)、创新代理、同区间 OLS、增广回归、ρ̂
        n = len(x)
        dx, dx_lag = x[1:], x[:-1]
        phi = float(np.dot(dx - dx.mean(), dx_lag - dx_lag.mean()) /
                    np.dot(dx_lag - dx_lag.mean(), dx_lag - dx_lag.mean()))
        phi_c = phi + (1 + 3 * phi) / n + 3 * (1 + 3 * phi) / n**2
        theta_c = dx.mean() - phi_c * dx_lag.mean()
        v_c = dx - theta_c - phi_c * dx_lag
        # 同一有效区间（t=0..n-2）的 OLS
        X_eff = np.column_stack([np.ones(n - 1), x[:-1]])
        beta_ols_ref = float(np.linalg.lstsq(X_eff, y[:-1], rcond=None)[0][1])
        # 增广回归：y[:-1] 与 x[:-1]、v_c 配对
        X_aug = np.column_stack([np.ones(n - 1), x[:-1], v_c])
        beta_c_ref = float(np.linalg.lstsq(X_aug, y[:-1], rcond=None)[0][1])
        # 创新相关：同区间预测误差 vs 回归元创新
        e_y = y[:-1] - X_eff @ np.linalg.lstsq(X_eff, y[:-1], rcond=None)[0]
        rho_ref = float(np.corrcoef(e_y, v_c)[0, 1])

        assert res["beta_ols"] == pytest.approx(beta_ols_ref, rel=1e-7)
        assert res["beta_corrected"] == pytest.approx(beta_c_ref, rel=1e-7)
        assert res["rho_hat"] == pytest.approx(rho_ref, rel=1e-6)
        assert res["stambaugh_bias_estimate"] == pytest.approx(
            beta_ols_ref - beta_c_ref, rel=1e-6
        )

    def test_same_window_ols_not_resample_bias(self):
        """(a) OLS 与降偏斜率按同一有效区间报告，不含换样本效应。"""
        y, x = self._make_persistent_predictor(n=400, phi=0.9, rho=-0.8, seed=31)
        res = stambaugh_flag(y, x)
        # 全样本 OLS 与有效区间 OLS 不同（换样本效应），beta_ols 用后者
        assert res["beta_ols_full"] != pytest.approx(res["beta_ols"], rel=1e-6)
        # stambaugh_bias_estimate = 同区间 OLS − 降偏，逐字可对账
        assert res["stambaugh_bias_estimate"] == pytest.approx(
            res["beta_ols"] - res["beta_corrected"], rel=1e-7
        )

    def test_independent_innovations_not_flagged(self):
        """(a) 独立创新：ρ̂≈0，偏误通道≈0，不因换样本产生伪偏误。"""
        rng = np.random.default_rng(11)
        x = np.zeros(400)
        for t in range(1, 400):
            x[t] = 0.3 * x[t - 1] + rng.normal(0, 0.05)
        y = rng.normal(0, 0.01, 400)
        res = stambaugh_flag(y, x)
        assert abs(res["rho_hat"]) < 0.15
        assert abs(res["stambaugh_bias_estimate"]) < 1e-3
        assert res["persistent"] is False

    def test_constant_predictor_degenerate(self):
        """(c) 常量预测量：退化回归不输出可解释的降偏斜率。"""
        rng = np.random.default_rng(5)
        y = rng.normal(0, 0.01, 200)
        res = stambaugh_flag(y, np.ones(200))
        assert np.isnan(res["beta_corrected"])
        assert np.isnan(res["stambaugh_bias_estimate"])
        assert np.isnan(res["beta_ols"])
        assert "退化" in res["warning"]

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


class TestAdfCompatibleCall:
    """ADF 兼容调用：adfuller 无 result_object 参数，旧写法必然 TypeError
    被静默吞掉退回 NaN。修后用 autolag=None 的兼容调用，并在安装了
    statsmodels 的环境中与直接调用对账（数值一致）。"""

    def test_adf_pvalue_matches_direct_call(self):
        pytest.importorskip("statsmodels")
        from statsmodels.tsa.stattools import adfuller

        from research_core.factor_lab.statistical_corrections import stambaugh_flag

        rng = np.random.default_rng(42)
        x = rng.normal(0, 1, 300)
        y = 0.02 * x + rng.normal(0, 1, 300)

        res = stambaugh_flag(y, x)
        direct_p = float(adfuller(x, maxlag=1, regression="c", autolag=None)[1])
        # stambaugh_flag 对 adf_pvalue 保留 6 位展示精度
        assert res["adf_pvalue"] == pytest.approx(round(direct_p, 6), abs=1e-12)
        # 兼容调用确实生效：不再是静默 NaN
        assert np.isfinite(res["adf_pvalue"])

    def test_adf_pvalue_finite_on_persistent_series(self):
        pytest.importorskip("statsmodels")
        rng = np.random.default_rng(42)
        e = rng.normal(0, 1, 1501)
        x = np.empty(1501)
        x[0] = 0.0
        for t in range(1, 1501):
            x[t] = 0.95 * x[t - 1] + e[t]
        y = np.r_[0.0, 0.02 * x[1:] + rng.normal(0, 1, 1500)]
        from research_core.factor_lab.statistical_corrections import stambaugh_flag

        res = stambaugh_flag(y, x)
        assert np.isfinite(res["adf_pvalue"])
        # 与直接调用对账（同一序列、同一参数）
        from statsmodels.tsa.stattools import adfuller

        direct_p = float(adfuller(x, maxlag=1, regression="c", autolag=None)[1])
        assert res["adf_pvalue"] == pytest.approx(round(direct_p, 6), abs=1e-12)
