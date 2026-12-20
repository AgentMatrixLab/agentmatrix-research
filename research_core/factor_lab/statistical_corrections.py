"""
统计修正模块 — 学习自开源工具 factrix（Apache 2.0）的四项统计硬货。

背景：月度/多日调仓的因子检验使用重叠前向收益（overlapping forward
returns），相邻观测共享同一段未来收益，序列自带 MA(h-1) 结构。若直接对
IC 序列做普通 t 检验，标准误被低估、p 值虚高，显著性被高估。本模块提供
四项修正，全部为自行实现（参考 factrix 的思路与公开学术文献，未复制其
代码；带宽规则与文献出处见各函数 docstring）：

1. newey_west_t_test — Newey-West (Bartlett 核) 自相关稳健标准误 + t 检验。
   适用：IC 序列存在自相关（趋势、状态切换）时，普通 t 检验高估证据。
2. overlap 参数 — 重叠前向收益修正：带宽下限 3(h-1)（Hansen-Hodrick
   MA(h-1) 一致性下限 + Bartlett 权重衰减补偿），月度再平衡 (h=21)、
   5 日调仓 (h=5) 等重叠场景必须传入 overlap_periods。
3. bhy_multiple_testing_correction — Benjamini-Hochberg-Yekutieli (2001)
   FDR 校正。与现有 fdr_bh（假设独立/PRDS）不同，BHY 的 c(m)=Σ1/i 因子
   在任意相关性下都控制错误发现率，适合批量因子筛选。
4. stambaugh_flag — Stambaugh (1999) 持续预测器偏误标记。预测回归
   y_{t+1} = α + β·x_t + e 中，当回归元 x 高度持续（AR(1) 系数 φ 大）且
   e 与 x 的创新项相关时，OLS β 有偏 E[β̂]-β ≈ (σ_ev/σ_v²)(1+3φ)/T。
   本函数按 factrix 的思路做 Amihud-Hurvich (2004) 增广回归偏误修正，
   并输出偏误通道 |ρ̂·φ̂| 与持久性标记。

用法（显式开关、默认不改变存量行为）：
    from research_core.factor_lab.statistical_corrections import (
        newey_west_t_test,
        bhy_multiple_testing_correction,
        stambaugh_flag,
    )

    # 月度调仓的 IC 序列（h=21 个交易日重叠）
    res = newey_west_t_test(ic_series, overlap_periods=21)

    # 批量因子筛选：任意相关结构下的 FDR 控制
    adj = bhy_multiple_testing_correction({"f1": 0.001, "f2": 0.04}, fdr=0.05)

    # 预测回归的 Stambaugh 偏误检查
    flag = stambaugh_flag(y, x)
"""

from __future__ import annotations

from typing import Any, Optional

import numpy as np
import pandas as pd

__all__ = [
    "newey_west_t_test",
    "bhy_multiple_testing_correction",
    "stambaugh_flag",
]


# ═══════════════════════════════════════════════════════════════
# 1 + 2. Newey-West 稳健标准误 + 重叠前向收益修正
# ═══════════════════════════════════════════════════════════════

def _har_bandwidth(n: int) -> int:
    """LLSW (2018) 标量 HAR 带宽：1.3·√T，向下取整。

    Newey-West (1994) 插入法在研究样本量下给出的 4-5 阶带宽会让
    Bartlett 长期方差明显向下偏；LLSW 推荐 1.3·√T。
    """
    return max(int(1.3 * np.sqrt(n)), 1)


def _resolve_lags(n: int, lags: Optional[int], overlap_periods: Optional[int]) -> int:
    """带宽解析：max(LLSW 带宽, 3(h-1))，封顶 ⌈n/3⌉ 与 n-1。

    重叠 h 期收益自带 MA(h-1) 结构，h-1 是 Hansen-Hodrick (1980) 一致性
    下限；但 Bartlett 权重 w_j = 1 - j/(L+1) 在 L = h-1 时把滞后 h-1 的
    自协方差压到约 1/h（近零），等于丢掉了要修正的那部分重叠协方差。
    取 3(h-1) 时 MA 带内平均权重约 0.83，重叠场景的检验尺寸才回到名义
    水平（factrix 的实测：T=240, h=21 时 10.1% → 6.0%）。
    """
    if n < 2:
        return 0
    base = _har_bandwidth(n) if lags is None else lags
    if overlap_periods is not None:
        base = max(base, 3 * (overlap_periods - 1))
    cap = max(int(np.ceil(n / 3)), 1)
    return max(0, min(base, cap, n - 1))


