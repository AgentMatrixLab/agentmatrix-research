"""L2 bridge: build the two contract inputs (validation panel + precomputed factor values)
for the upstream ``execute_validation`` gate, entirely from the local qlib cn_data store.

Usage:
    python scripts/build_l2_inputs.py [--universe csi300] [--factor-id mom_20d_close]

Outputs (under runtime/l2/):
    validation_panel.parquet + .json   (dataset=validation_panel)
    factor_values.parquet    + .json   (dataset=factor_values)

Honesty notes (proxies, recorded in the sidecars):
  * close  -> qlib $adjclose (post-adjusted proxy); volume (lots) -> shares x100;
    total_turnover (thousand CNY) -> CNY x1000.
  * circulation_a, listed_date, de_listed_date, is_st, limit_up/limit_down are PROXIES
    derived from qlib/instrument metadata because cn_data does not carry them.
    Gate outcomes are therefore "pipeline wiring" evidence, not a validity verdict.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

import qlib
from qlib.constant import REG_CN
from qlib.data import D

QLIB_URI = r"C:\QuantResearch\agentmatrix-research\data\qlib\cn_data"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = PROJECT_ROOT / "runtime" / "l2"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _membership(universe: str) -> dict[str, tuple[str, str]]:
    path = Path(QLIB_URI) / "instruments" / f"{universe}.txt"
    out: dict[str, tuple[str, str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 3:
            out[parts[0]] = (parts[1], parts[2])
    return out


def build_panel(universe: str, start: str, end: str) -> pd.DataFrame:
    fields = ["$close", "$adjclose", "$volume", "$amount"]
    frame = D.features(
        D.instruments(universe), fields=fields, start_time=start, end_time=end, freq="day"
    )
    frame = frame.reset_index().rename(columns={"datetime": "date", "instrument": "code"})
    frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()

    membership = _membership(universe)
    frame["close"] = frame["$adjclose"].astype(float)
    frame["volume"] = frame["$volume"].astype(float) * 100.0
    frame["total_turnover"] = frame["$amount"].astype(float) * 1000.0
    frame = frame[frame["close"].notna()].copy()

    avg_volume = frame.groupby("code")["volume"].transform("mean")
    # PROXY: assume 3% average daily turnover to back out a float-share estimate.
    frame["circulation_a"] = (avg_volume / 0.03).clip(lower=1.0)
    frame["listed_date"] = frame["code"].map(lambda c: pd.Timestamp(membership.get(c, ("2005-04-08", ""))[0]))
    frame["de_listed_date"] = frame["code"].map(
        lambda c: pd.Timestamp(membership[c][1]) if c in membership else pd.NaT
    )
    frame["is_st"] = False
    frame["is_suspended"] = frame["volume"] <= 0
    frame["limit_up"] = frame["close"] * 1.10
    frame["limit_down"] = frame["close"] * 0.90

    cols = [
        "date", "code", "close", "volume", "total_turnover", "limit_up", "limit_down",
        "circulation_a", "listed_date", "de_listed_date", "is_st", "is_suspended",
    ]
    panel = frame[cols].drop_duplicates(["date", "code"]).sort_values(["date", "code"]).reset_index(drop=True)
    return panel


def build_factor(universe: str, start: str, end: str, factor_id: str, windows: list[int]) -> pd.DataFrame:
    frames = []
    for window in windows:
        name = factor_id if window == windows_base(windows) else f"{factor_id}|window={window}"
        expr = f"Mean($adjclose, {window})/$adjclose"
        frame = D.features(D.instruments(universe), fields=[expr], start_time=start, end_time=end, freq="day")
        frame = frame.reset_index().rename(columns={"datetime": "date", "instrument": "code", expr: "value"})
        frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
        frame["factor_name"] = name
        frames.append(frame[["date", "code", "factor_name", "value"]])
    out = pd.concat(frames, ignore_index=True).sort_values(["factor_name", "date", "code"]).reset_index(drop=True)
    # No infinities allowed by the contract.
    out["value"] = out["value"].replace([np.inf, -np.inf], np.nan)
    return out


def windows_base(windows: list[int]) -> int:
    return windows[0]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--universe", default="csi300")
    parser.add_argument("--start", default="2020-01-02")
    parser.add_argument("--end", default="2026-08-31")
    parser.add_argument("--factor-id", default="mom_20d_close")
    parser.add_argument("--window", type=int, default=20)
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    qlib.init(provider_uri=QLIB_URI, region=REG_CN)

    base = args.window
    windows = [base, max(1, round(base * 0.8)), max(1, round(base * 1.2))]

    panel = build_panel(args.universe, args.start, args.end)
    panel_path = OUT_DIR / "validation_panel.parquet"
    panel.to_parquet(panel_path, index=False)
    panel_sidecar = {
        "source": "QLIB cn_data (EastMoney derived) + documented proxies",
        "dataset": "validation_panel",
        "data_start": panel["date"].min().date().isoformat(),
        "data_end": panel["date"].max().date().isoformat(),
        "row_count": int(len(panel)),
        "sha256": _sha256(panel_path),
        "price_basis": "qlib_adjclose_post_adjusted_proxy",
    }
    Path(f"{panel_path}.json").write_text(json.dumps(panel_sidecar, ensure_ascii=False, indent=2), encoding="utf-8")

    factor = build_factor(args.universe, args.start, args.end, args.factor_id, windows)
    factor_path = OUT_DIR / "factor_values.parquet"
    factor.to_parquet(factor_path, index=False)
    factor_sidecar = {
        "source": "QLIB cn_data expression output",
        "dataset": "factor_values",
        "data_start": factor["date"].min().date().isoformat(),
        "data_end": factor["date"].max().date().isoformat(),
        "row_count": int(len(factor)),
        "sha256": _sha256(factor_path),
        "factors": {args.factor_id: {"window": base}},
        "value_definition": f"Mean($adjclose, window)/$adjclose for window in {windows}; proxy price basis",
    }
    Path(f"{factor_path}.json").write_text(json.dumps(factor_sidecar, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({"panel_rows": len(panel), "panel_span": [panel_sidecar["data_start"], panel_sidecar["data_end"]],
                      "factor_rows": len(factor), "factor_names": sorted(factor["factor_name"].unique())},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
