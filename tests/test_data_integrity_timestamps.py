"""Tests for the four-timestamp contract in Gate 0 (publish/announce/visible/available)."""

from __future__ import annotations

import pandas as pd

from research_core.factor_lab.data_integrity import (
    STATUS_FAIL,
    STATUS_PASS,
    check_timestamp_alignment,
    pit_anchor_column,
    run_integrity_checks,
)


def _good_timestamp_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "source": ["kline_1d", "fundamental_q"],
            "publish_date": pd.to_datetime(["2024-01-05", "2024-04-01"]),
            "announcement_date": pd.to_datetime(["2024-01-06", "2024-04-02"]),
            "visible_date": pd.to_datetime(["2024-01-07", "2024-04-03"]),
            "available_date": pd.to_datetime(["2024-01-08", "2024-04-04"]),
        }
    )


def test_aligned_timestamps_pass():
    issues, evidence_ok = check_timestamp_alignment(_good_timestamp_df())
    assert evidence_ok is True
    assert issues == []


def test_order_inversion_is_blocker():
    df = _good_timestamp_df()
    # available_date earlier than announcement_date: anchor untrustworthy.
    df.loc[1, "available_date"] = pd.Timestamp("2024-03-30")
    issues, evidence_ok = check_timestamp_alignment(df)
    codes = {i.code for i in issues}
    assert "TIMESTAMP_ORDER_VIOLATION" in codes
    blocker = next(i for i in issues if i.code == "TIMESTAMP_ORDER_VIOLATION")
    assert blocker.severity == "blocker"
    assert blocker.details["n_rows"] == 1
    # Ordering violation alone must not downgrade evidence sufficiency.
    assert evidence_ok is True


def test_missing_column_is_insufficient_evidence():
    df = _good_timestamp_df().drop(columns=["visible_date"])
    issues, evidence_ok = check_timestamp_alignment(df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "TIMESTAMPS_INCOMPLETE" in codes
    incomplete = next(i for i in issues if i.code == "TIMESTAMPS_INCOMPLETE")
    assert incomplete.severity == "warning"
    assert incomplete.details["missing_columns"] == ["visible_date"]


def test_unparseable_timestamp_is_warning_and_excluded():
    df = _good_timestamp_df().astype({"visible_date": object})
    df.loc[0, "visible_date"] = "not-a-date"
    issues, evidence_ok = check_timestamp_alignment(df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "TIMESTAMPS_UNPARSEABLE" in codes
    unparseable = next(i for i in issues if i.code == "TIMESTAMPS_UNPARSEABLE")
    assert unparseable.details["n_bad_rows"] == 1
    # The bad row must not be counted as an ordering violation.
    assert "TIMESTAMP_ORDER_VIOLATION" not in codes


def test_missing_table_is_insufficient_evidence():
    issues, evidence_ok = check_timestamp_alignment(None)
    assert evidence_ok is False
    assert issues[0].code == "TIMESTAMPS_EVIDENCE_MISSING"
    assert issues[0].severity == "warning"
    issues, evidence_ok = check_timestamp_alignment(pd.DataFrame())
    assert evidence_ok is False


def test_pit_anchor_prefers_most_conservative():
    df_full = _good_timestamp_df()
    assert pit_anchor_column(df_full) == "available_date"
    df_partial = df_full.drop(columns=["available_date", "visible_date"])
    assert pit_anchor_column(df_partial) == "announcement_date"
    assert pit_anchor_column(df_full.drop(columns=list(df_full.columns[1:]))) is None
    assert pit_anchor_column(None) is None


def test_run_integrity_checks_integrates_timestamp_blocker():
    report = run_integrity_checks(
        "bad_factor",
        timestamp_df=_bad_timestamp_df_for_integration(),
    )
    assert report.status == STATUS_FAIL
    assert not report.passed
    assert any(i.code == "TIMESTAMP_ORDER_VIOLATION" for i in report.issues)


def test_run_integrity_checks_passes_with_good_timestamps():
    report = run_integrity_checks(
        "good_factor",
        timestamp_df=_good_timestamp_df(),
    )
    assert report.status == STATUS_PASS
    assert report.passed


def _bad_timestamp_df_for_integration() -> pd.DataFrame:
    df = _good_timestamp_df()
    df.loc[0, "announcement_date"] = pd.Timestamp("2024-02-01")
    return df