def _bartlett_long_run_variance(demeaned: np.ndarray, lags: int) -> float:
    """Bartlett 核长期方差：γ_0 + 2·Σ w_j·γ_j，w_j = 1 - j/(L+1)。"""
    n = len(demeaned)
    s = float(np.dot(demeaned, demeaned)) / n
    for j in range(1, lags + 1):
        gamma_j = float(np.dot(demeaned[j:], demeaned[:-j])) / n
        s += 2.0 * (1.0 - j / (lags + 1)) * gamma_j
    return s


def _har_dof(n: int, lags: int, overlap_periods: Optional[int]) -> float:
    """有效自由度：min(1.5·T/L - 1, T/h - 1)，退化时 T - 1。

    重叠数据的有效观测数远小于 T；固定-b (Kiefer-Vogelsang) 文献支持
    用带宽比例与重叠比例共同压缩自由度。
    """
    dof = float(n - 1)
    if lags > 0:
        dof = min(dof, 1.5 * n / lags - 1)
    if overlap_periods is not None and overlap_periods > 1:
        dof = min(dof, n / overlap_periods - 1)
    return max(dof, 1.0)


def newey_west_t_test(
    values: pd.Series | np.ndarray | list[float],
    *,
    lags: Optional[int] = None,
    overlap_periods: Optional[int] = None,
) -> dict[str, Any]:
    """Newey-West HAR t 检验（H0: 均值 = 0），支持重叠前向收益修正。

    输入契约（违反结构契约时抛 ValueError，证据问题时返回 error 说明）：
    - values 必须是一维数值序列，按时间顺序；
    - overlap_periods 必须为正整数持有期 h（0、负数、非整数均拒绝）；
    - 序列含非有限值（缺失日期/无效观测）时不做检验：本函数不压缩缺失期
      后仍按原交易日历报告滞后——请先把序列对齐到有效观测窗口（连续无
      缺失）再调用。滞后一律按"有效观测个数"计。

    Args:
        values: IC 序列（或其他待检验均值的时间序列），按时间顺序。
        lags: 显式 Bartlett 带宽；None 用 LLSW 规则。
        overlap_periods: 重叠期数 h。序列由 h 期前向收益重叠构造时必须传
            （月度调仓 h=21、5 日调仓 h=5、周调仓 h=5 个交易日等）；
            省略时对重叠序列的检验尺寸偏大 2-7 倍。

    Returns:
        dict: mean / se / t_stat / p_value / lags / n / dof /
        significant(0.05)。p_value 保留浮点全精度（舍入仅限展示层），
        供下游多重检验校正直接使用。样本过短 (n<3)、完全常量序列或标准误
        退化时返回 NaN 并带 error 说明，significant 恒为 False。
    """
    arr_raw = np.asarray(values)
    if arr_raw.ndim != 1:
        raise ValueError(
            f"values 必须是一维序列，得到 shape {arr_raw.shape}"
        )
    try:
        arr_raw = arr_raw.astype(float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"values 必须可转换为数值数组: {exc}") from exc

    if overlap_periods is not None:
        if (
            isinstance(overlap_periods, bool)
            or not isinstance(overlap_periods, (int, np.integer, float, np.floating))
            or not np.isfinite(overlap_periods)
            or float(overlap_periods) != int(overlap_periods)
            or int(overlap_periods) < 1
        ):
            raise ValueError(
                f"overlap_periods 必须为正整数持有期 h，得到 {overlap_periods!r}"
            )
        overlap_periods = int(overlap_periods)

    # 缺失日期契约：不压缩非有限值后冒称原交易日历的滞后。
    finite_mask = np.isfinite(arr_raw)
    if not finite_mask.all():
        n_bad = int((~finite_mask).sum())
        return {
            "mean": float("nan"), "se": float("nan"),
            "t_stat": float("nan"), "p_value": float("nan"),
            "lags": 0, "n": len(arr_raw), "significant": False,
            "error": (
                f"序列含 {n_bad} 个非有限值（缺失/无效观测）：HAC 检验不压缩"
                "缺失期后仍按原交易日历报告滞后——请先把序列对齐到有效观测"
                "窗口（连续无缺失）再检验"
            ),
        }

    arr = arr_raw
    n = len(arr)

    if n < 3:
        return {
            "mean": float("nan"), "se": float("nan"),
            "t_stat": float("nan"), "p_value": float("nan"),
            "lags": 0, "n": n, "significant": False,
            "error": f"样本过短 (n={n} < 3)，无法做 HAC 检验",
        }

    # 完全常量序列：极差恰为 0（对浮点均值舍入造成的伪变异免疫），
    # 按文档返回退化、不可判显著，绝不让浮点噪声制造显著性。
    if np.ptp(arr) == 0.0:
        return {
            "mean": float(arr[0]), "se": 0.0,
            "t_stat": float("nan"), "p_value": float("nan"),
            "lags": 0, "n": n, "significant": False,
            "error": "标准误退化为 0（完全常量序列）：不可判显著",
        }

    L = _resolve_lags(n, lags, overlap_periods)
    demeaned = arr - float(np.mean(arr))
    lrv = _bartlett_long_run_variance(demeaned, L)

    # 有限样本尺度 T/(T-L-1)：样本内去均值使每个 γ̂_j 带约 -γ_0/T 的偏，
    # 该尺度恰好抵消；不加则标准误偏小 5-15%。
    scale = n / max(n - L - 1, 1)
    se = float(np.sqrt(max(lrv / n, 0.0) * scale))

    if se <= 0 or not np.isfinite(se):
        return {
            "mean": float(np.mean(arr)), "se": se,
            "t_stat": float("nan"), "p_value": float("nan"),
            "lags": L, "n": n, "significant": False,
            "error": "标准误退化为 0（常数序列或方差为 0）",
        }

    t_stat = float(np.mean(arr)) / se
    dof = _har_dof(n, L, overlap_periods)
    # t 分布 p 值；自由度过大时退化为正态
    from scipy import stats as _stats
    if dof >= 1e6:
        p = 2.0 * _stats.norm.sf(abs(t_stat))
    else:
        p = 2.0 * _stats.t.sf(abs(t_stat), df=dof)

    return {
        # 数值结果保留浮点全精度，舍入仅限展示层。
        "mean": float(np.mean(arr)),
        "se": float(se),
        "t_stat": float(t_stat),
        # 浮点全精度 p 值：下游 BHY 校正直接消费。
        "p_value": float(p),
        "lags": L,
        "n": n,
        "dof": float(dof),
        "overlap_periods": overlap_periods,
        "significant": bool(p < 0.05),
    }


