"""Regression tests for handover-audit defects D1 and D2.

D1: qlib_lab passed a plain string ("csi300") to D.features(instruments=...),
    which pyqlib 0.9.7 rejects with ValueError.
D2: factor_lab.evaluation.build_factor_evaluation_report assigned a code-sorted
    forward-return Series positionally into a date-major frame, so IC was
    computed against the wrong row's return.

Both are pure unit tests: no market data, no network, no qlib engine needed
(D1's helper is exercised with a stub that mimics D.instruments).

NOTE on the D2 panel: the bug only shows up when the input panel is sorted
date-major (the normal shape coming from qlib/parquet), so the D2 fixtures
build their own date-major panel instead of reusing conftest's code-major one.
"""

from __future__ import annotations

import sys
import types

import numpy as np
import pandas as pd
import pytest


# --------------------------------------------------------------------------
# D1: instruments resolution
# --------------------------------------------------------------------------
def test_resolve_instruments_turns_universe_name_into_qlib_object():
    """A string universe name must be passed through D.instruments()."""
    from research_core.qlib_lab.factor_miner import _resolve_instruments

    sentinel = {"market": "csi300", "filter_pipe": []}

    class _StubD:
        @staticmethod
        def instruments(market):
            assert market == "csi300"
            return sentinel

    stub = types.ModuleType("qlib.data")
    stub.D = _StubD
    fake_qlib = types.ModuleType("qlib")
    fake_qlib.data = stub
    sys.modules["qlib"] = fake_qlib
    sys.modules["qlib.data"] = stub
    try:
        assert _resolve_instruments(None, "csi300") is sentinel
        assert _resolve_instruments("csi300", "all") is sentinel
    finally:
        sys.modules.pop("qlib.data", None)
        sys.modules.pop("qlib", None)


def test_resolve_instruments_passes_a_list_through_untouched():
    from research_core.qlib_lab.factor_miner import _resolve_instruments

    instruments = ["000001.XSHE", "600000.XSHG"]
    assert _resolve_instruments(instruments, "csi300") is instruments


def test_factor_miner_no_longer_passes_raw_string_to_features():
    """Guard against a regression back to `instruments=... or configured universe`."""
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "research_core" / "qlib_lab" / "factor_miner.py"
    text = source.read_text(encoding="utf-8")
    assert "instruments=instruments or self.config.universe" not in text
    assert text.count("_resolve_instruments(instruments, self.config.universe)") == 2


# --------------------------------------------------------------------------
# D3: qlib 0.9.7 returns (instrument, datetime); code assumes (datetime, instrument)
# --------------------------------------------------------------------------
def test_ensure_multiindex_reorders_qlib_level_order():
    """A qlib-shaped (instrument, datetime) index must become (datetime, instrument)."""
    from research_core.qlib_lab.factor_miner import _ensure_multiindex

    index = pd.MultiIndex.from_product(
        [["SH600000", "SH600009"], pd.bdate_range("2024-01-02", periods=3)],
        names=["instrument", "datetime"],
    )
    frame = pd.DataFrame({"factor": range(len(index))}, index=index)
    fixed = _ensure_multiindex(frame)
    assert list(fixed.index.names) == ["datetime", "instrument"]
    # level 0 must now be dates (3 unique) and level 1 instruments (2 unique)
    assert fixed.index.get_level_values(0).nunique() == 3
    assert fixed.index.get_level_values(1).nunique() == 2


# --------------------------------------------------------------------------
# D2: forward-return alignment
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def date_major_panel() -> pd.DataFrame:
    """Date-major panel: 8 codes x 40 business days, rows ordered date-first."""
    dates = pd.bdate_range("2024-01-02", periods=40)
    codes = [f"{index:06d}.XSHE" for index in range(1, 9)]
    rng = np.random.default_rng(20261217)
    rows = []
    price = {code: 10.0 for code in codes}
    for date in dates:
        for code in codes:
            price[code] *= float(np.exp(rng.normal(0.0003, 0.02)))
            rows.append({"date": date, "code": code, "close": price[code]})
    frame = pd.DataFrame(rows)
    # Guard: the D2 bug is invisible on code-major input, so assert the shape.
    assert list(frame["code"].head(8)) == codes
    assert frame["date"].iloc[0] == frame["date"].iloc[1]
    return frame


def _with_truth(panel: pd.DataFrame) -> pd.DataFrame:
    """Attach the true next-day forward return computed per code."""
    ordered = panel.sort_values(["code", "date"]).reset_index(drop=True)
    ordered["fwd"] = ordered.groupby("code")["close"].shift(-1) / ordered["close"] - 1.0
    return ordered[["date", "code", "fwd"]].dropna()


def test_forward_return_is_aligned_by_key_not_by_row_position(date_major_panel):
    """A factor equal to next-day return must score RankIC ~= 1.

    Under the D2 bug the forward-return Series (sorted by code) lands on the
    wrong rows of the date-major frame, so the correlation collapses.
    """
    from research_core.factor_lab.evaluation import build_factor_evaluation_report

    truth = _with_truth(date_major_panel)
    factor_frame = truth.rename(columns={"fwd": "perfect"})
    report = build_factor_evaluation_report(
        date_major_panel[["date", "code", "close"]],
        factor_frame,
        factor_names=["perfect"],
        library="TEST",
    )
    rank_ic = report["summary"]["metrics"]["perfect"]["rank_ic_mean"]
    assert rank_ic > 0.999


def test_report_ic_matches_independent_key_aligned_calculation(date_major_panel):
    """Independent recomputation: daily Spearman on a (date, code) merge."""
    from research_core.factor_lab.evaluation import build_factor_evaluation_report

    truth = _with_truth(date_major_panel)
    factor_frame = truth.copy()
    factor_frame["signal"] = -factor_frame["fwd"]

    report = build_factor_evaluation_report(
        date_major_panel[["date", "code", "close"]],
        factor_frame,
        factor_names=["signal"],
        library="TEST",
    )
    got = report["summary"]["metrics"]["signal"]["rank_ic_mean"]

    merged = date_major_panel[["date", "code", "close"]].merge(
        factor_frame[["date", "code", "fwd", "signal"]], on=["date", "code"], how="left"
    )
    manual = (
        merged.dropna(subset=["signal", "fwd"])
        .groupby("date")
        .apply(lambda g: g[["signal", "fwd"]].corr(method="spearman").iloc[0, 1])
        .dropna()
        .mean()
    )
    assert got == pytest.approx(float(manual), abs=1e-6)
    assert got < -0.999


def test_report_still_returns_zero_when_factor_is_constant(date_major_panel):
    """Degenerate input must not raise; IC of a constant is 0."""
    from research_core.factor_lab.evaluation import build_factor_evaluation_report

    panel = date_major_panel[["date", "code", "close"]].copy()
    factor_frame = panel[["date", "code"]].copy()
    factor_frame["flat"] = 1.0
    report = build_factor_evaluation_report(panel, factor_frame, factor_names=["flat"], library="TEST")
    metric = report["summary"]["metrics"]["flat"]
    assert metric["rank_ic_mean"] == 0.0
    assert metric["non_null_count"] == len(panel)
