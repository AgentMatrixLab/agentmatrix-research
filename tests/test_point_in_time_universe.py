"""Tests for data_layer.serving_repositories.point_in_time_universe."""

from __future__ import annotations

import pandas as pd
import pytest

from data_layer.serving_repositories.point_in_time_universe import (
    STATUS_INSUFFICIENT_EVIDENCE,
    STATUS_NOT_APPLICABLE,
    STATUS_PASS,
    filter_panel_as_of,
    resolve_universe_as_of,
)


def status_frame(rows: list[tuple[str, str, int]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["symbol", "trade_date", "is_listed"])


def test_basic_as_of_universe_is_sorted_and_listed_only():
    status = status_frame(
        [
            ("000001.SZ", "2026-01-01", 1),
            ("000002.SZ", "2026-01-01", 1),
            ("000003.SZ", "2026-01-01", 0),
        ]
    )
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.status == STATUS_PASS
    assert result.symbols == ["000001.SZ", "000002.SZ"]


def test_symbol_delisted_before_as_of_is_excluded():
    status = status_frame(
        [
            ("000001.SZ", "2026-01-01", 1),
            ("000001.SZ", "2026-03-01", 0),  # delisted
            ("000002.SZ", "2026-01-01", 1),
        ]
    )
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.symbols == ["000002.SZ"]


def test_future_delisting_row_is_invisible_no_lookahead():
    status = status_frame(
        [
            ("000001.SZ", "2026-01-01", 1),
            ("000001.SZ", "2026-12-31", 0),  # delists AFTER as-of: must be ignored
            ("000002.SZ", "2026-01-01", 1),
        ]
    )
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.status == STATUS_PASS
    assert result.symbols == ["000001.SZ", "000002.SZ"]


def test_symbol_listed_after_as_of_is_excluded():
    status = status_frame(
        [
            ("000001.SZ", "2026-01-01", 1),
            ("000002.SZ", "2026-09-01", 1),  # IPO after as-of
        ]
    )
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.symbols == ["000001.SZ"]


def test_latest_visible_row_wins_over_older_rows():
    status = status_frame(
        [
            ("000001.SZ", "2026-01-01", 1),
            ("000001.SZ", "2026-02-01", 0),
            ("000001.SZ", "2026-03-01", 1),  # relisted; latest visible row
        ]
    )
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.symbols == ["000001.SZ"]


def test_none_status_table_is_not_applicable():
    result = resolve_universe_as_of(None, "2026-06-30")
    assert result.status == STATUS_NOT_APPLICABLE
    assert result.symbols == []


def test_empty_status_table_is_insufficient_evidence_not_full_universe():
    result = resolve_universe_as_of(pd.DataFrame(), "2026-06-30")
    assert result.status == STATUS_INSUFFICIENT_EVIDENCE
    assert result.symbols == []
    assert result.issues[0].code == "EMPTY_STATUS_TABLE"


def test_missing_required_column_is_insufficient_evidence():
    status = pd.DataFrame({"symbol": ["000001.SZ"], "is_listed": [1]})
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.status == STATUS_INSUFFICIENT_EVIDENCE
    assert result.issues[0].code == "MISSING_COLUMN"


def test_all_rows_in_future_is_insufficient_evidence():
    status = status_frame([("000001.SZ", "2026-12-31", 1)])
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.status == STATUS_INSUFFICIENT_EVIDENCE
    assert result.symbols == []
    assert result.issues[0].code == "NO_VISIBLE_ROWS"


def test_unparseable_dates_are_ignored_with_warning():
    status = pd.DataFrame(
        {
            "symbol": ["000001.SZ", "000002.SZ"],
            "trade_date": ["not-a-date", "2026-01-01"],
            "is_listed": [1, 1],
        }
    )
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.status == STATUS_PASS
    assert result.symbols == ["000002.SZ"]
    assert result.issues[0].code == "UNPARSEABLE_DATE"


@pytest.mark.parametrize("listed", [1, "1", True, "true"])
def test_truthy_listed_variants_are_recognized(listed):
    status = status_frame([("000001.SZ", "2026-01-01", listed)])
    result = resolve_universe_as_of(status, "2026-06-30")
    assert result.symbols == ["000001.SZ"]


def test_unparseable_as_of_date_raises():
    status = status_frame([("000001.SZ", "2026-01-01", 1)])
    with pytest.raises(ValueError):
        resolve_universe_as_of(status, "garbage")


def test_filter_panel_drops_nonmember_symbols_and_future_rows():
    status = status_frame(
        [
            ("000001.SZ", "2026-01-01", 1),
            ("000009.SZ", "2026-01-01", 0),  # delisted before as-of
        ]
    )
    panel = pd.DataFrame(
        {
            "date": ["2026-06-29", "2026-06-30", "2026-07-01", "2026-06-30"],
            "code": ["000001.SZ", "000001.SZ", "000001.SZ", "000009.SZ"],
            "close": [1.0, 2.0, 3.0, 4.0],
        }
    )
    filtered = filter_panel_as_of(panel, status, "2026-06-30")
    # Only the as-of member, only rows on or before the as-of date.
    assert list(filtered["code"]) == ["000001.SZ", "000001.SZ"]
    assert list(filtered["date"]) == ["2026-06-29", "2026-06-30"]


def test_filter_panel_with_unresolvable_universe_returns_empty():
    filtered = filter_panel_as_of(
        pd.DataFrame({"date": ["2026-06-30"], "code": ["000001.SZ"], "close": [1.0]}),
        pd.DataFrame(),
        "2026-06-30",
    )
    assert filtered.empty


def test_filter_panel_accepts_precomputed_universe():
    status = status_frame([("000001.SZ", "2026-01-01", 1)])
    universe = resolve_universe_as_of(status, "2026-06-30")
    panel = pd.DataFrame(
        {"date": ["2026-06-30", "2026-06-30"], "code": ["000001.SZ", "000009.SZ"], "close": [1.0, 2.0]}
    )
    filtered = filter_panel_as_of(panel, None, "2026-06-30", universe=universe)
    assert list(filtered["code"]) == ["000001.SZ"]


def test_to_dict_roundtrip():
    status = status_frame([("000001.SZ", "2026-01-01", 1)])
    payload = resolve_universe_as_of(status, "2026-06-30").to_dict()
    assert payload["status"] == STATUS_PASS
    assert payload["as_of_date"] == "2026-06-30"
    assert payload["symbols"] == ["000001.SZ"]


# ── Round 6: no borrowing listing state from another date ───────────────────

def _status_a():
    return pd.DataFrame({
        "symbol": ["A", "A"],
        "trade_date": pd.to_datetime(["2024-01-01", "2024-02-01"]),
        "is_listed": [1, 0],
    })


def _panel_a():
    return pd.DataFrame({
        "code": ["A", "A"],
        "date": pd.to_datetime(["2024-01-15", "2024-01-20"]),
        "px": [10.0, 11.0],
    })


def test_wrong_date_snapshot_rejected_without_status_table():
    u_feb = resolve_universe_as_of(_status_a(), "2024-02-01")
    with pytest.raises(ValueError, match="2024-02-01"):
        filter_panel_as_of(_panel_a(), None, "2024-01-15", universe=u_feb)


def test_wrong_date_snapshot_recomputed_with_status_table():
    u_feb = resolve_universe_as_of(_status_a(), "2024-02-01")
    p = filter_panel_as_of(_panel_a(), _status_a(), "2024-01-15", universe=u_feb)
    assert len(p) == 1  # recomputed for Jan-15, A still listed


def test_same_date_snapshot_matches_fresh_computation():
    u = resolve_universe_as_of(_status_a(), "2024-01-15")
    p1 = filter_panel_as_of(_panel_a(), _status_a(), "2024-01-15")
    p2 = filter_panel_as_of(_panel_a(), None, "2024-01-15", universe=u)
    assert p1.equals(p2)


def _conflicting_rows():
    return pd.DataFrame({
        "symbol": ["A", "A"],
        "trade_date": pd.to_datetime(["2024-01-10", "2024-01-10"]),
        "is_listed": [1, 0],
    })


@pytest.mark.parametrize("reverse", [False, True])
def test_conflicting_same_day_rows_reported_both_orders(reverse):
    rows = _conflicting_rows()
    if reverse:
        rows = rows.iloc[::-1].reset_index(drop=True)
    u = resolve_universe_as_of(rows, "2024-01-15")
    assert u.status == STATUS_INSUFFICIENT_EVIDENCE
    assert u.symbols == []
    codes = [i.code for i in u.issues]
    assert "AMBIGUOUS_STATUS_ROWS" in codes


def test_identical_duplicate_rows_are_not_conflicts():
    rows = pd.DataFrame({
        "symbol": ["A", "A"],
        "trade_date": pd.to_datetime(["2024-01-10", "2024-01-10"]),
        "is_listed": [1, 1],
    })
    u = resolve_universe_as_of(rows, "2024-01-15")
    assert u.status == STATUS_PASS
    assert u.symbols == ["A"]
    assert all(i.code != "AMBIGUOUS_STATUS_ROWS" for i in u.issues)


def test_conflict_on_earlier_date_superseded_by_later_row():
    rows = pd.DataFrame({
        "symbol": ["A", "A", "A"],
        "trade_date": pd.to_datetime(["2024-01-05", "2024-01-05", "2024-01-10"]),
        "is_listed": [1, 0, 1],
    })
    u = resolve_universe_as_of(rows, "2024-01-15")
    assert u.status == STATUS_PASS
    assert u.symbols == ["A"]


def test_nan_and_blank_symbols_never_members():
    rows = pd.DataFrame({
        "symbol": ["A", float("nan"), "  "],
        "trade_date": pd.to_datetime(["2024-01-01"] * 3),
        "is_listed": [1, 1, 1],
    })
    u = resolve_universe_as_of(rows, "2024-01-15")
    assert u.symbols == ["A"]
    assert any(i.code == "INVALID_SYMBOL_ROWS" for i in u.issues)


def test_duplicate_index_with_distinct_keys_matches_reset_index():
    dup = pd.DataFrame({
        "symbol": ["A", "B"],
        "trade_date": pd.to_datetime(["2024-01-01", "2024-01-01"]),
        "is_listed": [1, 1],
    }, index=[0, 0])
    u = resolve_universe_as_of(dup, "2024-01-15")
    u_ref = resolve_universe_as_of(dup.reset_index(drop=True), "2024-01-15")
    assert u.status == STATUS_PASS
    assert u.symbols == u_ref.symbols == ["A", "B"]
