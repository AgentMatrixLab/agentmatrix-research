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


# ── Round 6: factor rows must link to a concrete available timestamp ────────

from research_core.factor_lab.data_integrity import (  # noqa: E402
    STATUS_INSUFFICIENT_EVIDENCE,
    check_factor_timestamp_alignment,
)


def _ts_one_source(version=None) -> pd.DataFrame:
    d = {
        "source": ["kline_1d"],
        "publish_date": pd.to_datetime(["2024-01-01"]),
        "announcement_date": pd.to_datetime(["2024-01-02"]),
        "visible_date": pd.to_datetime(["2024-01-03"]),
        "available_date": pd.to_datetime(["2024-01-08"]),
    }
    if version is not None:
        d["announcement_version"] = [version]
    return pd.DataFrame(d)


def _factor_rows(as_of, source="kline_1d"):
    return pd.DataFrame(
        {
            "code": ["000001"],
            "source": [source],
            "as_of_date": pd.to_datetime([as_of]),
        }
    )


def test_use_before_available_is_fail_with_locatable_issue():
    report = run_integrity_checks(
        "f", factor_df=_factor_rows("2024-01-04"), timestamp_df=_ts_one_source()
    )
    assert report.status == STATUS_FAIL
    violation = next(
        i for i in report.issues if i.code == "TIMESTAMP_ANCHOR_VIOLATION"
    )
    assert violation.severity == "blocker"
    assert violation.details["first_rows"][0]["as_of_date"] == "2024-01-04"
    assert violation.details["first_rows"][0]["available_date"] == "2024-01-08"


def test_use_on_available_date_passes_timestamp_check():
    issues, ok = check_factor_timestamp_alignment(
        _factor_rows("2024-01-08"), _ts_one_source()
    )
    assert ok is True
    assert issues == []
    report = run_integrity_checks(
        "f",
        factor_df=_factor_rows("2024-01-08"),
        announcement_df=pd.DataFrame(
            {"code": ["000001"], "announcement_date": pd.to_datetime(["2024-01-02"])}
        ),
        timestamp_df=_ts_one_source(),
    )
    assert report.status == STATUS_PASS


def test_missing_linkage_is_insufficient_evidence():
    issues, ok = check_factor_timestamp_alignment(
        _factor_rows("2024-01-08", source="other_src"), _ts_one_source()
    )
    assert ok is False
    assert any(i.code == "TIMESTAMP_LINKAGE_MISSING" for i in issues)
    report = run_integrity_checks(
        "f", factor_df=_factor_rows("2024-01-08", source="other_src"), timestamp_df=_ts_one_source()
    )
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE


def test_ambiguous_linkage_is_insufficient_evidence():
    ts = pd.concat([_ts_one_source(), _ts_one_source().assign(available_date=pd.Timestamp("2024-01-09"))], ignore_index=True)
    issues, ok = check_factor_timestamp_alignment(_factor_rows("2024-01-08"), ts)
    assert ok is False
    ambiguous = next(i for i in issues if i.code == "TIMESTAMP_LINKAGE_AMBIGUOUS")
    assert ambiguous.severity == "warning"
    assert ambiguous.details["examples"][0]["n_matches"] == 2


def test_identical_duplicate_evidence_rows_are_not_ambiguous():
    ts = pd.concat([_ts_one_source(), _ts_one_source()], ignore_index=True)
    issues, ok = check_factor_timestamp_alignment(_factor_rows("2024-01-08"), ts)
    assert ok is True
    assert issues == []


def test_missing_available_date_is_insufficient_evidence():
    ts = _ts_one_source()
    ts.loc[0, "available_date"] = pd.NaT
    issues, ok = check_factor_timestamp_alignment(_factor_rows("2024-01-08"), ts)
    assert ok is False
    assert any(i.code == "TIMESTAMP_ANCHOR_MISSING" for i in issues)


