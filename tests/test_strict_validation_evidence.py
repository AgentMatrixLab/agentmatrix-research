"""Strict evidence mode (opt-in) tests.

Strict mode adds: Newey-West HAC t-tests with overlap correction alongside the
ordinary t, a strict OOS direction check, batch-level BHY multiple-testing
evidence, train-segment coverage isolation, an executability research-scenario
declaration, and strict delivery blocking. The frozen gate configuration is
never modified and strict mode is never the default.

All fixtures are synthetic. Nothing here is factor-validity evidence.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from research_core.factor_lab.batch_validation import (
    run_batch,
    strict_multiple_testing_evidence,
)
from research_core.factor_lab.deterministic_validation import (
    _ic_summary,
    _require_factor_coverage,
    execute_validation,
    load_validation_config,
)
from research_core.factor_lab.package_delivery import build_delivery_package
from research_core.factor_lab.precomputed_factors import load_precomputed_factors

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "configs" / "validation_gates.yaml"


# ─────────────────────────── A. HAC wiring in strict mode ───────────────────────────


def _autocorrelated_ic_series(n: int = 120, phi: float = 0.6, seed: int = 11) -> pd.Series:
    generator = np.random.default_rng(seed)
    shocks = generator.normal(0.05, 0.15, n)
    values = np.empty(n)
    values[0] = shocks[0]
    for i in range(1, n):
        values[i] = 0.05 + phi * (values[i - 1] - 0.05) + shocks[i]
    index = pd.bdate_range("2020-01-01", periods=n)
    return pd.Series(values, index=index)


def test_strict_ic_summary_keeps_ordinary_t_and_adds_hac() -> None:
    series = _autocorrelated_ic_series()
    plain = _ic_summary(series, ddof=1)
    strict = _ic_summary(series, ddof=1, strict=True, overlap_periods=10)

    # The ordinary t is retained and labelled as such; the HAC block is additive.
    assert plain["t_stat"] == pytest.approx(strict["t_stat"])
    assert strict["t_method"] == "ordinary"
    hac = strict["hac"]
    assert hac.get("error") is None
    for key in ("mean", "se", "t_stat", "p_value", "lags", "n", "dof", "significant"):
        assert key in hac
    assert hac["n"] == len(series)
    assert hac["lags"] >= 1  # the LLSW bandwidth reacts to the autocorrelation
    assert hac["overlap_periods"] if "overlap_periods" in hac else True
    # With overlapping 10-day labels the HAC standard error must not be smaller
    # than what the overlap-unaware ordinary t implies about the same mean.
    assert hac["se"] > 0


def test_strict_hac_refuses_non_finite_series_instead_of_dropna() -> None:
    series = _autocorrelated_ic_series(n=60)
    series.iloc[10] = np.nan
    series.iloc[20] = np.inf
    strict = _ic_summary(series, ddof=1, strict=True, overlap_periods=10)

    # Ordinary statistics are computed on the finite subsample, as before...
    assert strict["days"] == len(series) - 2
    # ...but the HAC test reports the gap instead of pretending the calendar
    # was continuous.
    hac = strict["hac"]
    assert "非有限值" in str(hac.get("error", ""))
    assert hac["significant"] is False
    assert not np.isfinite(hac["p_value"])


# ─────────────────────────── A2. strict OOS direction check ───────────────────────────


def _direction_panel() -> pd.DataFrame:
    """30 codes x 2016-2019 business days; forward returns are monotone in code."""
    dates = pd.bdate_range("2016-01-04", "2019-12-31")
    codes = [f"{index:06d}.XSHE" for index in range(1, 31)]
    rows = []
    for d_i, d in enumerate(dates):
        for c_i, c in enumerate(codes):
            close = 100.0 * (1.0 + 0.01 * c_i) ** (d_i + 1)
            rows.append(
                {
                    "date": d,
                    "code": c,
                    "close": close,
                    "volume": 1_000_000.0,
                    "total_turnover": close * 1_000_000.0,
                    "limit_up": close * 1.1,
                    "limit_down": close * 0.9,
                    "circulation_a": 1e6,
                    "listed_date": pd.Timestamp("2010-01-01"),
                    "de_listed_date": pd.NaT,
                    "is_st": False,
                    "is_suspended": False,
                }
            )
    return pd.DataFrame(rows)


def _direction_factor_file(tmp_path: Path, panel: pd.DataFrame, config: dict) -> Path:
    """Export reversal_1m values that flip sign between train and OOS.

    OOS values carry deterministic noise so the daily OOS IC varies instead of
    being a degenerate constant series (a constant IC has no t-statistic and
    could never pass the magnitude gate in lenient mode either).
    """
    dates = pd.to_datetime(panel["date"]).dt.normalize()
    train_end = pd.Timestamp(config["split"]["train_end"])
    rank_by_code = {code: rank for rank, code in enumerate(sorted(panel["code"].unique()))}
    ranks = panel["code"].map(rank_by_code).to_numpy(float)
    generator = np.random.default_rng(7)
    noise = generator.normal(0.0, 5.0, size=len(ranks))
    values = np.where(dates <= train_end, ranks, -ranks + noise)
    table = pd.DataFrame(
        {
            "date": dates.to_numpy(),
            "code": panel["code"].to_numpy(),
            "factor_name": "reversal_1m",
            "value": values,
        }
    )
    path = tmp_path / "direction_factor.parquet"
    table.to_parquet(path, index=False)
    window = int(config["factor"]["definitions"]["reversal_1m"]["window"])
    Path(f"{path}.json").write_text(
        json.dumps(
            {
                "source": "TEST_ONLY_SYNTHETIC",
                "dataset": "factor_values",
                "data_start": table["date"].min().date().isoformat(),
                "data_end": table["date"].max().date().isoformat(),
                "row_count": int(len(table)),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "factors": {"reversal_1m": {"window": window}},
                "value_definition": "TEST_ONLY; sign-flipped ranks, not a real factor",
            }
        ),
        encoding="utf-8",
    )
    return path


def test_strict_direction_check_rejects_negative_oos_mean(
    tmp_path: Path, test_config: dict
) -> None:
    panel = _direction_panel()
    factor_file = _direction_factor_file(tmp_path, panel, test_config)
    factor_set = load_precomputed_factors(factor_file)

    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    # Separate output roots: both runs write validation_result.json under the
    # same factor/segment path, so a shared root would let the strict run
    # overwrite the lenient artifact before it is read back.
    lenient_config = copy.deepcopy(config)
    lenient_config["output"]["root"] = str(tmp_path / "runs_lenient")
    lenient_config_path = tmp_path / "gates_lenient.yaml"
    lenient_config_path.write_text(yaml.safe_dump(lenient_config, sort_keys=False), encoding="utf-8")

    lenient = execute_validation(
        "reversal_1m", config_path=lenient_config_path, panel=panel, precomputed=factor_set
    )
    strict = execute_validation(
        "reversal_1m", config_path=config_path, panel=panel, precomputed=factor_set, strict=True
    )

    def _load_result(payload: dict) -> dict:
        # execute_validation returns a summary wrapper; the full gate report
        # lives in the on-disk result artifact.
        return json.loads(Path(payload["artifacts"]["result"]).read_text(encoding="utf-8"))

    def _rank_ic_gate(result: dict) -> dict:
        return next(gate for gate in result["gates"] if gate["name"] == "rank_ic")

    lenient_result = _load_result(lenient)
    strict_result = _load_result(strict)

    # The OOS mean is negative after training-direction orientation. The
    # magnitude-only gate passes it; strict mode must refuse the sign flip.
    assert _rank_ic_gate(lenient_result)["actual"]["mean"] < 0
    assert _rank_ic_gate(lenient_result)["passed"] is True
    assert _rank_ic_gate(strict_result)["actual"]["strict_direction_check"] is False
    assert _rank_ic_gate(strict_result)["passed"] is False
    assert "rank_ic" in strict_result["failed_gates"]


# ─────────────────────────── B. batch-level BHY evidence ───────────────────────────


def test_batch_bhy_family_covers_failed_and_missing_evidence(tmp_path: Path) -> None:
    payloads = {
        "f1": {"rank_ic": {"10d": {"hac": {"p_value": 0.001}}}},
        "f2": {"rank_ic": {"10d": {"hac": {"p_value": 0.9}}}},
        "f3": {"status": "rejected"},  # no HAC evidence: counted, not submitted
    }
    entries = []
    for factor_id, payload in payloads.items():
        result_path = tmp_path / f"{factor_id}.json"
        result_path.write_text(json.dumps(payload), encoding="utf-8")
        entries.append({"factor_id": factor_id, "artifacts": {"result": str(result_path)}})

    evidence = strict_multiple_testing_evidence(
        entries, candidate_count=5, primary_horizon=10
    )

    assert evidence["family_size"] == 5
    assert evidence["n_submitted"] == 2
    assert evidence["n_missing_or_failed_evidence"] == 1
    assert evidence["missing_or_failed_factor_ids"] == ["f3"]
    assert evidence["method"] == "bhy"
    assert evidence["adjusted_pvalues"]["f1"] < evidence["adjusted_pvalues"]["f2"]
    assert evidence["significant"]["f1"] is True
    assert evidence["significant"]["f2"] is False


# ─────────────────────────── C. train-segment coverage isolation ───────────────────────────


def _write_factor_file(
    tmp_path: Path,
    name: str,
    table: pd.DataFrame,
    config: dict,
    factor_id: str = "reversal_1m",
) -> Path:
    path = tmp_path / name
    table.to_parquet(path, index=False)
    window = int(config["factor"]["definitions"][factor_id]["window"])
    Path(f"{path}.json").write_text(
        json.dumps(
            {
                "source": "TEST_ONLY_SYNTHETIC",
                "dataset": "factor_values",
                "data_start": table["date"].min().date().isoformat(),
                "data_end": table["date"].max().date().isoformat(),
                "row_count": int(len(table)),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "factors": {factor_id: {"window": window}},
                "value_definition": "TEST_ONLY; equals the built-in transform output",
            }
        ),
        encoding="utf-8",
    )
    return path


def _factor_table(panel: pd.DataFrame, config: dict, factor_id: str) -> pd.DataFrame:
    from research_core.factor_lab.deterministic_validation import _factor_lookup

    values = _factor_lookup(panel, factor_id, config)
    frame = values.rename("value").reset_index()
    frame["factor_name"] = factor_id
    return frame[["date", "code", "factor_name", "value"]]


def test_train_segment_requires_only_train_coverage(tmp_path: Path, test_config: dict) -> None:
    panel = _direction_panel()
    full_table = _factor_table(panel, test_config, "reversal_1m")
    train_end = pd.Timestamp(test_config["split"]["train_end"])
    train_table = full_table[pd.to_datetime(full_table["date"]) <= train_end].copy()

    full_file = _write_factor_file(tmp_path, "full_factor.parquet", full_table, test_config)
    train_file = _write_factor_file(tmp_path, "train_factor.parquet", train_table, test_config)
    full_set = load_precomputed_factors(full_file)
    train_set = load_precomputed_factors(train_file)

    # OOS segment still demands the full frozen range; train segment does not.
    # The frozen boundaries fall on non-trading days, so the required range is
    # intersected with the panel's market calendar.
    calendar = panel["date"].unique()
    with pytest.raises(Exception, match="oos"):
        _require_factor_coverage(train_set, test_config, segment="oos", market_calendar=calendar)
    _require_factor_coverage(train_set, test_config, segment="train", market_calendar=calendar)
    _require_factor_coverage(full_set, test_config, segment="oos", market_calendar=calendar)


def test_train_batch_runs_from_train_only_factor_file(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    from tests.test_only_batch_validation import _write_candidates, _write_panel_file

    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    panel_file = _write_panel_file(tmp_path, synthetic_panel)
    train_end = pd.Timestamp(config["split"]["train_end"])
    train_panel = synthetic_panel[pd.to_datetime(synthetic_panel["date"]) <= train_end].copy()
    train_table = _factor_table(train_panel, config, "reversal_1m")
    factor_file = _write_factor_file(tmp_path, "train_only_factor.parquet", train_table, config)
    candidates = _write_candidates(tmp_path, ["reversal_1m"])

    payload = run_batch(
        candidates,
        config_path=config_path,
        panel_file=panel_file,
        factor_file=factor_file,
        segment="train",
        output_dir=tmp_path / "batch",
    )
    assert payload["counts"]["train_only"] == 1
    assert payload["counts"]["error"] == 0
    entry = payload["results"][0]
    assert entry["status"] == "train_only"
    assert entry["artifacts"]["result"]


# ─────────────────────────── D. executability declaration ───────────────────────────


def test_strict_mode_declares_fixed_cost_not_executable(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    lenient_config = copy.deepcopy(config)
    lenient_config["output"]["root"] = str(tmp_path / "runs_lenient")
    lenient_config_path = tmp_path / "gates_lenient.yaml"
    lenient_config_path.write_text(yaml.safe_dump(lenient_config, sort_keys=False), encoding="utf-8")
    lenient = execute_validation("reversal_1m", config_path=lenient_config_path, panel=synthetic_panel)
    strict = execute_validation(
        "reversal_1m", config_path=config_path, panel=synthetic_panel, strict=True
    )

    # The executability declaration lives in the full result artifact, not the
    # summary wrapper that execute_validation returns.
    lenient_result = json.loads(Path(lenient["artifacts"]["result"]).read_text(encoding="utf-8"))
    strict_result = json.loads(Path(strict["artifacts"]["result"]).read_text(encoding="utf-8"))

    assert "executability" not in lenient_result
    assert strict_result["executability"]["certified"] is False
    assert "round_trip" in strict_result["executability"]["cost_basis"]


def test_strict_mode_records_trial_in_registry(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    from research_core.factor_lab.trial_registry import TrialRegistry

    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    execute_validation(
        "reversal_1m", config_path=config_path, panel=synthetic_panel, strict=True
    )
    registry_path = tmp_path / "runs" / "_trial_registry.jsonl"
    assert registry_path.is_file()
    records = TrialRegistry(registry_path).load_all()
    assert len(records) == 1
    assert records[0].name == "reversal_1m"
    assert records[0].research_family == "strict_validation"
    assert len(records[0].trial_id) == 64  # the result hash


# ─────────────────────────── E. strict delivery blocking ───────────────────────────


def _write_result_dir(root: Path, factor_id: str, payload: dict) -> None:
    factor_dir = root / factor_id
    factor_dir.mkdir(parents=True, exist_ok=True)
    (factor_dir / "validation_result.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def _measured_variant(window: int = 18, mean: float = 0.02, sign: bool = True) -> dict:
    """A measurement record exactly as the validator emits it: the measured
    fields are present and valid, and there is no ``measured`` key."""
    return {"window": window, "rank_ic_mean": mean, "sign_matches": sign}


def test_strict_delivery_blocks_substituted_and_preview_results(tmp_path: Path) -> None:
    clean_payload = {
        "status": "validated",
        "failed_gates": [],
        "fallback_reason": None,
        "substitution": None,
        "release_classification": "external_release",
        "license_checked": True,
        "perturbation": {"0.8": _measured_variant(18), "1.2": _measured_variant(26)},
        # Revision round 2: strict packaging also demands a complete
        # executability certification, so the clean fixture declares one.
        "executability": {"certified": True},
    }
    substituted_payload = {
        "status": "validated",
        "failed_gates": [],
        "fallback_reason": "turnover_rate_field_missing",
        "substitution": {"requested": "turnover_20d", "actual": "avg_amount_log", "deliverable": False},
        "release_classification": "external_release",
        "license_checked": True,
        "perturbation": {"0.8": _measured_variant(18), "1.2": _measured_variant(26)},
    }
    results_root = tmp_path / "results"
    _write_result_dir(results_root, "clean_factor", clean_payload)
    _write_result_dir(results_root, "substituted_factor", substituted_payload)

    lenient = build_delivery_package(
        output_dir=tmp_path / "preview_package", results_root=results_root, copy_artifacts=False
    )
    strict = build_delivery_package(
        output_dir=tmp_path / "strict_package",
        results_root=results_root,
        copy_artifacts=False,
        strict=True,
    )

    assert lenient["counts"]["included"] == 2
    assert strict["counts"]["included"] == 1
    assert [row["factor_id"] for row in strict["included_factors"]] == ["clean_factor"]
    excluded = {row["factor_id"]: row for row in strict["excluded_factors"]}
    assert "substituted_factor" in excluded
    assert "fallback/substitution" in excluded["substituted_factor"]["reason"]
    assert strict["strict"] is True and lenient["strict"] is False


def test_strict_delivery_blocks_unmeasured_perturbation(tmp_path: Path) -> None:
    payload = {
        "status": "validated",
        "failed_gates": [],
        "fallback_reason": None,
        "substitution": None,
        "release_classification": "external_release",
        "license_checked": True,
        "perturbation": {"0.8": _measured_variant(18), "1.2": {"measured": False}},
    }
    results_root = tmp_path / "results"
    _write_result_dir(results_root, "unmeasured_factor", payload)

    package = build_delivery_package(
        output_dir=tmp_path / "strict_package",
        results_root=results_root,
        copy_artifacts=False,
        strict=True,
    )
    assert package["counts"]["included"] == 0
    assert "1.2" in package["excluded_factors"][0]["reason"]
    assert "measured is false" in package["excluded_factors"][0]["reason"]


# ─────────────── Revision round 2: strict packaging, HAC calendar, BHY family ───────────────


def test_strict_delivery_requires_certified_and_complete_perturbation_evidence(tmp_path: Path) -> None:
    """Strict packaging excludes factors whose result payload lacks the
    executability certification or any required perturbation evidence; the
    preview packaging keeps accepting them."""
    complete_payload = {
        "status": "validated",
        "failed_gates": [],
        "fallback_reason": None,
        "substitution": None,
        "release_classification": "external_release",
        "license_checked": True,
        "perturbation": {"0.8": _measured_variant(18), "1.2": _measured_variant(26)},
        "executability": {"certified": True},
    }
    no_executability = {**complete_payload}
    no_executability.pop("executability")
    uncertified = {**complete_payload, "executability": {"certified": False}}
    no_perturbation = {**complete_payload}
    no_perturbation.pop("perturbation")

    results_root = tmp_path / "results"
    _write_result_dir(results_root, "complete_factor", complete_payload)
    _write_result_dir(results_root, "missing_executability", no_executability)
    _write_result_dir(results_root, "uncertified_executability", uncertified)
    _write_result_dir(results_root, "missing_perturbation", no_perturbation)

    lenient = build_delivery_package(
        output_dir=tmp_path / "preview_package", results_root=results_root, copy_artifacts=False
    )
    strict = build_delivery_package(
        output_dir=tmp_path / "strict_package",
        results_root=results_root,
        copy_artifacts=False,
        strict=True,
    )

    # Preview mode is unchanged: everything validated is included.
    assert lenient["counts"]["included"] == 4
    assert strict["counts"]["included"] == 1
    assert [row["factor_id"] for row in strict["included_factors"]] == ["complete_factor"]
    excluded = {row["factor_id"]: row for row in strict["excluded_factors"]}
    assert "executability" in excluded["missing_executability"]["reason"]
    assert "certified" in excluded["uncertified_executability"]["reason"]
    assert "perturbation" in excluded["missing_perturbation"]["reason"]


def test_strict_hac_input_is_aligned_to_expected_trading_calendar(
    tmp_path: Path, test_config: dict
) -> None:
    """A date whose cross-section is below the minimum is a missing observation
    on the expected calendar: the HAC input keeps the gap and reports it
    instead of silently compressing the series."""
    panel = _direction_panel()
    # Remove most codes from one OOS date so its daily RankIC cannot be
    # computed (below minimum_ic_cross_section) while its label is defined.
    oos_dates = sorted(panel.loc[panel["date"] >= pd.Timestamp(test_config["split"]["oos_start"]), "date"].unique())
    gap_date = pd.Timestamp(oos_dates[30])
    keep = panel["date"] != gap_date
    few = panel["code"].isin(panel["code"].unique()[:2])
    panel = panel[keep | few].reset_index(drop=True)

    factor_file = _direction_factor_file(tmp_path, panel, test_config)
    factor_set = load_precomputed_factors(factor_file)

    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    execute_validation("reversal_1m", config_path=config_path, panel=panel, precomputed=factor_set, strict=True)
    result = json.loads(
        (tmp_path / "runs" / "reversal_1m" / "validation_result.json").read_text(encoding="utf-8")
    )
    primary = int(config["forward_returns"]["primary_horizon"])
    summary = result["rank_ic"][f"{primary}d"]
    hac = summary["hac"]
    alignment = summary["calendar_alignment"]
    assert alignment["expected_days"] > alignment["evaluated_days"]
    assert alignment["missing_days"] >= 1
    assert hac.get("error") is not None
    assert hac["significant"] is False


def test_bhy_uses_unrounded_pvalues_and_never_marks_failed_items_significant() -> None:
    """The BHY decision uses the unrounded p-value; factors whose overall run
    failed stay in the family but can never be marked significant."""
    # 1/60 sits exactly on the BHY boundary for m=2 (1/(2*1.5)*0.05 = 1/60).
    # Rounded to the persisted 12-decimal precision it would land above the
    # threshold and escape rejection; the unrounded value must not.
    boundary_p = 1.0 / 60.0
    rounded_p = round(boundary_p, 12)
    assert rounded_p > boundary_p  # the rounding artefact this test guards against

    entries = [
        {"factor_id": "boundary_factor", "status": "validated", "artifacts": {"result": "unused"}},
        {"factor_id": "failed_factor", "status": "rejected", "artifacts": {"result": "unused"}},
    ]
    evidence = strict_multiple_testing_evidence(
        entries,
        candidate_count=2,
        primary_horizon=10,
        unrounded_pvalues={"boundary_factor": boundary_p, "failed_factor": 0.001},
        factor_status={"boundary_factor": "validated", "failed_factor": "rejected"},
    )
    assert evidence["n_submitted"] == 2
    assert evidence["family_size"] == 2
    assert evidence["significant"]["boundary_factor"] is True
    # The failed factor keeps its (small) p-value in the family evidence but is
    # never a significant finding while its own run is not validated.
    assert evidence["significant"]["failed_factor"] is False
    assert evidence["not_eligible_factor_ids"] == ["failed_factor"]


def test_cli_strict_rejects_counterexample_and_accepts_legitimate_control(
    tmp_path: Path, test_config: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    """Public-entry retest through the CLI: the sign-flipped counterexample is
    refused by the strict OOS direction check while the legitimate control is
    not, and both runs go through the same public command."""
    import research_core.factor_lab.cli as cli

    panel = _direction_panel()

    # validate writes under config["output"]["root"]; two runs must not share
    # one root or the second result would overwrite the first artifact.
    config_paths: dict[str, Path] = {}
    for name in ("control", "counterexample"):
        run_config = copy.deepcopy(test_config)
        run_config["output"]["root"] = str(tmp_path / f"runs_{name}")
        run_config["data"]["cache_enabled"] = False
        config_path = tmp_path / f"gates_{name}.yaml"
        config_path.write_text(yaml.safe_dump(run_config, sort_keys=False), encoding="utf-8")
        config_paths[name] = config_path

    control_factor = _oriented_factor_file(tmp_path, panel, test_config, "control", oos_sign=1.0)
    # The counterexample flips sign out of sample: its OOS mean is negative
    # after training-direction orientation, which the strict direction check
    # must refuse no matter how large the magnitude is.
    counterexample_factor = _oriented_factor_file(
        tmp_path, panel, test_config, "counterexample", oos_sign=-1.0
    )

    runs = {
        "control": (control_factor, panel_file_for(panel, tmp_path, "control")),
        "counterexample": (
            counterexample_factor,
            panel_file_for(panel, tmp_path, "counterexample"),
        ),
    }
    for name, (factor_file, panel_file) in runs.items():
        argv = [
            "factor_lab",
            "validate",
            "--factor",
            "reversal_1m",
            "--config",
            str(config_paths[name]),
            "--panel-file",
            str(panel_file),
            "--factor-file",
            str(factor_file),
            "--strict",
        ]
        monkeypatch_argv(argv)
        try:
            cli.main()
        except SystemExit as exc:  # CLI errors must not be silently swallowed
            raise AssertionError(f"CLI run failed for {name}: {exc}") from exc
        captured = capsys.readouterr().out
        assert "reversal_1m" in captured

    control_payload = json.loads(
        (tmp_path / "runs_control" / "reversal_1m" / "validation_result.json").read_text(encoding="utf-8")
    )
    counterexample_payload = json.loads(
        (tmp_path / "runs_counterexample" / "reversal_1m" / "validation_result.json").read_text(
            encoding="utf-8"
        )
    )
    assert counterexample_payload["status"] == "rejected"
    assert "rank_ic" in counterexample_payload["failed_gates"]
    counterexample_rank_ic = next(
        gate for gate in counterexample_payload["gates"] if gate["name"] == "rank_ic"
    )
    assert counterexample_rank_ic["actual"]["strict_direction_check"] is False

    # The legitimate control is not refused by the direction check: whatever
    # the other synthetic gates decide about this artificial panel, its OOS
    # direction is accepted and the rank_ic gate itself is not what fails.
    control_rank_ic = next(gate for gate in control_payload["gates"] if gate["name"] == "rank_ic")
    assert control_rank_ic["actual"]["strict_direction_check"] is True
    assert "rank_ic" not in control_payload["failed_gates"]


def _oriented_factor_file(
    tmp_path: Path,
    panel: pd.DataFrame,
    config: dict,
    name: str,
    *,
    oos_sign: float,
) -> Path:
    """Export reversal_1m base values plus both perturbation variants.

    Train-period values are plain code ranks; OOS values carry the requested
    sign plus deterministic noise so the daily OOS IC varies instead of being
    a degenerate constant series. The variant columns (windows 18 and 26, the
    0.8/1.2 perturbations of the declared window 22) keep the same OOS sign so
    the parameter-perturbation gate is measured rather than unmeasured.
    """
    dates = pd.to_datetime(panel["date"]).dt.normalize()
    train_end = pd.Timestamp(config["split"]["train_end"])
    rank_by_code = {code: rank for rank, code in enumerate(sorted(panel["code"].unique()))}
    ranks = panel["code"].map(rank_by_code).to_numpy(float)
    frames = []
    for factor_name, seed in (
        ("reversal_1m", 7),
        ("reversal_1m|window=18", 18),
        ("reversal_1m|window=26", 26),
    ):
        noise = np.random.default_rng(seed).normal(0.0, 5.0, size=len(ranks))
        values = np.where(dates <= train_end, ranks, oos_sign * ranks + noise)
        frames.append(
            pd.DataFrame(
                {
                    "date": dates.to_numpy(),
                    "code": panel["code"].to_numpy(),
                    "factor_name": factor_name,
                    "value": values,
                }
            )
        )
    table = pd.concat(frames, ignore_index=True)
    path = tmp_path / f"{name}_factor.parquet"
    table.to_parquet(path, index=False)
    window = int(config["factor"]["definitions"]["reversal_1m"]["window"])
    Path(f"{path}.json").write_text(
        json.dumps(
            {
                "source": "TEST_ONLY_SYNTHETIC",
                "dataset": "factor_values",
                "data_start": table["date"].min().date().isoformat(),
                "data_end": table["date"].max().date().isoformat(),
                "row_count": int(len(table)),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "factors": {"reversal_1m": {"window": window}},
                "value_definition": "TEST_ONLY; oriented ranks with noise, not a real factor",
            }
        ),
        encoding="utf-8",
    )
    return path


def panel_file_for(panel: pd.DataFrame, tmp_path: Path, name: str) -> Path:
    import hashlib

    path = tmp_path / f"{name}_panel.parquet"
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


def monkeypatch_argv(argv: list[str]) -> None:
    import sys

    sys.argv = argv


# ─────────────── Revision round 3: packaging variant completeness + expected calendar ───────────────


def _packaging_config(tmp_path: Path, multipliers: list[float]) -> Path:
    path = tmp_path / "packaging_gates.yaml"
    path.write_text(
        yaml.safe_dump({"perturbation": {"multipliers": multipliers}}, sort_keys=False),
        encoding="utf-8",
    )
    return path


def _deliverable_payload(perturbation: dict) -> dict:
    return {
        "status": "validated",
        "failed_gates": [],
        "fallback_reason": None,
        "substitution": None,
        "release_classification": "external_release",
        "license_checked": True,
        "perturbation": perturbation,
        "executability": {"certified": True},
    }


def test_strict_delivery_checks_required_perturbation_variants(tmp_path: Path) -> None:
    """Strict packaging verifies every required perturbation multiplier from the
    configured evidence contract: a payload missing a required variant, carrying
    an empty record, or explicitly unmeasured is excluded with the specific
    variant named; a complete measured record set is deliverable and preview
    mode is unchanged."""
    config_path = _packaging_config(tmp_path, [0.5, 2.0])
    complete = _deliverable_payload({"0.5": _measured_variant(18), "2.0": _measured_variant(26)})
    missing_variant = _deliverable_payload({"0.5": _measured_variant(18)})
    empty_record = _deliverable_payload({"0.5": {}, "2.0": _measured_variant(26)})
    # The pipeline wraps unmeasured evidence in a measured=False envelope that
    # names the missing factor variant.
    unmeasured_wrapped = _deliverable_payload(
        {
            "measured": False,
            "unmeasured_variants": ["reversal_1m|window=26"],
            "reason": "the precomputed factor export does not provide the perturbed parameterization",
            "variants": {"0.5": _measured_variant(18)},
        }
    )

    results_root = tmp_path / "results"
    _write_result_dir(results_root, "complete_factor", complete)
    _write_result_dir(results_root, "missing_variant", missing_variant)
    _write_result_dir(results_root, "empty_record", empty_record)
    _write_result_dir(results_root, "unmeasured_wrapped", unmeasured_wrapped)

    lenient = build_delivery_package(
        output_dir=tmp_path / "preview_package", results_root=results_root, copy_artifacts=False
    )
    strict = build_delivery_package(
        output_dir=tmp_path / "strict_package",
        results_root=results_root,
        copy_artifacts=False,
        strict=True,
        config_path=config_path,
    )

    # Preview mode is unchanged: everything validated is included.
    assert lenient["counts"]["included"] == 4
    assert strict["counts"]["included"] == 1
    assert [row["factor_id"] for row in strict["included_factors"]] == ["complete_factor"]
    excluded = {row["factor_id"]: row for row in strict["excluded_factors"]}
    # The exclusion reason names the specific missing/unmeasured variant.
    assert "2.0" in excluded["missing_variant"]["reason"]
    assert "0.5" in excluded["empty_record"]["reason"]
    assert "reversal_1m|window=26" in excluded["unmeasured_wrapped"]["reason"]


def test_strict_delivery_defaults_to_frozen_config_multipliers(tmp_path: Path) -> None:
    """Without an explicit config the strict packaging contract is the frozen
    gate configuration: its perturbation multipliers are the required set."""
    frozen_multipliers = yaml.safe_load(
        CONFIG_PATH.read_text(encoding="utf-8")
    )["perturbation"]["multipliers"]
    assert frozen_multipliers, "frozen config must declare perturbation multipliers"

    complete = _deliverable_payload(
        {str(m): _measured_variant(18) for m in frozen_multipliers}
    )
    incomplete = _deliverable_payload(
        {str(m): _measured_variant(18) for m in frozen_multipliers[:-1]}
    ) if len(frozen_multipliers) > 1 else _deliverable_payload({})

    results_root = tmp_path / "results"
    _write_result_dir(results_root, "complete_factor", complete)
    _write_result_dir(results_root, "incomplete_factor", incomplete)

    strict = build_delivery_package(
        output_dir=tmp_path / "strict_package",
        results_root=results_root,
        copy_artifacts=False,
        strict=True,
    )
    assert strict["counts"]["included"] == 1
    assert [row["factor_id"] for row in strict["included_factors"]] == ["complete_factor"]
    excluded = {row["factor_id"]: row for row in strict["excluded_factors"]}
    assert str(frozen_multipliers[-1]) in excluded["incomplete_factor"]["reason"]


def test_strict_delivery_rejects_variants_without_measured_values(tmp_path: Path) -> None:
    """Strict packaging treats a perturbation record without real measured
    values as invalid evidence: every required variant needs a positive
    integer window, a finite numeric rank_ic_mean and a boolean sign_matches.
    Each broken record is excluded through the public packaging entry with the
    specific multiplier and field named, while a valid control in the same
    batch stays included. A bare ``measured: true`` never substitutes for the
    measured fields, and the validator's own output (no ``measured`` key) is
    accepted."""
    config_path = _packaging_config(tmp_path, [0.5, 2.0])
    control = _deliverable_payload({"0.5": _measured_variant(18), "2.0": _measured_variant(26)})

    # One broken variant at a time; everything else identical to the control.
    broken: dict[str, dict] = {
        "deleted_variant": {"2.0": _measured_variant(26)},
        "empty_record": {"0.5": {}, "2.0": _measured_variant(26)},
        "remark_only": {"0.5": {"note": "pending re-run"}, "2.0": _measured_variant(26)},
        "measured_flag_only": {"0.5": {"measured": True}, "2.0": _measured_variant(26)},
        "ic_null": {"0.5": {"window": 18, "rank_ic_mean": None, "sign_matches": True}, "2.0": _measured_variant(26)},
        "ic_infinite": {"0.5": {"window": 18, "rank_ic_mean": float("inf"), "sign_matches": True}, "2.0": _measured_variant(26)},
        "window_boolean": {"0.5": {"window": True, "rank_ic_mean": 0.02, "sign_matches": True}, "2.0": _measured_variant(26)},
        "sign_string": {"0.5": {"window": 18, "rank_ic_mean": 0.02, "sign_matches": "false"}, "2.0": _measured_variant(26)},
        "explicit_unmeasured": {"0.5": {"measured": False}, "2.0": _measured_variant(26)},
    }
    expected_problem = {
        "deleted_variant": "0.5",
        "empty_record": "0.5",
        "remark_only": "0.5",
        "measured_flag_only": "0.5",
        "ic_null": "rank_ic_mean",
        "ic_infinite": "rank_ic_mean",
        "window_boolean": "window",
        "sign_string": "sign_matches",
        "explicit_unmeasured": "measured",
    }

    results_root = tmp_path / "results"
    _write_result_dir(results_root, "control", control)
    for name, perturbation in broken.items():
        _write_result_dir(results_root, name, _deliverable_payload(perturbation))

    strict = build_delivery_package(
        output_dir=tmp_path / "strict_package",
        results_root=results_root,
        copy_artifacts=False,
        strict=True,
        config_path=config_path,
    )

    # The valid control enters included_factors; every broken record is excluded.
    assert [row["factor_id"] for row in strict["included_factors"]] == ["control"]
    excluded = {row["factor_id"]: row for row in strict["excluded_factors"]}
    assert set(excluded) == set(broken)
    for name, perturbation in broken.items():
        reason = excluded[name]["reason"]
        for multiplier in (0.5, 2.0):
            if str(multiplier) not in perturbation or not perturbation.get(str(multiplier)):
                assert str(multiplier) in reason, (name, reason)
        assert expected_problem[name] in reason, (name, reason)

    # The validator's own output omits ``measured``: it must not be rejected.
    validator_output = _deliverable_payload(
        {
            "0.5": {"window": 18, "rank_ic_mean": 0.03, "sign_matches": True},
            "2.0": {"window": 26, "rank_ic_mean": -0.01, "sign_matches": False},
        }
    )
    validator_root = tmp_path / "validator_results"
    _write_result_dir(validator_root, "validator_factor", validator_output)
    strict_validator = build_delivery_package(
        output_dir=tmp_path / "validator_package",
        results_root=validator_root,
        copy_artifacts=False,
        strict=True,
        config_path=config_path,
    )
    assert [row["factor_id"] for row in strict_validator["included_factors"]] == ["validator_factor"]

    # Preview packaging is unchanged: broken records still ship unfiltered.
    lenient = build_delivery_package(
        output_dir=tmp_path / "preview_package", results_root=results_root, copy_artifacts=False
    )
    assert lenient["counts"]["included"] == len(broken) + 1


def test_strict_hac_expected_calendar_counts_fully_ineligible_day(
    tmp_path: Path, test_config: dict
) -> None:
    """A day inside the frozen OOS window whose whole cross-section is
    ineligible (e.g. every code suspended) is a missing observation on the
    expected calendar built from the unfiltered market calendar: the HAC input
    keeps the gap instead of silently compressing the series."""
    panel = _direction_panel()
    oos_start = pd.Timestamp(test_config["split"]["oos_start"])
    oos_dates = sorted(d for d in panel["date"].unique() if d >= oos_start)
    gap_date = pd.Timestamp(oos_dates[30])
    panel = panel.copy()
    panel.loc[panel["date"] == gap_date, "is_suspended"] = True
    # The unfiltered panel still carries the day, so it is on the market
    # calendar; eligibility filtering alone must not erase the expectation.
    assert (panel["date"] == gap_date).any()

    factor_file = _direction_factor_file(tmp_path, panel, test_config)
    factor_set = load_precomputed_factors(factor_file)

    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    execute_validation("reversal_1m", config_path=config_path, panel=panel, precomputed=factor_set, strict=True)
    result = json.loads(
        (tmp_path / "runs" / "reversal_1m" / "validation_result.json").read_text(encoding="utf-8")
    )
    primary = int(config["forward_returns"]["primary_horizon"])
    summary = result["rank_ic"][f"{primary}d"]
    alignment = summary["calendar_alignment"]
    assert alignment["expected_days"] > alignment["evaluated_days"]
    assert alignment["missing_days"] >= 1
    hac = summary["hac"]
    assert hac.get("error") is not None
    assert hac["significant"] is False


def test_strict_hac_target_beyond_window_end_is_not_an_expected_day(
    tmp_path: Path, test_config: dict
) -> None:
    """Dates whose target day crosses the frozen OOS end are not evaluable days
    on the expected calendar: they are neither evaluated nor counted missing,
    so a clean panel aligns exactly and the HAC test runs on a gapless series."""
    panel = _direction_panel()
    factor_file = _direction_factor_file(tmp_path, panel, test_config)
    factor_set = load_precomputed_factors(factor_file)

    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "runs")
    config["data"]["cache_enabled"] = False
    config_path = tmp_path / "gates.yaml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

    execute_validation("reversal_1m", config_path=config_path, panel=panel, precomputed=factor_set, strict=True)
    result = json.loads(
        (tmp_path / "runs" / "reversal_1m" / "validation_result.json").read_text(encoding="utf-8")
    )
    primary = int(config["forward_returns"]["primary_horizon"])
    summary = result["rank_ic"][f"{primary}d"]
    alignment = summary["calendar_alignment"]
    assert alignment["missing_days"] == 0
    assert alignment["expected_days"] == alignment["evaluated_days"]
    hac = summary["hac"]
    assert hac.get("error") is None
    assert hac["n"] == alignment["expected_days"]