# ═══════════════════════════════════════════════════════════════
# 3. BHY 任意相关结构下的 FDR 多重检验校正
# ═══════════════════════════════════════════════════════════════

def bhy_multiple_testing_correction(
    pvalues: dict[str, float],
    *,
    fdr: float = 0.05,
    n_tests: Optional[int] = None,
) -> dict[str, Any]:
    """Benjamini-Yekutieli (2001) step-up FDR 校正（任意相关结构）。

    与现有 fdr_bh 的区别：BH 假设检验独立或 PRDS；因子族内常见相关
    （同行业、同风格），BH 会漏控 FDR。BHY 用 c(m) = Σ_{i=1..m} 1/i
    的保守因子，在任意相关结构下仍控制错误发现率。

    拒绝规则：排序后 p_(k) ≤ k/(m·c(m))·fdr 时，拒绝所有 k ≤ k_max。
    调整 p 值：p_adj_(k) = min_{j≥k} (m·c(m)/j)·p_(j)，截断到 1。

    输入校验：p 值必须为 [0,1] 内的有限数值，越界或非有限值直接拒绝
    （不产生任何显著判定）；n_tests 必须为正整数家族大小。

    Args:
        pvalues: {因子名: 原始 p 值}，须来自同一检验族（如全部是 IC p 值）。
        fdr: 目标错误发现率，默认 0.05。
        n_tests: 完整候选族大小。调用方若已预筛（如 1000 个候选只提交
            50 个 p 值），传 1000 让 m 反映真实族大小；未提交的候选隐式
            不拒绝。None 时 m = len(pvalues)。

    Returns:
        dict: method / n_total(声明家族大小 m) / n_submitted(实际提交数) /
        n_significant / fdr / correction_factor_c_m / adjusted_pvalues /
        significant。空提交但显式声明非空家族时返回审计结果（无任何显著
        判定）。
    """
    names = list(pvalues.keys())
    raw_list = []
    for k in names:
        try:
            fv = float(pvalues[k])
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"p 值必须为 [0,1] 内的有限数值，拒绝 {k!r}={pvalues[k]!r}"
            ) from exc
        if not np.isfinite(fv) or fv < 0.0 or fv > 1.0:
            raise ValueError(
                f"p 值必须为 [0,1] 内的有限值，拒绝 {k!r}={pvalues[k]!r}"
            )
        raw_list.append(fv)
    raw = np.array(raw_list, dtype=float)

    if n_tests is not None:
        if (
            isinstance(n_tests, bool)
            or not isinstance(n_tests, (int, np.integer, float, np.floating))
            or not np.isfinite(n_tests)
            or float(n_tests) != int(n_tests)
            or int(n_tests) < 1
        ):
            raise ValueError(f"n_tests 必须为正整数家族大小，得到 {n_tests!r}")
        m = int(n_tests)
    else:
        m = len(raw)
    if m < len(raw):
        raise ValueError(f"n_tests ({m}) 不能小于提交的 p 值个数 ({len(raw)})")
    if not (0 < fdr < 1):
        raise ValueError(f"fdr 必须在 (0,1) 内，得到 {fdr}")

    n = len(raw)
    c_m = float(np.sum(1.0 / np.arange(1, m + 1))) if m > 0 else 1.0

    if n == 0:
        result = {
            "method": "bhy", "n_total": m, "n_submitted": 0,
            "n_significant": 0, "fdr": fdr,
            "adjusted_pvalues": {}, "significant": {},
        }
        if m > 0:
            result["audit_note"] = (
                f"空提交但声明了大小为 {m} 的家族：未提交的候选隐式不拒绝，"
                "不构成任何显著判定"
            )
        return result

    order = np.argsort(raw)
    sorted_p = raw[order]
    k_vec = np.arange(1, n + 1)
    crits = k_vec / (m * c_m) * fdr

    # step-up：找到最大的通过 k，其左侧全部拒绝
    passing = sorted_p <= crits
    reject_sorted = np.zeros(n, dtype=bool)
    if passing.any():
        k_max = int(np.max(np.where(passing)[0]))
        reject_sorted[: k_max + 1] = True

    # 调整 p 值：后缀最小值单调化
    adj_sorted = np.minimum((m * c_m / k_vec) * sorted_p, 1.0)
    for i in range(n - 2, -1, -1):
        adj_sorted[i] = min(adj_sorted[i], adj_sorted[i + 1])

    adjusted = np.ones(n)
    adjusted[order] = adj_sorted
    reject = np.zeros(n, dtype=bool)
    reject[order] = reject_sorted

    return {
        "method": "bhy",
        "n_total": m,
        "n_submitted": n,
        "n_significant": int(reject.sum()),
        "fdr": fdr,
        "correction_factor_c_m": round(c_m, 6),
        # 调整 p 值保留浮点全精度，舍入仅限展示层。
        "adjusted_pvalues": {k: float(a) for k, a in zip(names, adjusted)},
        "significant": {k: bool(r) for k, r in zip(names, reject)},
    }


