"""Tests for research_core.factor_lab.data_integrity (Gate 0)."""

from __future__ import annotations

import pandas as pd
import pytest

from research_core.factor_lab.data_integrity import (
    STATUS_FAIL,
    STATUS_INSUFFICIENT_EVIDENCE,
    STATUS_NOT_APPLICABLE,
    STATUS_PASS,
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
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is True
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
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert issues == []
    assert evidence_ok is True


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


# ── Nested Ref look-ahead ─────────────────────────────────────────────


def test_nested_ref_future_reference_detected():
    """Ref(Ref($close, 1), -2) reaches 1 day into the future via nesting."""
    issues = check_lookahead_expression("Ref(Ref($close, 1), -2) / $close - 1")
    assert len(issues) == 1
    assert issues[0].code == "LOOKAHEAD_EXPRESSION"
    assert issues[0].details["fragment"] == "Ref(Ref($close, 1), -2)"


def test_nested_ref_inside_operator_detected():
    issues = check_lookahead_expression("Mean(Ref($close, -1), 5)")
    assert len(issues) == 1
    assert issues[0].details["fragment"] == "Ref($close, -1)"


def test_nested_ref_outer_offset_detected():
    """The negative offset sits on the outer call, inner call is clean."""
    issues = check_lookahead_expression("Ref(Mean($close, 5), -3)")
    assert len(issues) == 1
    assert issues[0].details["fragment"] == "Ref(Mean($close, 5), -3)"


def test_inner_negative_ref_under_clean_outer_detected():
    """Outer Ref is clean, but the inner one looks into the future."""
    issues = check_lookahead_expression("Ref(Ref($close, -5), 3)")
    assert len(issues) == 1
    assert issues[0].details["fragment"] == "Ref($close, -5)"


def test_nested_positive_refs_allowed():
    assert check_lookahead_expression("Ref(Ref($close, 5), 3) / $close - 1") == []


def test_ref_like_identifier_not_flagged():
    assert check_lookahead_expression("MyRef($close, -5) / $close") == []


# ── Version-aware point-in-time ───────────────────────────────────────


def test_pit_version_mismatch_is_insufficient_evidence():
    """Factor rows reference announcement versions; a version absent from
    the announcement table cannot be verified."""
    factor_df = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "announcement_version": ["2023Q4", "2024Q1"],
            "as_of_date": pd.to_datetime(["2024-02-01", "2024-05-01"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "announcement_version": ["2023Q4", "2023Q3"],
            "announcement_date": pd.to_datetime(["2024-01-05", "2023-10-20"]),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_MISSING_ANNOUNCEMENT" in codes
    missing = next(i for i in issues if i.code == "PIT_MISSING_ANNOUNCEMENT")
    assert missing.severity == "warning"
    assert missing.details["versions"] == ["2024Q1"]


def test_pit_version_violation_detected_against_referenced_version():
    """The violation is judged against the version the factor references,
    not the security's earliest announcement."""
    factor_df = pd.DataFrame(
        {
            "code": ["000001"],
            "announcement_version": ["2024Q1"],
            "as_of_date": pd.to_datetime(["2024-02-01"]),
        }
    )
    # 2024Q1 was announced 2024-03-02 (after as-of) but 2023Q4 was earlier.
    announcement_df = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "announcement_version": ["2024Q1", "2023Q4"],
            "announcement_date": pd.to_datetime(["2024-03-02", "2024-01-05"]),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is True
    assert len(issues) == 1
    assert issues[0].code == "PIT_VIOLATION"


def test_pit_version_clean_pass():
    factor_df = pd.DataFrame(
        {
            "code": ["000001"],
            "announcement_version": ["2023Q4"],
            "as_of_date": pd.to_datetime(["2024-02-01"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001"],
            "announcement_version": ["2023Q4"],
            "announcement_date": pd.to_datetime(["2024-01-05"]),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert issues == []
    assert evidence_ok is True


def test_pit_code_only_matching_still_works():
    factor_df = pd.DataFrame(
        {"code": ["000001"], "as_of_date": pd.to_datetime(["2024-02-01"])}
    )
    announcement_df = pd.DataFrame(
        {"code": ["000001"], "announcement_date": pd.to_datetime(["2024-01-05"])}
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert issues == []
    assert evidence_ok is True


def test_pit_multiple_announcements_without_version_is_insufficient_evidence():
    # Same stock announced twice; the factor row legitimately relies on the
    # FIRST announcement (before as_of). Without a version column the
    # announcement cannot be uniquely located, so the result must be
    # insufficient evidence — never a false PIT_VIOLATION or a clean pass.
    factor_df = pd.DataFrame(
        {"code": ["000001"], "as_of_date": pd.to_datetime(["2024-02-01"])}
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "announcement_date": pd.to_datetime(["2024-01-05", "2024-03-01"]),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_AMBIGUOUS_ANNOUNCEMENT" in codes
    assert "PIT_VIOLATION" not in codes

    report = run_integrity_checks(
        "f", factor_df=factor_df, announcement_df=announcement_df
    )
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert report.passed is False


def test_pit_duplicate_code_version_pairs_are_insufficient_evidence():
    # Even with version columns, duplicated (code, version) rows cannot be
    # uniquely located -> insufficient evidence.
    factor_df = pd.DataFrame(
        {
            "code": ["000001"],
            "announcement_version": ["v1"],
            "as_of_date": pd.to_datetime(["2024-02-01"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001", "000001"],
            "announcement_version": ["v1", "v1"],
            "announcement_date": pd.to_datetime(["2024-01-05", "2024-01-05"]),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_AMBIGUOUS_ANNOUNCEMENT" in codes
    assert "PIT_VIOLATION" not in codes


def test_pit_missing_announcement_data_is_insufficient_evidence():
    factor_df = pd.DataFrame(
        {"code": ["000001"], "as_of_date": pd.to_datetime(["2024-02-01"])}
    )
    issues, evidence_ok = check_point_in_time(factor_df, None)
    assert evidence_ok is False
    assert issues[0].code == "PIT_EVIDENCE_MISSING"
    assert issues[0].severity == "warning"


# ── Four-way status classification ────────────────────────────────────


def test_report_status_not_applicable_without_inputs():
    report = run_integrity_checks("no_inputs")
    assert report.status == STATUS_NOT_APPLICABLE
    assert not report.passed


def test_report_status_pass_requires_sufficient_evidence():
    report = run_integrity_checks(
        "clean",
        expression="Ref($close, 20) / $close - 1",
        universe_codes={"000001"},
        delisted_codes=set(),
    )
    assert report.status == STATUS_PASS
    assert report.passed


def test_report_status_fail_on_blocker():
    report = run_integrity_checks(
        "bad",
        expression="Ref(Ref($close, 1), -2)",
        universe_codes={"000001"},
        delisted_codes=set(),
    )
    assert report.status == STATUS_FAIL
    assert not report.passed


def test_report_status_insufficient_evidence_without_announcements():
    factor_df = pd.DataFrame(
        {"code": ["000001"], "as_of_date": pd.to_datetime(["2024-02-01"])}
    )
    report = run_integrity_checks(
        "no_evidence", factor_df=factor_df, announcement_df=None
    )
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert not report.passed


def test_report_status_insufficient_evidence_on_partial_versions():
    factor_df = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "announcement_version": ["2023Q4", "2024Q1"],
            "as_of_date": pd.to_datetime(["2024-02-01", "2024-05-01"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001", "000002"],
            "announcement_version": ["2023Q4", "2023Q4"],
            "announcement_date": pd.to_datetime(["2024-01-05", "2024-01-05"]),
        }
    )
    report = run_integrity_checks("partial", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert not report.passed


def test_report_status_insufficient_evidence_on_half_survivorship_inputs():
    report = run_integrity_checks("half_survivorship", universe_codes={"000001"})
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert not report.passed


def test_pit_zero_row_factor_evidence_is_insufficient():
    # PIT check requested with a zero-row factor evidence table: there is
    # nothing to verify, so the result is insufficient evidence — never a
    # clean pass.
    factor_df = pd.DataFrame(columns=["as_of_date", "code"])
    announcement_df = pd.DataFrame(
        {"code": ["000001"], "announcement_date": pd.to_datetime(["2024-01-05"])}
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_EVIDENCE_MISSING" in codes

    report = run_integrity_checks("empty", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert report.passed is False


def test_pit_unreferenced_duplicate_announcements_do_not_mask_violation():
    # Factor A explicitly uses a future announcement. Adding duplicate
    # announcements for unreferenced code B must NOT turn the violation into
    # ambiguous-evidence: the result stays rejected with PIT_VIOLATION both
    # before and after B's duplicates are added.
    factor_df = pd.DataFrame(
        {"code": ["A", "A"], "as_of_date": pd.to_datetime(["2026-01-05", "2026-01-05"])}
    )
    ann_clean = pd.DataFrame(
        {"code": ["A"], "announcement_date": pd.to_datetime(["2026-06-01"])}
    )
    issues, evidence_ok = check_point_in_time(factor_df, ann_clean)
    assert evidence_ok is True
    assert "PIT_VIOLATION" in {i.code for i in issues}

    ann_with_b = pd.DataFrame(
        {
            "code": ["A", "B", "B"],
            "announcement_date": pd.to_datetime(
                ["2026-06-01", "2026-01-01", "2026-02-01"]
            ),
        }
    )
    issues_b, evidence_ok_b = check_point_in_time(factor_df, ann_with_b)
    assert evidence_ok_b is True
    assert "PIT_VIOLATION" in {i.code for i in issues_b}
    assert "PIT_AMBIGUOUS_ANNOUNCEMENT" not in {i.code for i in issues_b}

    before = run_integrity_checks("f", factor_df=factor_df, announcement_df=ann_clean)
    after = run_integrity_checks("f", factor_df=factor_df, announcement_df=ann_with_b)
    assert before.status == STATUS_FAIL and after.status == STATUS_FAIL
    before_codes = {i.code for i in before.issues}
    after_codes = {i.code for i in after.issues}
    assert "PIT_VIOLATION" in before_codes and "PIT_VIOLATION" in after_codes
    assert "PIT_AMBIGUOUS_ANNOUNCEMENT" not in after_codes


def test_pit_ambiguous_referenced_key_does_not_block_other_keys():
    # A is referenced and has duplicated announcements (ambiguous), while C
    # is referenced with a clean future announcement. The ambiguous key must
    # not prevent the violation on C from being detected.
    factor_df = pd.DataFrame(
        {
            "code": ["A", "C"],
            "as_of_date": pd.to_datetime(["2026-01-05", "2026-01-05"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["A", "A", "C"],
            "announcement_date": pd.to_datetime(
                ["2026-01-01", "2026-02-01", "2026-06-01"]
            ),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_AMBIGUOUS_ANNOUNCEMENT" in codes
    assert "PIT_VIOLATION" in codes

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_FAIL
    assert not report.passed


def test_pit_invalid_rows_only_are_insufficient_evidence():
    # Rows with empty code, empty version or missing/unparseable as_of dates
    # cannot be verified. When ONLY such rows exist, the result is
    # insufficient evidence — never a clean pass, and no crash.
    factor_df = pd.DataFrame(
        {
            "as_of_date": ["2024-01-01", "2024-01-02", "not-a-date", None],
            "code": ["", "000001.SZ", "000001.SZ", "000002.SZ"],
            "announcement_version": ["v1", None, "v1", "v1"],
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001.SZ", "000002.SZ"],
            "announcement_version": ["v1", "v1"],
            "announcement_date": pd.to_datetime(["2023-12-01", "2023-12-01"]),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_INVALID_INPUT_ROWS" in codes
    assert "PIT_VIOLATION" not in codes

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert report.passed is False


def test_pit_invalid_rows_do_not_mask_violation():
    # Bad rows (empty key / bad date) coexisting with an explicit look-ahead
    # row: the submission stays rejected and BOTH issue types are preserved.
    factor_df = pd.DataFrame(
        {
            "as_of_date": ["2024-01-01", "2024-06-01", None],
            "code": ["", "000001.SZ", "000002.SZ"],
            "announcement_version": ["v1", "v1", "v1"],
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["000001.SZ", "000002.SZ"],
            "announcement_version": ["v1", "v1"],
            # 000001 announced AFTER its as_of date -> look-ahead.
            "announcement_date": pd.to_datetime(["2024-07-01", "2023-12-01"]),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_INVALID_INPUT_ROWS" in codes
    assert "PIT_VIOLATION" in codes

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_FAIL


def test_pit_empty_code_keys_do_not_match_each_other():
    # A factor row with a NaN code must NOT match an announcement row with a
    # NaN code (pandas merges would match NaN-to-NaN): the row is unverifiable.
    factor_df = pd.DataFrame(
        {"as_of_date": pd.to_datetime(["2024-06-01"]), "code": [None]}
    )
    announcement_df = pd.DataFrame(
        {"as_of_date": [None], "code": [None], "announcement_date": pd.to_datetime(["2024-07-01"])}
    )
    announcement_df = announcement_df[["code", "announcement_date"]]
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_INVALID_INPUT_ROWS" in codes
    assert "PIT_VIOLATION" not in codes

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE


def test_pit_missing_as_of_date_is_not_counted_verified():
    # A row with a valid code but a missing as_of date cannot count as
    # verified even when an announcement exists for that code.
    factor_df = pd.DataFrame(
        {"as_of_date": [None], "code": ["000001.SZ"]}
    )
    announcement_df = pd.DataFrame(
        {"code": ["000001.SZ"], "announcement_date": pd.to_datetime(["2023-12-01"])}
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_INVALID_INPUT_ROWS" in codes

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE


BAD_ANNOUNCEMENT_DATES = [None, pd.NaT, "", "   ", "not-a-date"]


@pytest.mark.parametrize("bad_ann_date", BAD_ANNOUNCEMENT_DATES)
def test_unparseable_announcement_date_is_missing_evidence(bad_ann_date):
    # Announcement dates that cannot be parsed are missing evidence, never
    # verifiable rows: parsed once with coerce, classified by the parsed
    # result, reported with a locatable issue, and no exception is raised.
    factor_df = pd.DataFrame(
        {"code": ["A"], "as_of_date": pd.to_datetime(["2024-06-01"])}
    )
    announcement_df = pd.DataFrame(
        {"code": ["A"], "announcement_date": pd.Series([bad_ann_date], dtype=object)}
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_MISSING_ANNOUNCEMENT" in codes
    assert "PIT_VIOLATION" not in codes
    missing_issue = next(i for i in issues if i.code == "PIT_MISSING_ANNOUNCEMENT")
    assert str(bad_ann_date) in [
        str(v) for v in missing_issue.details["announcement_date_values"]
    ]

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE
    assert report.passed is False


def test_bad_announcement_date_not_washed_out_by_legal_row():
    # One unparseable announcement date + one legal, non-look-ahead record:
    # the missing evidence must survive the legal row -> insufficient
    # evidence, not a clean pass.
    factor_df = pd.DataFrame(
        {
            "code": ["BAD", "GOOD"],
            "as_of_date": pd.to_datetime(["2024-06-01", "2024-06-01"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["BAD", "GOOD"],
            "announcement_date": pd.Series(["not-a-date", "2024-01-01"], dtype=object),
        }
    )
    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_MISSING_ANNOUNCEMENT" in codes
    assert "PIT_VIOLATION" not in codes

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_INSUFFICIENT_EVIDENCE


@pytest.mark.parametrize("reverse", [False, True])
def test_bad_announcement_date_with_lookahead_keeps_both_issues(reverse):
    # One unparseable announcement date + one explicit look-ahead record:
    # BOTH row orders must stay rejected with the missing-evidence issue and
    # PIT_VIOLATION preserved (no downgrade to needs_human).
    factor_df = pd.DataFrame(
        {
            "code": ["BAD", "LOOK"],
            "as_of_date": pd.to_datetime(["2024-06-01", "2024-06-01"]),
        }
    )
    announcement_df = pd.DataFrame(
        {
            "code": ["BAD", "LOOK"],
            "announcement_date": pd.Series(["not-a-date", "2024-07-01"], dtype=object),
        }
    )
    if reverse:
        factor_df = factor_df.iloc[::-1].reset_index(drop=True)
        announcement_df = announcement_df.iloc[::-1].reset_index(drop=True)

    issues, evidence_ok = check_point_in_time(factor_df, announcement_df)
    assert evidence_ok is False
    codes = {i.code for i in issues}
    assert "PIT_MISSING_ANNOUNCEMENT" in codes
    assert "PIT_VIOLATION" in codes

    report = run_integrity_checks("f", factor_df=factor_df, announcement_df=announcement_df)
    assert report.status == STATUS_FAIL