def test_no_shared_key_columns_is_insufficient_evidence():
    factor_df = pd.DataFrame({"code": ["000001"], "as_of_date": pd.to_datetime(["2024-01-08"])})
    issues, ok = check_factor_timestamp_alignment(factor_df, _ts_one_source())
    assert ok is False
    assert any(i.code == "TIMESTAMP_LINKAGE_MISSING" for i in issues)


def test_inversion_with_missing_visible_still_blocker():
    ts = pd.DataFrame(
        {
            "source": ["kline_1d"],
            "publish_date": pd.to_datetime(["2024-01-05"]),
            "announcement_date": pd.to_datetime(["2024-01-02"]),
            "visible_date": pd.to_datetime([pd.NaT]),
            "available_date": pd.to_datetime(["2024-01-08"]),
        }
    )
    report = run_integrity_checks(
        "f", factor_df=_factor_rows("2024-01-08"), timestamp_df=ts
    )
    assert report.status == STATUS_FAIL
    codes = {(i.code, i.severity) for i in report.issues}
    assert ("TIMESTAMPS_UNPARSEABLE", "warning") in codes
    assert ("TIMESTAMP_ORDER_VIOLATION", "blocker") in codes


def test_mixed_rows_and_swapped_order_same_conclusion():
    ts = pd.DataFrame(
        {
            "source": ["kline_1d", "kline_ok"],
            "publish_date": pd.to_datetime(["2024-01-05", "2024-01-01"]),
            "announcement_date": pd.to_datetime(["2024-01-02", "2024-01-02"]),
            "visible_date": pd.to_datetime([pd.NaT, "2024-01-03"]),
            "available_date": pd.to_datetime(["2024-01-08", "2024-01-08"]),
        }
    )
    factor_df = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "source": ["kline_ok", "kline_1d"],
            "as_of_date": pd.to_datetime(["2024-01-08", "2024-01-08"]),
        }
    )
    r1 = run_integrity_checks("f", factor_df=factor_df, timestamp_df=ts)
    r2 = run_integrity_checks(
        "f",
        factor_df=factor_df.iloc[::-1].reset_index(drop=True),
        timestamp_df=ts.iloc[::-1].reset_index(drop=True),
    )
    assert r1.status == r2.status == STATUS_FAIL
    assert {i.code for i in r1.issues} == {i.code for i in r2.issues}


def test_old_path_unchanged_without_timestamp_df():
    report = run_integrity_checks(
        "f",
        factor_df=_factor_rows("2024-01-08"),
        announcement_df=pd.DataFrame(
            {"code": ["000001"], "announcement_date": pd.to_datetime(["2024-01-02"])}
        ),
    )
    assert report.status == STATUS_PASS


# ── Round 7: evidence boundaries in the composite entry ─────────────────────

from research_core.factor_lab.data_integrity import (  # noqa: E402
    check_factor_timestamp_alignment,
)


def _ann_v2() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "code": ["000001"],
            "announcement_version": ["v2"],
            "announcement_date": pd.to_datetime(["2024-01-02"]),
        }
    )


def _factor_rows_version(as_of, version=None):
    d = {
        "code": ["000001"],
        "source": ["kline_1d"],
        "as_of_date": pd.to_datetime([as_of]),
    }
    if version is not None:
        d["announcement_version"] = [version]
    return pd.DataFrame(d)


# Item 1: a missing required column must not crash the composite entry.
def test_missing_available_date_column_is_structured_insufficient():
    ts = _ts_one_source().drop(columns=["available_date"])
    report = run_integrity_checks("f", factor_df=_factor_rows("2024-01-08"), timestamp_df=ts)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    issue = next(i for i in report.issues if i.code == "TIMESTAMP_COLUMN_MISSING")
    assert issue.severity == "warning"
    assert issue.details["missing_columns"] == [{"side": "timestamp", "column": "available_date"}]


