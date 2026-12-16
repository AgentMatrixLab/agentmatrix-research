#!/usr/bin/env python3
"""
Point-in-time universe resolution for the serving layer (offline primitive).

First resident of the ``data_layer`` scaffold. Given a daily listing-status
frame with the same contract as ``ods_security_status_daily`` (one row per
symbol per trade date, ``is_listed`` flag), it resolves which symbols existed
as of a date WITHOUT reading any status row dated after that as-of date.

Why here: ``research_core.data_loader.amazingdata.select_symbols`` already
does the status time-intersection, but only against a live ClickHouse
connection. This module reproduces the same semantics on a plain DataFrame
so backtests, tests and company-side pipelines can stay survivorship-free
offline. It complements ``research_core/factor_lab/data_integrity.py``
(Gate 0), which audits a factor's information set; this builds the universe
side of the same discipline.

PIT rule (the whole point): only rows with ``trade_date <= as_of`` are ever
read. A delisting that happens after the as-of date is invisible here, so an
as-of universe built today never borrows future knowledge.

Conservative by default: an empty or unusable status table yields an EMPTY
universe with ``insufficient_evidence`` — never "all symbols".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd

# Status values, aligned with factor_lab.data_integrity.
STATUS_PASS = "pass"
STATUS_INSUFFICIENT_EVIDENCE = "insufficient_evidence"
STATUS_NOT_APPLICABLE = "not_applicable"

DEFAULT_SYMBOL_COL = "symbol"
DEFAULT_DATE_COL = "trade_date"
DEFAULT_LISTED_COL = "is_listed"

_TRUTHY_LISTED = {1, 1.0, True, "1", "true", "t", "yes", "y"}


def _is_listed_value(value: Any) -> bool:
    """Interpret an ``is_listed`` cell; unknown representations count as NOT listed."""
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY_LISTED
    return value in _TRUTHY_LISTED


@dataclass
class UniverseIssue:
    """One concrete universe-resolution problem, with machine-readable code."""

    code: str  # e.g. MISSING_COLUMN, EMPTY_STATUS_TABLE, UNPARSEABLE_DATE
    severity: str  # "blocker" | "warning"
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "details": self.details,
        }


@dataclass
class AsOfUniverse:
    """Result of as-of universe resolution.

    ``status`` semantics mirror Gate 0's four-state verdicts:

    - "pass":                  status table usable, universe resolved.
    - "insufficient_evidence": a status table was provided but could not be
                               used (empty, missing columns, all dates
                               unparseable or in the future); symbols is EMPTY.
    - "not_applicable":        no status table was provided at all.
    """

    status: str
    as_of_date: Optional[pd.Timestamp]
    symbols: list[str] = field(default_factory=list)
    issues: list[UniverseIssue] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.status == STATUS_PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "as_of_date": None if self.as_of_date is None else self.as_of_date.strftime("%Y-%m-%d"),
            "symbols": list(self.symbols),
            "issues": [issue.to_dict() for issue in self.issues],
        }


def resolve_universe_as_of(
    status_df: Optional[pd.DataFrame],
    as_of_date: Any,
    *,
    symbol_col: str = DEFAULT_SYMBOL_COL,
    date_col: str = DEFAULT_DATE_COL,
    listed_col: str = DEFAULT_LISTED_COL,
) -> AsOfUniverse:
    """Resolve the set of listed symbols as of ``as_of_date``.

    Reads only status rows with ``date_col <= as_of_date``; for each symbol
    the latest such row decides membership. Symbols whose latest visible row
    says delisted (or that have no visible row at all) are excluded.
    """
    as_of = pd.Timestamp(as_of_date)
    if pd.isna(as_of):
        raise ValueError(f"as_of_date is not parseable: {as_of_date!r}")
    as_of = as_of.normalize()

    if status_df is None:
        return AsOfUniverse(status=STATUS_NOT_APPLICABLE, as_of_date=as_of)

    if not isinstance(status_df, pd.DataFrame) or status_df.empty:
        return AsOfUniverse(
            status=STATUS_INSUFFICIENT_EVIDENCE,
            as_of_date=as_of,
            issues=[
                UniverseIssue(
                    code="EMPTY_STATUS_TABLE",
                    severity="warning",
                    message="Status table is empty; as-of universe cannot be resolved.",
                )
            ],
        )

    missing = [col for col in (symbol_col, date_col, listed_col) if col not in status_df.columns]
    if missing:
        return AsOfUniverse(
            status=STATUS_INSUFFICIENT_EVIDENCE,
            as_of_date=as_of,
            issues=[
                UniverseIssue(
                    code="MISSING_COLUMN",
                    severity="warning",
                    message="Status table is missing required columns.",
                    details={"missing_columns": missing},
                )
            ],
        )

    dates = pd.to_datetime(status_df[date_col], errors="coerce").dt.normalize()
    unparseable = int(dates.isna().sum())
    issues: list[UniverseIssue] = []
    if unparseable:
        issues.append(
            UniverseIssue(
                code="UNPARSEABLE_DATE",
                severity="warning",
                message="Some status rows have unparseable dates and were ignored.",
                details={"unparseable_rows": unparseable},
            )
        )

    # PIT guard: future rows are never read, silently by contract.
    visible_mask = dates.notna() & (dates <= as_of)
    visible = status_df.loc[visible_mask].copy()
    # Positional dates aligned to `visible` (duplicate index labels must not
    # misalign rows — use values, not label-based .loc).
    visible_dates = dates[visible_mask].to_numpy()
    if visible.empty:
        issues.append(
            UniverseIssue(
                code="NO_VISIBLE_ROWS",
                severity="warning",
                message="No status rows on or before the as-of date.",
                details={
                    "as_of_date": as_of.strftime("%Y-%m-%d"),
                    "future_rows_ignored": int(len(status_df) - unparseable),
                },
            )
        )
        return AsOfUniverse(
            status=STATUS_INSUFFICIENT_EVIDENCE, as_of_date=as_of, issues=issues
        )

    visible["_pit_date"] = visible_dates
    # Blank, whitespace-only or missing symbols can never be members.
    sym = visible[symbol_col]
    valid_symbol = sym.notna() & sym.astype(str).str.strip().ne("")
    dropped_symbols = int((~valid_symbol).sum())
    if dropped_symbols:
        issues.append(
            UniverseIssue(
                code="INVALID_SYMBOL_ROWS",
                severity="warning",
                message="Some status rows have empty or whitespace-only symbols and were ignored.",
                details={"dropped_rows": dropped_symbols},
            )
        )
    visible = visible.loc[valid_symbol]

    # Same symbol + same day: identical duplicates collapse silently;
    # contradictory rows on a symbol's LATEST visible date are an ambiguity
    # that must be reported no matter what order the rows arrive in — the
    # last row must not silently decide membership. Conflicts on earlier
    # dates are superseded by later rows and do not block.
    latest_date = visible.groupby(symbol_col, sort=False)["_pit_date"].transform("max")
    at_latest = visible.loc[visible["_pit_date"] == latest_date]
    ambiguous_keys: list[dict[str, Any]] = []
    if not at_latest.empty:
        grouped = at_latest.groupby([symbol_col, "_pit_date"], sort=False)
        for (sym_val, pit_val), grp in grouped:
            if len(grp) < 2:
                continue
            listed_vals = grp[listed_col].tolist()
            interpreted = {_is_listed_value(v) for v in listed_vals}
            if len(interpreted) > 1:
                ambiguous_keys.append(
                    {
                        "symbol": str(sym_val),
                        "trade_date": pd.Timestamp(pit_val).strftime("%Y-%m-%d"),
                        "is_listed_values": listed_vals,
                    }
                )
        if ambiguous_keys:
            issues.append(
                UniverseIssue(
                    code="AMBIGUOUS_STATUS_ROWS",
                    severity="warning",
                    message=(
                        "Same symbol has contradictory listing states on its "
                        "latest visible date; membership cannot be decided."
                    ),
                    details={
                        "n_conflicts": len(ambiguous_keys),
                        "examples": ambiguous_keys[:5],
                    },
                )
            )
            return AsOfUniverse(
                status=STATUS_INSUFFICIENT_EVIDENCE,
                as_of_date=as_of,
                symbols=[],
                issues=issues,
            )

    # Latest visible row per symbol decides membership; sort keeps the last
    # occurrence per symbol after drop_duplicates.
    latest = (
        visible.sort_values("_pit_date", kind="mergesort")
        .drop_duplicates(subset=[symbol_col], keep="last")
    )

    symbols = sorted(
        str(symbol)
        for symbol, listed in zip(latest[symbol_col], latest[listed_col])
        if str(symbol).strip() and _is_listed_value(listed)
    )
    return AsOfUniverse(status=STATUS_PASS, as_of_date=as_of, symbols=symbols, issues=issues)


def filter_panel_as_of(
    panel_df: pd.DataFrame,
    status_df: Optional[pd.DataFrame],
    as_of_date: Any,
    *,
    universe: Optional[AsOfUniverse] = None,
    panel_symbol_col: str = "code",
    panel_date_col: str = "date",
    status_symbol_col: str = DEFAULT_SYMBOL_COL,
    status_date_col: str = DEFAULT_DATE_COL,
    status_listed_col: str = DEFAULT_LISTED_COL,
) -> pd.DataFrame:
    """Restrict a price/feature panel to the as-of universe and as-of window.

    Drops panel rows whose symbol is outside the as-of universe and rows
    dated after ``as_of_date`` — both are future information relative to the
    snapshot date. When the universe cannot be resolved (non-pass status),
    the result is an EMPTY panel: no evidence, no rows.

    Pass a precomputed ``universe`` (from :func:`resolve_universe_as_of`) to
    avoid resolving the same status table repeatedly. A precomputed
    universe may only be reused for the SAME query date: a snapshot built
    for another date is either explicitly rejected (no status table
    available to recompute from) or recomputed from ``status_df`` for the
    requested date — never silently applied.
    """
    as_of = pd.Timestamp(as_of_date)
    if pd.isna(as_of):
        raise ValueError(f"as_of_date is not parseable: {as_of_date!r}")
    as_of = as_of.normalize()

    resolved = universe
    if resolved is not None and resolved.as_of_date is not None and resolved.as_of_date != as_of:
        # Snapshot borrowed from another date: recompute when the original
        # status table is available, otherwise refuse explicitly.
        if status_df is not None:
            resolved = resolve_universe_as_of(
                status_df,
                as_of,
                symbol_col=status_symbol_col,
                date_col=status_date_col,
                listed_col=status_listed_col,
            )
        else:
            raise ValueError(
                f"universe snapshot was resolved for "
                f"{resolved.as_of_date.strftime('%Y-%m-%d')}, not the "
                f"requested {as_of.strftime('%Y-%m-%d')}; pass status_df to "
                "recompute or a universe for the requested date — reusing a "
                "wrong-date snapshot would silently mis-filter the panel."
            )
    if resolved is None:
        resolved = resolve_universe_as_of(
            status_df,
            as_of,
            symbol_col=status_symbol_col,
            date_col=status_date_col,
            listed_col=status_listed_col,
        )
    if panel_df is None or panel_df.empty or not resolved.passed:
        return pd.DataFrame(columns=panel_df.columns if isinstance(panel_df, pd.DataFrame) else [])

    if panel_symbol_col not in panel_df.columns or panel_date_col not in panel_df.columns:
        raise ValueError(
            f"Panel must contain {panel_symbol_col!r} and {panel_date_col!r} columns"
        )

    panel_dates = pd.to_datetime(panel_df[panel_date_col], errors="coerce").dt.normalize()
    keep = panel_dates.notna() & (panel_dates <= as_of) & panel_df[panel_symbol_col].astype(str).isin(
        resolved.symbols
    )
    return panel_df.loc[keep].reset_index(drop=True)
