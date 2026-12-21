"""Regression tests for the optional ICIR gate (config: gates.ic_ir.enabled).

The frozen 8-gate stack must stay unchanged when the flag is off; flipping it on must
append exactly one extra gate whose verdict is driven by |ic_ir| vs the configured
threshold. Everything here is TEST-ONLY: synthetic panel, no validity claim.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from research_core.factor_lab.deterministic_validation import (
    execute_validation,
    load_validation_config,
)

ROOT = Path(__file__).resolve().parents[1]


def _write_config(tmp_path: Path, name: str, *, enabled: bool, threshold: float = 0.30) -> Path:
    config = load_validation_config(ROOT / "configs" / "validation_gates.yaml")
    config["output"]["root"] = str(tmp_path / name)
    config["data"]["cache_enabled"] = False
    config["split"] = {
        "train_start": "2016-01-01",
        "train_end": "2017-12-31",
        "oos_start": "2018-01-01",
        "oos_end": "2019-12-31",
    }
    config["gates"]["ic_ir"] = {"enabled": enabled, "minimum_abs_ic_ir": threshold}
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def _gate_names(result: dict) -> list[str]:
    """Gate names from the persisted result payload (execute_validation returns metadata)."""
    payload = json.loads(Path(result["artifacts"]["result"]).read_text(encoding="utf-8"))
    return [gate["name"] for gate in payload["gates"]]


def _payload(result: dict) -> dict:
    return json.loads(Path(result["artifacts"]["result"]).read_text(encoding="utf-8"))


def test_ic_ir_gate_is_off_by_default(tmp_path: Path, synthetic_panel) -> None:
    config_path = _write_config(tmp_path, "icir_off", enabled=False)

    result = execute_validation("turnover_20d", config_path=config_path, panel=synthetic_panel)

    assert "ic_ir" not in _gate_names(result)
    assert len(_payload(result)["gates"]) == 8


def test_ic_ir_gate_appears_when_enabled_and_is_last(tmp_path: Path, synthetic_panel) -> None:
    config_path = _write_config(tmp_path, "icir_on", enabled=True, threshold=0.0)

    result = execute_validation("turnover_20d", config_path=config_path, panel=synthetic_panel)

    names = _gate_names(result)
    assert names[-1] == "ic_ir"
    assert len(names) == 9
    gate = next(item for item in _payload(result)["gates"] if item["name"] == "ic_ir")
    assert gate["threshold"]["minimum_abs_ic_ir"] == 0.0
    assert gate["actual"]["horizon"] == 10


def test_ic_ir_gate_respects_an_impossible_threshold(tmp_path: Path, synthetic_panel) -> None:
    config_path = _write_config(tmp_path, "icir_strict", enabled=True, threshold=999.0)

    result = execute_validation("turnover_20d", config_path=config_path, panel=synthetic_panel)

    payload = _payload(result)
    gate = next(item for item in payload["gates"] if item["name"] == "ic_ir")
    assert gate["passed"] is False
    assert "ic_ir" in payload["failed_gates"]
    assert result["status"] == "rejected"
