"""Integration tests: the official validation entry blocks Gate 0 failures.

These tests prove that ``execute_validation`` — the entry used by the
``validate`` CLI command and the batch driver — rejects submissions whose
factor expression references future data, and routes submissions with
missing or insufficient integrity evidence to ``needs_human`` instead of
letting them reach statistical evaluation.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pandas as pd
import pytest
import yaml

from research_core.factor_lab.deterministic_validation import execute_validation

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = REPO_ROOT / "configs" / "validation_gates.yaml"

LOOKAHEAD_EXPRESSION = "Ref(Ref($close, 1), -2) / $close - 1"


def _config_in_tmp(tmp_path: Path, test_config: dict) -> Path:
    config = copy.deepcopy(test_config)
    config["output"]["root"] = str(tmp_path / "gate0_runs")
    config["data"]["cache_enabled"] = False
    path = tmp_path / "gate0_gates.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def test_lookahead_submission_is_rejected_before_statistics(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    config_path = _config_in_tmp(tmp_path, test_config)

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_expression=LOOKAHEAD_EXPRESSION,
    )

    assert result["status"] == "rejected"
    assert "gate0_data_integrity" in result["failed_gates"]
    assert result["integrity"]["status"] == "fail"
    fragments = [
        issue["details"]["fragment"]
        for issue in result["integrity"]["issues"]
        if issue["code"] == "LOOKAHEAD_EXPRESSION"
    ]
    assert "Ref(Ref($close, 1), -2)" in fragments
    # The rejected payload is persisted for audit; no statistical run happened.
    # The rejection carries its result artifact so batch callers can hash and
    # summarize it (contract correction: rejection is a first-class outcome,
    # never a batch "error"). No manifest exists because no statistics ran.
    assert Path(result["artifacts"]["result"]).is_file()
    persisted = json.loads(Path(result["artifacts"]["result"]).read_text(encoding="utf-8"))
    assert persisted["status"] == "rejected"
    assert "manifest" not in result["artifacts"] or result["artifacts"]["manifest"] is None
    assert result["reason"] == "Gate 0 data-integrity check failed"


def test_missing_required_evidence_routes_to_needs_human(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    config_path = _config_in_tmp(tmp_path, test_config)

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_required=True,
    )

    assert result["status"] == "needs_human"
    assert "Gate 0" in result["reason"]
    assert result["integrity"]["status"] == "not_applicable"
    needs_human = json.loads(Path(result["artifact"]).read_text(encoding="utf-8"))
    assert needs_human["status"] == "needs_human"


def test_pit_violation_submission_is_rejected(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    config_path = _config_in_tmp(tmp_path, test_config)
    # Announcement dated AFTER the panel's first as-of dates: any factor row
    # before 2014-06-01 uses not-yet-announced data.
    announcement_df = pd.DataFrame(
        {
            "code": synthetic_panel["code"].unique(),
            "announcement_date": pd.Timestamp("2014-06-01"),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        announcement_df=announcement_df,
    )

    assert result["status"] == "rejected"
    assert "gate0_data_integrity" in result["failed_gates"]
    codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_VIOLATION" in codes


def test_clean_evidence_lets_validation_proceed(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    config_path = _config_in_tmp(tmp_path, test_config)
    # All announcements known before the panel starts: Gate 0 passes and the
    # run continues into statistical evaluation.
    announcement_df = pd.DataFrame(
        {
            "code": synthetic_panel["code"].unique(),
            "announcement_date": pd.Timestamp("2013-12-31"),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        announcement_df=announcement_df,
    )

    assert result["status"] in {"validated", "rejected"}
    assert "gate0_data_integrity" not in result.get("failed_gates", [])
    assert result["manifest"]["gate0_data_integrity"]["status"] == "pass"


def test_default_call_without_integrity_inputs_is_unchanged(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    config_path = _config_in_tmp(tmp_path, test_config)

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
    )

    assert result["status"] in {"validated", "rejected", "needs_human"}
    assert "gate0_data_integrity" not in result.get("failed_gates", [])
    assert "gate0_data_integrity" not in result["manifest"]


def test_factor_df_only_still_triggers_gate0(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """Passing only ``integrity_factor_df`` must still run Gate 0.

    Regression: the entry previously checked only expression/announcement/
    universe/delisted inputs, so a caller supplying just the factor PIT table
    silently skipped Gate 0 entirely.
    """
    config_path = _config_in_tmp(tmp_path, test_config)
    pit_factor_df = synthetic_panel.rename(columns={"date": "as_of_date"})[
        ["as_of_date", "code"]
    ].head(50)

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_factor_df=pit_factor_df,
    )

    assert result["status"] == "needs_human"
    assert "Gate 0" in result["reason"]
    assert result["integrity"]["status"] == "insufficient_evidence"
    codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_EVIDENCE_MISSING" in codes
    needs_human = json.loads(Path(result["artifact"]).read_text(encoding="utf-8"))
    assert needs_human["status"] == "needs_human"


def test_ambiguous_announcements_route_to_needs_human(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """Same stock with two announcements and no version column: the factor
    row's announcement cannot be uniquely located -> needs_human, and the
    later announcement must NOT be judged as a look-ahead violation."""
    config_path = _config_in_tmp(tmp_path, test_config)
    codes = synthetic_panel["code"].unique()
    announcement_df = pd.DataFrame(
        {
            "code": list(codes) + list(codes),
            "announcement_date": pd.to_datetime(
                ["2013-12-31"] * len(codes) + ["2014-06-01"] * len(codes)
            ),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        announcement_df=announcement_df,
    )

    assert result["status"] == "needs_human"
    assert result["integrity"]["status"] == "insufficient_evidence"
    issue_codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_AMBIGUOUS_ANNOUNCEMENT" in issue_codes
    assert "PIT_VIOLATION" not in issue_codes


def test_zero_row_factor_evidence_routes_to_needs_human(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """PIT requested with a zero-row factor evidence table: the official
    entry must route to needs_human (insufficient evidence), never proceed
    as a clean pass."""
    config_path = _config_in_tmp(tmp_path, test_config)
    empty_factor_df = pd.DataFrame(columns=["as_of_date", "code"])

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_factor_df=empty_factor_df,
    )

    assert result["status"] == "needs_human"
    assert result["integrity"]["status"] == "insufficient_evidence"
    codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_EVIDENCE_MISSING" in codes


def test_unreferenced_duplicate_announcements_keep_rejection(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """Factor A explicitly uses a future announcement; duplicate
    announcements for unreferenced code B must not downgrade the rejection
    to needs_human — the submission stays rejected with PIT_VIOLATION."""
    config_path = _config_in_tmp(tmp_path, test_config)
    pit_factor_df = pd.DataFrame(
        {"as_of_date": [pd.Timestamp("2014-01-10")], "code": [synthetic_panel["code"].iloc[0]]}
    )
    announcement_df = pd.DataFrame(
        {
            "code": [synthetic_panel["code"].iloc[0], "999999", "999999"],
            "announcement_date": pd.to_datetime(
                ["2014-06-01", "2013-01-01", "2013-06-01"]
            ),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_factor_df=pit_factor_df,
        announcement_df=announcement_df,
    )

    assert result["status"] == "rejected"
    assert "gate0_data_integrity" in result["failed_gates"]
    issue_codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_VIOLATION" in issue_codes
    assert "PIT_AMBIGUOUS_ANNOUNCEMENT" not in issue_codes


def test_invalid_rows_only_route_to_needs_human(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """Factor evidence rows with empty keys or missing/unparseable as-of
    dates cannot be verified: the official entry must route to needs_human
    (insufficient evidence), never proceed as a clean pass."""
    config_path = _config_in_tmp(tmp_path, test_config)
    bad_factor_df = pd.DataFrame(
        {
            "as_of_date": ["2024-01-01", None, "not-a-date"],
            "code": ["", synthetic_panel["code"].iloc[0], "000002.SZ"],
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": [synthetic_panel["code"].iloc[0], "000002.SZ"],
            "announcement_date": pd.to_datetime(["2013-12-31", "2013-12-31"]),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_factor_df=bad_factor_df,
        announcement_df=announcement_df,
    )

    assert result["status"] == "needs_human"
    assert result["integrity"]["status"] == "insufficient_evidence"
    codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_INVALID_INPUT_ROWS" in codes


def test_invalid_rows_with_violation_stay_rejected(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """Bad rows coexisting with an explicit look-ahead row: the official
    entry stays rejected and preserves BOTH issue types."""
    config_path = _config_in_tmp(tmp_path, test_config)
    first_code = synthetic_panel["code"].iloc[0]
    bad_factor_df = pd.DataFrame(
        {
            "as_of_date": ["2024-01-01", pd.Timestamp("2014-01-10"), None],
            "code": ["", first_code, "000002.SZ"],
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": [first_code, "000002.SZ"],
            # first_code announced AFTER its as_of date -> look-ahead.
            "announcement_date": pd.to_datetime(["2014-06-01", "2013-12-31"]),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_factor_df=bad_factor_df,
        announcement_df=announcement_df,
    )

    assert result["status"] == "rejected"
    assert "gate0_data_integrity" in result["failed_gates"]
    codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_INVALID_INPUT_ROWS" in codes
    assert "PIT_VIOLATION" in codes


@pytest.mark.parametrize(
    "bad_ann_date", [None, pd.NaT, "", "   ", "not-a-date"]
)
def test_unparseable_announcement_date_routes_to_needs_human(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict, bad_ann_date
) -> None:
    """Announcement dates that cannot be parsed are missing evidence: the
    official entry must route to needs_human with a locatable issue, never
    raise and never treat the row as verified."""
    config_path = _config_in_tmp(tmp_path, test_config)
    first_code = synthetic_panel["code"].iloc[0]
    pit_factor_df = pd.DataFrame(
        {"as_of_date": [pd.Timestamp("2014-01-10")], "code": [first_code]}
    )
    announcement_df = pd.DataFrame(
        {
            "code": [first_code],
            "announcement_date": pd.Series([bad_ann_date], dtype=object),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_factor_df=pit_factor_df,
        announcement_df=announcement_df,
    )

    assert result["status"] == "needs_human"
    assert result["integrity"]["status"] == "insufficient_evidence"
    codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_MISSING_ANNOUNCEMENT" in codes
    missing = next(
        issue for issue in result["integrity"]["issues"]
        if issue["code"] == "PIT_MISSING_ANNOUNCEMENT"
    )
    assert str(bad_ann_date) in [
        str(v) for v in missing["details"]["announcement_date_values"]
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_bad_announcement_date_with_lookahead_stays_rejected_both_orders(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict, reverse: bool
) -> None:
    """One unparseable announcement date + one explicit look-ahead record:
    BOTH row orders stay rejected with the missing-evidence issue and
    PIT_VIOLATION preserved."""
    config_path = _config_in_tmp(tmp_path, test_config)
    first_code = synthetic_panel["code"].iloc[0]
    pit_factor_df = pd.DataFrame(
        {
            "as_of_date": [pd.Timestamp("2014-01-10"), pd.Timestamp("2014-01-10")],
            "code": ["BADCODE", first_code],
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["BADCODE", first_code],
            # first_code announced AFTER its as_of date -> look-ahead.
            "announcement_date": pd.Series(
                ["not-a-date", "2014-06-01"], dtype=object
            ),
        }
    )
    if reverse:
        pit_factor_df = pit_factor_df.iloc[::-1].reset_index(drop=True)
        announcement_df = announcement_df.iloc[::-1].reset_index(drop=True)

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        integrity_factor_df=pit_factor_df,
        announcement_df=announcement_df,
    )

    assert result["status"] == "rejected"
    assert "gate0_data_integrity" in result["failed_gates"]
    codes = {issue["code"] for issue in result["integrity"]["issues"]}
    assert "PIT_MISSING_ANNOUNCEMENT" in codes
    assert "PIT_VIOLATION" in codes


def test_announcement_on_or_before_as_of_lets_statistics_run(
    tmp_path: Path, synthetic_panel: pd.DataFrame, test_config: dict
) -> None:
    """Announcements on or before the as-of dates: Gate 0 passes and the run
    continues into statistical evaluation (not gate0-blocked, not
    needs_human). The overall verdict is NOT asserted — later gates decide."""
    config_path = _config_in_tmp(tmp_path, test_config)
    announcement_df = pd.DataFrame(
        {
            "code": synthetic_panel["code"].unique(),
            "announcement_date": pd.Timestamp("2013-12-31"),
        }
    )

    result = execute_validation(
        "turnover_20d",
        config_path=config_path,
        panel=synthetic_panel,
        announcement_df=announcement_df,
    )

    assert result["status"] != "needs_human"
    assert "gate0_data_integrity" not in result.get("failed_gates", [])
