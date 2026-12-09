"""Tests for research_core.factor_lab.data_integrity (Gate 0)."""

from __future__ import annotations

import pandas as pd

from research_core.factor_lab.data_integrity import (
    check_lookahead_expression,
    check_point_in_time,
    check_survivorship,
    run_integrity_checks,
)


def test_negative_ref_is_blocked():
    issues = check_lookahead_expression("Ref($close, -5) / $close - 1")
    assert len(issues) == 1
    assert issues[0].code == "LOOKAHEAD_EXPRESSION"
    assert issues[0].severity == "blocker"


def test_positive_ref_is_allowed():
    assert check_lookahead_expression("Ref($close, 5) / $close - 1") == []


def test_pit_violation_detected():
    factor_df = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "as_of_date": pd.to_datetime(["2024-01-10", "2024-01-10"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "announcement_date": pd.to_datetime(
                ["2024-01-05", "2024-01-20"]  # 000002 announced later
            ),
        }
    )
    issues = check_point_in_time(factor_df, announcement_df)
    codes = {i.code for i in issues}
    assert "PIT_VIOLATION" in codes
    blocker = next(i for i in issues if i.code == "PIT_VIOLATION")
    assert blocker.severity == "blocker"
    assert blocker.details["n_rows"] == 1


def test_pit_ok_when_announced_before():
    factor_df = pd.DataFrame(
        {"code": ["000001"], "as_of_date": pd.to_datetime(["2024-02-01"])}
    )
    announcement_df = pd.DataFrame(
        {"code": ["000001"], "announcement_date": pd.to_datetime(["2024-01-05"])}
    )
    assert check_point_in_time(factor_df, announcement_df) == []


def test_survivorship_gap_detected():
    issues = check_survivorship({"000001", "000002"}, {"000003"})
    assert len(issues) == 1
    assert issues[0].code == "SURVIVORSHIP_GAP"
    assert issues[0].severity == "blocker"


def test_report_passes_when_clean():
    report = run_integrity_checks(
        "clean_factor",
        expression="Ref($close, 20) / $close - 1",
        universe_codes={"000001"},
        delisted_codes=set(),
    )
    assert report.passed
    assert report.issues == []


def test_report_fails_on_any_blocker():
    report = run_integrity_checks(
        "bad_factor",
        expression="Ref($close, -1)",
        universe_codes={"000001"},
        delisted_codes={"600000"},
    )
    assert not report.passed
    assert len(report.blockers) == 2