def test_missing_as_of_date_column_is_structured_insufficient():
    factor_df = _factor_rows("2024-01-08").drop(columns=["as_of_date"])
    report = run_integrity_checks("f", factor_df=factor_df, timestamp_df=_ts_one_source())
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    issue = next(i for i in report.issues if i.code == "TIMESTAMP_COLUMN_MISSING")
    assert issue.details["missing_columns"] == [{"side": "factor", "column": "as_of_date"}]


def test_missing_column_with_pit_violation_still_fails():
    ts = _ts_one_source().drop(columns=["available_date"])
    bad = pd.DataFrame(
        {
            "code": ["000001"],
            "announcement_date": pd.to_datetime(["2024-01-02"]),
        }
    )
    factor_df = pd.DataFrame(
        {
            "code": ["000001"],
            "as_of_date": pd.to_datetime(["2024-01-08"]),
            # Look-ahead: factor references a future announcement.
            "factor_value": [1.0],
        }
    )
    report = run_integrity_checks(
        "f",
        expression="Ref($close, -1)",
        factor_df=factor_df,
        announcement_df=bad,
        timestamp_df=ts,
    )
    assert report.status == STATUS_FAIL
    codes = {i.code for i in report.issues}
    assert "TIMESTAMP_COLUMN_MISSING" in codes


# Item 2: a declared version the evidence table cannot prove is missing evidence.
def test_declared_version_without_evidence_identity_is_insufficient():
    report = run_integrity_checks(
        "f",
        factor_df=_factor_rows_version("2024-01-08", version="v2"),
        announcement_df=_ann_v2(),
        timestamp_df=_ts_one_source(),
    )
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    issue = next(i for i in report.issues if i.code == "TIMESTAMP_IDENTITY_UNPROVABLE")
    assert issue.severity == "warning"
    assert "announcement_version" in issue.details["declared_keys"]


def test_matching_version_evidence_is_verifiable():
    report = run_integrity_checks(
        "f",
        factor_df=_factor_rows_version("2024-01-08", version="v2"),
        announcement_df=_ann_v2(),
        timestamp_df=_ts_one_source(version="v2"),
    )
    assert report.status == STATUS_PASS


def test_version_mismatch_and_empty_value_stay_insufficient():
    for bad_version in ["v1", ""]:
        report = run_integrity_checks(
            "f",
            factor_df=_factor_rows_version("2024-01-08", version="v2"),
            announcement_df=_ann_v2(),
            timestamp_df=_ts_one_source(version=bad_version),
        )
        assert report.status == STATUS_INSUFFICIENT_EVIDENCE
        assert any(
            i.code in ("TIMESTAMP_LINKAGE_MISSING", "TIMESTAMP_IDENTITY_UNPROVABLE")
            for i in report.issues
        )


def test_multiple_versions_without_declaration_stay_ambiguous():
    ts = pd.concat(
        [_ts_one_source(version="v1"), _ts_one_source(version="v2")], ignore_index=True
    )
    report = run_integrity_checks(
        "f",
        factor_df=_factor_rows_version("2024-01-08"),
        announcement_df=pd.DataFrame(
            {"code": ["000001"], "announcement_date": pd.to_datetime(["2024-01-02"])}
        ),
        timestamp_df=ts,
    )
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert any(i.code == "TIMESTAMP_LINKAGE_AMBIGUOUS" for i in report.issues)


def test_no_version_declared_on_either_side_keeps_legal_path():
    report = run_integrity_checks(
        "f",
        factor_df=_factor_rows_version("2024-01-08"),
        announcement_df=pd.DataFrame(
            {"code": ["000001"], "announcement_date": pd.to_datetime(["2024-01-02"])}
        ),
        timestamp_df=_ts_one_source(),
    )
    assert report.status == STATUS_PASS


def test_explicit_version_col_at_composite_entry_respects_constraint():
    report = run_integrity_checks(
        "f",
        factor_df=_factor_rows_version("2024-01-08", version="v2"),
        announcement_df=_ann_v2(),
        version_col="announcement_version",
        timestamp_df=_ts_one_source(),
    )
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert any(i.code == "TIMESTAMP_IDENTITY_UNPROVABLE" for i in report.issues)


