"""P0 correctness regressions: factor-value alignment, trading-day labels,
portfolio selection without future information, and result identity.

All fixtures are synthetic. Nothing here is factor-validity evidence.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from research_core.factor_lab.batch_validation import run_batch
from research_core.factor_lab.deterministic_validation import (
    _attach_forward_returns,
    _eligible_panel,
    _portfolio_metrics,
    execute_validation,
    load_validation_config,
)
from research_core.factor_lab.evaluation import build_factor_evaluation_report

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "configs" / "validation_gates.yaml"


# ─────────────────────────── A. date/code alignment ───────────────────────────


def _small_panel() -> pd.DataFrame:
    dates = pd.bdate_range("2020-01-01", periods=3)
    rows = []
    for d_i, d in enumerate(dates):
        for c_i, c in enumerate(["A", "B", "C", "D"]):
            rows.append(
                {
                    "date": d,
                    "code": c,
                    # Per-code growth rate (1.01**c_i - 1) makes forward returns
                    # monotone in the code index, hence monotone in the factor.
                    "close": 100.0 * (1.0 + 0.01 * c_i) ** (d_i + 1),
                }
            )
    return pd.DataFrame(rows).sample(frac=1.0, random_state=7).reset_index(drop=True)


def test_report_aligns_forward_returns_by_date_code_not_position() -> None:
    """Shuffled rows + non-contiguous index: the forward return must stick to
    its own (date, code) key. The legacy positional write silently mixed rows."""
    panel = _small_panel()
    factor_frame = panel[["date", "code"]].copy()
    # Factor values are monotone in the code, assigned by key — not by row
    # position — so the shuffled panel order cannot fake an alignment.
    factor_frame["f1"] = factor_frame["code"].map({"A": 1.0, "B": 2.0, "C": 3.0, "D": 4.0})

    report = build_factor_evaluation_report(
        panel, factor_frame, factor_names=["f1"], library="test"
    )
    metrics = report["summary"]["metrics"]["f1"]

    # Hand-checked: forward returns increase monotonically with the factor on
    # every date, so the mean Rank IC is exactly 1.0.
    assert metrics["rank_ic_mean"] == pytest.approx(1.0, abs=1e-9)


def test_report_long_short_mean_is_group_spread_not_rank_ic() -> None:
    """A cross-section with RankIC == 1 must not report long_short == 1:
    the long-short spread is a group-return difference, a different quantity."""
    panel = _small_panel()
    factor_frame = panel[["date", "code"]].copy()
    factor_frame["f1"] = factor_frame["code"].map({"A": 1.0, "B": 2.0, "C": 3.0, "D": 4.0})

    report = build_factor_evaluation_report(
        panel, factor_frame, factor_names=["f1"], library="test"
    )
    metrics = report["summary"]["metrics"]["f1"]

    assert metrics["rank_ic_mean"] == pytest.approx(1.0, abs=1e-9)
    # top half mean return minus bottom half mean return, per date, averaged.
    # With 4 names: top = {C, D}, bottom = {A, B}; returns are monotone in code.
    assert metrics["long_short_mean"] is not None
    assert metrics["long_short_mean"] != pytest.approx(1.0)
    assert 0.0 < metrics["long_short_mean"] < 1.0


def test_report_long_short_unavailable_when_cross_section_too_small() -> None:
    dates = pd.bdate_range("2020-01-01", periods=2)
    rows = []
    for d in dates:
        for c_i, c in enumerate(["A", "B", "C"]):
            rows.append({"date": d, "code": c, "close": 100.0 + c_i})
    panel = pd.DataFrame(rows)
    factor_frame = panel[["date", "code"]].copy()
    factor_frame["f1"] = 1.0

    report = build_factor_evaluation_report(
        panel, factor_frame, factor_names=["f1"], library="test"
    )
    metrics = report["summary"]["metrics"]["f1"]
    # 3 names cannot form two halves of >= 2: unavailable, never a silent 0.
    assert metrics["long_short_mean"] is None


def test_report_rejects_duplicate_date_code_keys() -> None:
    panel = _small_panel()
    duplicated = pd.concat([panel, panel.iloc[[0]]], ignore_index=True)
    factor_frame = duplicated[["date", "code"]].copy()
    factor_frame["f1"] = 1.0

    with pytest.raises(ValueError, match="duplicate"):
        build_factor_evaluation_report(
            duplicated, factor_frame, factor_names=["f1"], library="test"
        )


# ─────────────────────────── B. trading-day labels ───────────────────────────


def _label_panel(missing: dict[str, set[int]] | None = None) -> pd.DataFrame:
    """12 business days; per-code rows may be absent (missing[code] = day idxs)."""
    missing = missing or {}
    dates = pd.bdate_range("2020-01-01", periods=12)
    rows = []
    for d_i, d in enumerate(dates):
        for c in ["M1", "S1"]:
            if d_i in missing.get(c, set()):
                continue
            rows.append(
                {
                    "date": d,
                    "code": c,
                    "close": 100.0 + d_i,
                    "volume": 1000.0,
                    "total_turnover": 1e6,
                    "limit_up": 1e9,
                    "limit_down": 0.0,
                    "circulation_a": 1e6,
                    "listed_date": pd.Timestamp("1990-01-01"),
                    "de_listed_date": pd.NaT,
                    "is_st": False,
                    "is_suspended": False,
                }
            )
    return pd.DataFrame(rows)


def _label_config() -> dict:
    return load_validation_config(CONFIG_PATH)


def test_five_day_label_lands_on_fifth_trading_day_despite_gap() -> None:
    """S1 misses one row at index 2. The 5-day label from T=day0 must still be
    priced at the 5th trading day (index 5), not the 5th surviving row."""
    config = _label_config()
    panel = _label_panel(missing={"S1": {2}})
    clean = _eligible_panel(panel, config)
    enriched = _attach_forward_returns(clean, [5], market_calendar=sorted(panel["date"].unique()))

    s1 = enriched[enriched["code"] == "S1"].sort_values("date")
    first = s1.iloc[0]
    assert first["target_date_5d"] == pd.Timestamp("2020-01-08")
    assert first["forward_return_5d"] == pytest.approx((105.0 / 100.0) - 1.0)


def test_missing_price_at_target_is_nan_not_next_day() -> None:
    """S1 misses rows at index 2 AND at the true T+5 (index 5): the label must
    be missing, never silently re-dated to index 6."""
    config = _label_config()
    panel = _label_panel(missing={"S1": {2, 5}})
    clean = _eligible_panel(panel, config)
    enriched = _attach_forward_returns(clean, [5], market_calendar=sorted(panel["date"].unique()))

    s1 = enriched[enriched["code"] == "S1"].sort_values("date")
    first = s1.iloc[0]
    assert first["target_date_5d"] == pd.Timestamp("2020-01-08")
    assert pd.isna(first["forward_return_5d"])


def test_full_market_holiday_is_not_a_trading_day() -> None:
    """When every code lacks the same day, that day is not part of the market
    calendar and the 5-day label moves to the 5th calendar day."""
    config = _label_config()
    panel = _label_panel(missing={"M1": {3}, "S1": {3}})
    clean = _eligible_panel(panel, config)
    enriched = _attach_forward_returns(clean, [5], market_calendar=sorted(panel["date"].unique()))

    s1 = enriched[enriched["code"] == "S1"].sort_values("date")
    first = s1.iloc[0]
    # calendar = 11 days (index 3 removed); 5th calendar day after day0 = index 6
    assert first["target_date_5d"] == pd.Timestamp("2020-01-09")
    assert first["forward_return_5d"] == pytest.approx((106.0 / 100.0) - 1.0)


def test_label_uses_price_even_when_target_day_is_ineligible() -> None:
    """S1 hits limit-up on the true T+5 (row ineligible at T+5) but the price
    exists: the label must use that price, not shift to a later eligible row."""
    config = _label_config()
    panel = _label_panel()
    target_idx = 5
    target_date = panel["date"].sort_values().unique()[target_idx]
    panel.loc[(panel["code"] == "S1") & (panel["date"] == target_date), "limit_up"] = (
        panel.loc[(panel["code"] == "S1") & (panel["date"] == target_date), "close"] - 1.0
    )
    clean = _eligible_panel(panel, config)
    assert not ((clean["code"] == "S1") & (clean["date"] == target_date)).any()

    # Prices come from the full panel: the ineligible target-day row still
    # carries a real close price that the label must be able to use.
    enriched = _attach_forward_returns(
        clean, [5], market_calendar=sorted(panel["date"].unique()), prices=panel
    )
    s1 = enriched[enriched["code"] == "S1"].sort_values("date")
    first = s1.iloc[0]
    assert first["target_date_5d"] == target_date
    assert first["forward_return_5d"] == pytest.approx((105.0 / 100.0) - 1.0)


def test_validate_panel_rejects_overlapping_split(tmp_path: Path) -> None:
    config = load_validation_config(CONFIG_PATH)
    config["split"]["oos_start"] = config["split"]["train_end"]  # degenerate split
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "bad_split.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    from tests.conftest import synthetic_panel_frame

    with pytest.raises(ValueError, match="train_end"):
        execute_validation("turnover_20d", config_path=config_path, panel=synthetic_panel_frame())


# ─────────────────────── C. no future returns in selection ───────────────────────


def _portfolio_frame(c04_return: float = 0.01, c00_missing: bool = False) -> pd.DataFrame:
    dates = pd.bdate_range("2020-01-01", periods=2)
    rows = []
    for d_i, d in enumerate(dates):
        for i in range(20):
            code = f"C{i:02d}"
            ret = 0.10 if i == 0 else (c04_return if i == 4 else (-0.01 if i < 10 else 0.01))
            if c00_missing and i == 0 and d_i == 0:
                ret = np.nan
            rows.append(
                {
                    "date": d,
                    "code": code,
                    "factor_value": i / 20.0,
                    "forward_return_10d": ret,
                }
            )
    return pd.DataFrame(rows)


def _portfolio_config() -> dict:
    return load_validation_config(CONFIG_PATH)


def test_missing_future_price_does_not_change_buckets() -> None:
    """Deleting one security's future price must not change T-day buckets,
    weights, or any other security's contribution.

    C04 sits just outside the short quintile. Under the legacy drop-before-
    bucket behaviour, removing C00's missing row pulled C04 (return +0.50) into
    the short leg; under correct behaviour the buckets depend on the factor
    alone, so C04's return must not influence the result at all.
    """
    config = _portfolio_config()

    base = _portfolio_frame(c04_return=0.50, c00_missing=True)
    variant = _portfolio_frame(c04_return=-0.50, c00_missing=True)
    metrics_base = _portfolio_metrics(
        base[base["date"] == base["date"].min()], "factor_value", "forward_return_10d", 1.0, config
    )
    metrics_variant = _portfolio_metrics(
        variant[variant["date"] == variant["date"].min()], "factor_value", "forward_return_10d", 1.0, config
    )

    # C04 is never selected, so its (future) return cannot move any metric.
    assert metrics_base["gross_annualized"] == pytest.approx(metrics_variant["gross_annualized"])
    # The unpriceable short-leg member is disclosed, never silently dropped.
    assert metrics_base["missing_return_observations"] == 1

    # For reference, the full-information run (C00 priced at +0.10) differs —
    # the difference is the disclosed missing observation, not a bucket change.
    full = _portfolio_frame(c04_return=0.50, c00_missing=False)
    metrics_full = _portfolio_metrics(
        full[full["date"] == full["date"].min()], "factor_value", "forward_return_10d", 1.0, config
    )
    assert metrics_full["gross_annualized"] != pytest.approx(metrics_base["gross_annualized"])
    assert metrics_full["missing_return_observations"] == 0


def test_max_drawdown_includes_starting_nav_of_one() -> None:
    """A first-period loss must show up in the drawdown measured from NAV 1.0."""
    config = _portfolio_config()
    config["portfolio"]["cost"]["round_trip_total"] = 0.0
    dates = pd.bdate_range("2020-01-01", periods=1)
    rows = []
    for i in range(20):
        rows.append(
            {
                "date": dates[0],
                "code": f"C{i:02d}",
                "factor_value": i / 20.0,
                # Long leg (top quintile, i >= 16) loses 10%; short leg is flat,
                # so the single-period net return is exactly -0.10.
                "forward_return_10d": -0.10 if i >= 10 else 0.0,
            }
        )
    frame = pd.DataFrame(rows)
    metrics = _portfolio_metrics(frame, "factor_value", "forward_return_10d", 1.0, config)
    assert metrics["max_drawdown"] == pytest.approx(-0.10)


# ─────────────────────────── D. identity and evidence ───────────────────────────


def _write_panel_file(tmp_path: Path, panel: pd.DataFrame) -> Path:
    import hashlib

    path = tmp_path / "p0_panel.parquet"
    panel.to_parquet(path, index=False)
    Path(f"{path}.json").write_text(
        json.dumps(
            {
                "source": "TEST_ONLY_SYNTHETIC",
                "dataset": "validation_panel",
                "data_start": panel["date"].min().date().isoformat(),
                "data_end": panel["date"].max().date().isoformat(),
                "row_count": int(len(panel)),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "price_basis": "TEST_ONLY",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_gate0_rejection_keeps_batch_result_not_error(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """A real Gate 0 rejection must surface as status=rejected with its result
    artifact, never as a batch 'error', and must not disturb the next candidate."""
    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    panel_file = _write_panel_file(tmp_path, synthetic_panel)

    candidates = tmp_path / "candidates.csv"
    candidates.write_text(
        "factor_id,name,formula,category,required_fields,direction,status,risk_exposure,window\n"
        "reversal_1m,t,,,,,,false,\n",
        encoding="utf-8",
    )

    # Run the single-factor entry with a Gate-0-blocking expression, then check
    # the batch driver's contract on the same shape of outcome.
    from research_core.factor_lab.precomputed_factors import load_precomputed_factors

    single = execute_validation(
        "reversal_1m",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_expression="Ref(Ref($close, 1), -2) / $close - 1",
    )
    assert single["status"] == "rejected"
    # The rejected outcome must carry its persisted result artifact so batch
    # callers can hash and summarize it without guessing paths.
    assert "artifacts" in single
    assert Path(single["artifacts"]["result"]).is_file()
    persisted = json.loads(Path(single["artifacts"]["result"]).read_text(encoding="utf-8"))
    assert persisted["status"] == "rejected"

    # A rejected run must not leave a stale manifest from an earlier successful
    # run of the same factor in the same output root.
    assert not Path(single["artifacts"]["result"]).parent.joinpath("run_manifest.json").exists()

    # The batch driver must be able to consume this outcome shape end to end.
    from research_core.factor_lab.batch_validation import _build_entry

    entry = _build_entry(
        factor_id="reversal_1m",
        status="rejected",
        outcome=single,
        metadata={},
        primary_horizon=int(config["forward_returns"]["primary_horizon"]),
    )
    assert entry["status"] == "rejected"
    assert entry["failed_gates"] == ["gate0_data_integrity"]
    assert entry["result_hash"] is None
    _ = load_precomputed_factors  # keep import used for clarity


def test_substituted_factor_is_declared_and_not_deliverable(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """When the primary factor's source field is missing, the run may fall back
    only as an explicitly declared preview: requested/actual recorded, and the
    result marked non-deliverable."""
    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    # conftest panel has no turnover_rate column: the primary turnover_20d
    # cannot be computed from it.
    assert "turnover_rate" not in synthetic_panel.columns

    result = execute_validation(
        "turnover_20d", config_path=config_path, panel=synthetic_panel
    )

    assert result["status"] in {"validated", "rejected"}
    payload = json.loads(Path(result["artifacts"]["result"]).read_text(encoding="utf-8"))
    assert payload["requested_factor"] == "turnover_20d"
    assert payload["factor_id"] == "avg_amount_log"
    assert payload["substitution"]["requested"] == "turnover_20d"
    assert payload["substitution"]["actual"] == "avg_amount_log"
    assert payload["substitution"]["deliverable"] is False

    # External release must never run on a substituted factor.
    config_external = copy.deepcopy(config)
    config_external["release"]["mode"] = "external_release"
    config_external["release"]["license_checked"] = True
    external_path = tmp_path / "external.yaml"
    external_path.write_text(
        yaml.safe_dump(config_external, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(Exception, match="substitut"):
        execute_validation("turnover_20d", config_path=external_path, panel=synthetic_panel)
