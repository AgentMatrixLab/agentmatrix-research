"""Add a classic A-share reversal probe to the L2 factor export and re-run the gate.

Purpose: the mom_20d_close probe only exercised the *reject* path of the 8 gates.
This adds reversal_1m (window 22, variants 18/26) so the *validated* path is also
exercised end to end. Same panel, same contract, same gate config.
"""
from __future__ import annotations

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

FACTOR_ID = "reversal_1m"
BASE_WINDOW = 22
WINDOWS = [BASE_WINDOW, 18, 26]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    qlib.init(provider_uri=QLIB_URI, region=REG_CN)

    frames = []
    for window in WINDOWS:
        name = FACTOR_ID if window == BASE_WINDOW else f"{FACTOR_ID}|window={window}"
        expr = f"($adjclose/Ref($adjclose,{window})-1)*-1"
        frame = D.features(
            D.instruments("csi300"), fields=[expr], start_time="2020-01-02", end_time="2026-08-31", freq="day"
        )
        frame = frame.reset_index().rename(columns={"datetime": "date", "instrument": "code", expr: "value"})
        frame["date"] = pd.to_datetime(frame["date"]).dt.normalize()
        frame["factor_name"] = name
        frames.append(frame[["date", "code", "factor_name", "value"]])
    new = pd.concat(frames, ignore_index=True)
    new["value"] = new["value"].replace([np.inf, -np.inf], np.nan)

    path = OUT_DIR / "factor_values.parquet"
    sidecar_path = Path(f"{path}.json")
    old = pd.read_parquet(path)
    merged = pd.concat([old, new], ignore_index=True).sort_values(["factor_name", "date", "code"]).reset_index(drop=True)
    merged.to_parquet(path, index=False)

    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["factors"][FACTOR_ID] = {"window": BASE_WINDOW}
    sidecar["row_count"] = int(len(merged))
    sidecar["sha256"] = _sha256(path)
    sidecar["data_start"] = merged["date"].min().date().isoformat()
    sidecar["data_end"] = merged["date"].max().date().isoformat()
    sidecar["value_definition"] = (
        "mom_20d_close = Mean($adjclose,window)/$adjclose; "
        "reversal_1m = -($adjclose/Ref($adjclose,window)-1); proxy price basis"
    )
    sidecar_path.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")

    candidates = OUT_DIR / "candidates.csv"
    candidates.write_text(
        "factor_id,name,formula,category,required_fields,direction,status,risk_exposure,window\n"
        "mom_20d_close,mom_20d_close,Mean(adjclose,20)/adjclose,price_momentum,close,positive,research,false,20\n"
        "reversal_1m,reversal_1m,-(close/close_22-1),price_momentum,close,negative_reversal,research,false,22\n",
        encoding="utf-8",
    )

    print(json.dumps({"factor_names": sorted(merged["factor_name"].unique()),
                      "rows": int(len(merged)),
                      "span": [sidecar["data_start"], sidecar["data_end"]]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