# Item 3: every pair of known timestamps must respect the declared order.
def test_non_adjacent_inversion_with_missing_announce_is_blocker():
    ts = pd.DataFrame(
        {
            "source": ["kline_1d"],
            "publish_date": pd.to_datetime(["2024-01-05"]),
            "announcement_date": pd.to_datetime([pd.NaT]),
            "visible_date": pd.to_datetime(["2024-01-03"]),
            "available_date": pd.to_datetime(["2024-01-04"]),
        }
    )
    report = run_integrity_checks("f", factor_df=_factor_rows("2024-01-04"), timestamp_df=ts)
    assert report.status == STATUS_FAIL
    codes = [(i.code, i.severity) for i in report.issues]
    assert ("TIMESTAMPS_UNPARSEABLE", "warning") in codes
    assert ("TIMESTAMP_ORDER_VIOLATION", "blocker") in codes
    # The inversion between publish and visible must be reported even
    # though announcement_date (the adjacent column) is missing.
    pairs = {
        (i.details["earlier_column"], i.details["later_column"])
        for i in report.issues
        if i.code == "TIMESTAMP_ORDER_VIOLATION"
    }
    assert ("publish_date", "visible_date") in pairs


def test_legal_order_with_missing_announce_is_not_inversion():
    ts = pd.DataFrame(
        {
            "source": ["kline_1d"],
            "publish_date": pd.to_datetime(["2024-01-01"]),
            "announcement_date": pd.to_datetime([pd.NaT]),
            "visible_date": pd.to_datetime(["2024-01-03"]),
            "available_date": pd.to_datetime(["2024-01-04"]),
        }
    )
    report = run_integrity_checks("f", factor_df=_factor_rows("2024-01-04"), timestamp_df=ts)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert not any(i.code == "TIMESTAMP_ORDER_VIOLATION" for i in report.issues)


def test_missing_column_and_missing_value_same_ordering_principle():
    # A missing column behaves like an all-missing value column: the
    # remaining known pairs are still compared, no false inversion.
    ts_no_col = _good_timestamp_df().drop(columns=["announcement_date"])
    ts_no_val = _good_timestamp_df().copy()
    ts_no_val.loc[:, "announcement_date"] = pd.NaT
    r_col = run_integrity_checks("f", factor_df=_factor_rows("2024-01-08"), timestamp_df=ts_no_col)
    r_val = run_integrity_checks("f", factor_df=_factor_rows("2024-01-08"), timestamp_df=ts_no_val)
    assert r_col.status == r_val.status == STATUS_INSUFFICIENT_EVIDENCE
    assert not any(i.code == "TIMESTAMP_ORDER_VIOLATION" for i in r_col.issues)
    assert not any(i.code == "TIMESTAMP_ORDER_VIOLATION" for i in r_val.issues)


def test_mixed_rows_and_swapped_order_keep_blockers():
    ts = pd.DataFrame(
        {
            "source": ["kline_1d", "kline_ok"],
            "publish_date": pd.to_datetime(["2024-01-05", "2024-01-01"]),
            "announcement_date": pd.to_datetime([pd.NaT, "2024-01-02"]),
            "visible_date": pd.to_datetime(["2024-01-03", "2024-01-03"]),
            "available_date": pd.to_datetime(["2024-01-04", "2024-01-08"]),
        }
    )
    factor_df = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "source": ["kline_ok", "kline_1d"],
            "as_of_date": pd.to_datetime(["2024-01-08", "2024-01-04"]),
        }
    )
    r1 = run_integrity_checks("f", factor_df=factor_df, timestamp_df=ts)
    r2 = run_integrity_checks(
        "f",
        factor_df=factor_df.iloc[::-1].reset_index(drop=True),
        timestamp_df=ts.iloc[::-1].reset_index(drop=True),
    )
    assert r1.status == r2.status == STATUS_FAIL
    assert {i.code for i in r1.issues} == {i.code for i in r2.issues}
    assert any(i.code == "TIMESTAMP_ORDER_VIOLATION" for i in r1.issues)