# ═══════════════════════════════════════════════════════════════
# 4. Stambaugh 持续预测器偏误标记 + Amihud-Hurvich 修正
# ═══════════════════════════════════════════════════════════════

def stambaugh_flag(
    y: pd.Series | np.ndarray | list[float],
    x: pd.Series | np.ndarray | list[float],
    *,
    adf_p_threshold: float = 0.10,
) -> dict[str, Any]:
    """预测回归的 Stambaugh (1999) 偏误检查与 Amihud-Hurvich (2004) 修正。

    输入约定（一行 = 同一经济期间）：y 与 x 等长，y[t] 是在 t 期已观察
    预测量 x[t] 之后实现的下一期收益（已前移标签 y[t] = return[t+1]）。
    若调用方持有的是两个同期观测 (return[t], x[t])，请先自行把 y 前移一
    期再调用——本函数按此约定把预测回归、创新相关和增广回归对齐到同一
    经济期间，不做隐式移位。

    场景：用持续变量（估值、股息率等）预测收益时，OLS β 的偏误由
    持久性 φ 与创新相关 ρ 的乘积驱动——ADF 只能看 φ，看不出 ρ，
    所以单靠平稳性筛查发现不了这个坑。

    步骤（AH 2004 增广回归）：
      1. 对 x 拟合 AR(1)，偏误修正 φ̂_c = φ̂ + (1+3φ̂)/n + 3(1+3φ̂)/n²；
      2. 构造修正创新代理 v̂_c[t] = x[t+1] - θ̂_c - φ̂_c·x[t]（期间 t 的
          回归元创新，t = 0..n-2）；
      3. y[:-1] 对 [1, x[:-1], v̂_c] 回归（y[t] 与 x[t]、v̂_c[t] 配对），
          x 的系数即降偏 β̂_c。

    Args:
        y: 被预测序列（已前移的下一期收益），与 x 等长、时间对齐。
        x: 预测元（如因子值、估值），在 t 期已观察。
        adf_p_threshold: ADF p 值超过该阈值视为单位根嫌疑。

    Returns:
        dict: beta_ols(与增广回归同一有效区间 t=0..n-2) / beta_ols_full
        (全样本参考) / beta_corrected / stambaugh_bias_estimate(同一区间
        相减，不含换样本效应) / bias_channel(|ρ̂·φ̂|) / persistent(布尔
        标记) / adf_pvalue / n / warning(中文说明)。回归元或其创新代理
        无变异（退化回归）时斜率与降偏斜率返回 NaN，不输出可解释数值。

    持久性判定阈值（满足任一即标记）：偏误通道 |ρ̂·φ̂| > 0.5、
    AR(1) 系数 φ̂ ≥ 0.9、或 ADF p 值超过 adf_p_threshold（statsmodels
    不可用时跳过该判据）。
    """
    from scipy import stats as _stats

    y_arr = np.asarray(y, dtype=float)
    x_arr = np.asarray(x, dtype=float)
    if y_arr.ndim != 1 or x_arr.ndim != 1:
        raise ValueError("y 与 x 必须是一维序列")
    if len(y_arr) != len(x_arr):
        raise ValueError(
            f"y 与 x 必须等长且时间对齐，得到 len(y)={len(y_arr)}, "
            f"len(x)={len(x_arr)}"
        )
    mask = np.isfinite(y_arr) & np.isfinite(x_arr)
    y_arr, x_arr = y_arr[mask], x_arr[mask]
    n = len(x_arr)

    if n < 10:
        return {
            "beta_ols": float("nan"), "beta_ols_full": float("nan"),
            "beta_corrected": float("nan"),
            "stambaugh_bias_estimate": float("nan"), "bias_channel": float("nan"),
            "persistent": False, "adf_pvalue": float("nan"),
            "n": n, "warning": f"样本过短 (n={n} < 10)，无法评估 Stambaugh 偏误",
        }

    # AR(1) on x：dx[t] = x[t+1] - x[t] 对 dx_lag[t] = x[t] 回归
    dx, dx_lag = x_arr[1:], x_arr[:-1]
    phi_hat = float(np.dot(dx - dx.mean(), dx_lag - dx_lag.mean()) /
                    max(np.dot(dx_lag - dx_lag.mean(), dx_lag - dx_lag.mean()), 1e-12))
    theta_hat = dx.mean() - phi_hat * dx_lag.mean()

    # ADF 检验（无趋势、滞后 1）——兼容调用：adfuller 没有 result_object
    # 参数（传入会 TypeError，导致静默退回 NaN）；autolag=None 固定滞后 1，
    # 各版本均返回 (adf, pvalue, usedlag, nobs, critvalues)，p 值在下标 1。
    try:
        from statsmodels.tsa.stattools import adfuller
        adf_p = float(adfuller(x_arr, maxlag=1, regression="c", autolag=None)[1])
    except Exception:
        adf_p = float("nan")

    # Amihud-Hurvich 偏误修正系数
    phi_c = phi_hat + (1 + 3 * phi_hat) / n + 3 * (1 + 3 * phi_hat) / n**2
    theta_c = dx.mean() - phi_c * dx_lag.mean()
    v_c = dx - theta_c - phi_c * dx_lag  # 期间 t 的回归元创新代理（长度 n-1）

    # 退化回归：回归元或其创新代理无变异（常量）→ 斜率与降偏斜率不可解释
    if np.ptp(x_arr) == 0.0 or np.ptp(v_c) == 0.0:
        return {
            "beta_ols": float("nan"), "beta_ols_full": float("nan"),
            "beta_corrected": float("nan"),
            "stambaugh_bias_estimate": float("nan"),
            "bias_channel": float("nan"), "rho_hat": float("nan"),
            "phi_hat": round(phi_hat, 6),
            "persistent": False,
            "adf_pvalue": round(adf_p, 6) if np.isfinite(adf_p) else None,
            "n": n,
            "warning": (
                "退化回归：回归元或其创新代理无变异（常量），OLS 斜率与"
                "降偏斜率均不可解释，不输出数值"
            ),
        }

    # OLS 基准：与增广回归同一有效区间（t = 0..n-2，y[t] 配 x[t]），
    # 避免把换样本的变化当成偏误；另报全样本 OLS 供参考。
    y_eff = y_arr[:-1]
    x_eff = x_arr[:-1]
    X_ols = np.column_stack([np.ones(n - 1), x_eff])
    coef_ols, *_ = np.linalg.lstsq(X_ols, y_eff, rcond=None)
    beta_ols = float(coef_ols[1])
    X_full = np.column_stack([np.ones(n), x_arr])
    coef_full, *_ = np.linalg.lstsq(X_full, y_arr, rcond=None)
    beta_ols_full = float(coef_full[1])

    # 增广回归：y[t] 与 x[t]、v_c[t] 配对（同一经济期间 t）
    y_aug = y_eff
    X_aug = np.column_stack([np.ones(n - 1), x_eff, v_c])
    coef_aug, *_ = np.linalg.lstsq(X_aug, y_aug, rcond=None)
    beta_corrected = float(coef_aug[1])

    # 偏误通道：|ρ̂ · φ̂|，ρ̂ 为 y 的预测误差与回归元创新项（同一期间）
    # 的相关。用 y 对 [1, x] 回归后的余项近似预测误差：增广回归会把
    # v_c 的载荷吸收进系数，直接用增广残差会低估 ρ̂，所以先对 [1,x] 回归。
    X_base = np.column_stack([np.ones(n - 1), x_eff])
    coef_base, *_ = np.linalg.lstsq(X_base, y_aug, rcond=None)
    e_y = y_aug - X_base @ coef_base
    if np.ptp(v_c) > 0 and np.ptp(e_y) > 0:
        rho_hat = float(np.corrcoef(e_y, v_c)[0, 1])
    else:
        rho_hat = 0.0
    bias_channel = abs(rho_hat * phi_hat)

    persistent = (bias_channel > 0.5) or (phi_hat >= 0.9) or (
        np.isfinite(adf_p) and adf_p > adf_p_threshold
    )

    warning = None
    if persistent:
        warning = (
            "回归元疑似高度持续（ADF p={:.3f} 或偏误通道 |ρ̂·φ̂|={:.2f} 超阈值）："
            "OLS β 存在 Stambaugh 偏误，请以 beta_corrected 为准，"
            "并对 p 值提高门槛（factrix 建议显著阈值 t≥3.0）。".format(
                adf_p if np.isfinite(adf_p) else float("nan"), bias_channel
            )
        )

    return {
        # 数值结果保留浮点全精度，舍入仅限展示层。
        "beta_ols": float(beta_ols),
        "beta_ols_full": float(beta_ols_full),
        "beta_corrected": float(beta_corrected),
        "stambaugh_bias_estimate": float(beta_ols - beta_corrected),
        "bias_channel": float(bias_channel),
        "rho_hat": float(rho_hat),
        "phi_hat": float(phi_hat),
        "persistent": bool(persistent),
        "adf_pvalue": round(adf_p, 6) if np.isfinite(adf_p) else None,
        "n": n,
        "warning": warning,
    }