# ── Round 8: PIT missing-column handling at the multi-input entry ────────────

from research_core.factor_lab.data_integrity import (  # noqa: E402
    STATUS_INSUFFICIENT_EVIDENCE as _SIE,
)

_R8_ANN = pd.DataFrame(
    {
        "code": ["A"],
        "announcement_version": ["v2"],
        "announcement_date": pd.to_datetime(["2024-01-02"]),
    }
)


def _r8_ts(publish, ann, visible, available):
    return pd.DataFrame(
        {
            "code": ["A"],
            "announcement_version": ["v2"],
            "publish_date": pd.to_datetime([publish]),
            "announcement_date": pd.to_datetime([ann]),
            "visible_date": pd.to_datetime([visible]),
            "available_date": pd.to_datetime([available]),
        }
    )


_R8_FACTOR_NO_DATE = pd.DataFrame(
    {"code": ["A"], "announcement_version": ["v2"]}
)
_R8_FACTOR_OK = pd.DataFrame(
    {"code": ["A"], "announcement_version": ["v2"], "as_of_date": pd.to_datetime(["2024-01-08"])}
)


def test_pit_missing_factor_column_structured_not_keyerror():
    # Three tables together, factor_df missing as_of_date entirely: the
    # composite entry must return a structured missing-evidence issue
    # naming the table side and column, not raise KeyError.
    report = run_integrity_checks(
        "f",
        factor_df=_R8_FACTOR_NO_DATE,
        announcement_df=_R8_ANN,
        timestamp_df=_r8_ts("2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"),
    )
    assert report.status == _SIE
    issue = next(i for i in report.issues if i.code == "PIT_COLUMN_MISSING")
    assert issue.severity == "warning"
    assert issue.details["missing_columns"] == [
        {"side": "factor", "column": "as_of_date"}
    ]


def test_pit_missing_column_with_order_violation_still_fails():
    # Missing factor date AND inverted timestamps (publish 1/5 after
    # announcement 1/2): fail, keeping BOTH the missing-evidence hint and
    # the order violation.
    report = run_integrity_checks(
        "f",
        factor_df=_R8_FACTOR_NO_DATE,
        announcement_df=_R8_ANN,
        timestamp_df=_r8_ts("2024-01-05", "2024-01-02", "2024-01-03", "2024-01-04"),
    )
    assert report.status == STATUS_FAIL
    assert any(i.code == "PIT_COLUMN_MISSING" for i in report.issues)
    assert any(i.code == "TIMESTAMP_ORDER_VIOLATION" for i in report.issues)


def test_pit_missing_column_control_with_date_passes():
    # Control: restore the factor date with legal ordering -> clean pass.
    report = run_integrity_checks(
        "f",
        factor_df=_R8_FACTOR_OK,
        announcement_df=_R8_ANN,
        timestamp_df=_r8_ts("2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"),
    )
    assert report.status == STATUS_PASS


def test_pit_timestamp_only_with_missing_date_column_no_crash():
    # Timestamp evidence only, factor still missing the date column:
    # must not crash; classified as insufficient evidence.
    report = run_integrity_checks(
        "f",
        factor_df=_R8_FACTOR_NO_DATE,
        timestamp_df=_r8_ts("2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"),
    )
    assert report.status == _SIE


def test_pit_missing_announcement_column_structured():
    # announcement_df missing the announcement_date column entirely:
    # structured issue naming the announcement side, no KeyError.
    ann_bad = _R8_ANN.drop(columns=["announcement_date"])
    report = run_integrity_checks(
        "f",
        factor_df=_R8_FACTOR_OK,
        announcement_df=ann_bad,
    )
    assert report.status == _SIE
    issue = next(i for i in report.issues if i.code == "PIT_COLUMN_MISSING")
    assert issue.details["missing_columns"] == [
        {"side": "announcement", "column": "announcement_date"}
    ]
