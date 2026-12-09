#!/usr/bin/env python3
"""
Data Integrity Gate — Gate 0: point-in-time and look-ahead checks.

Runs BEFORE any statistical evaluation. A factor that fails here has an
untrustworthy information set; IC/IR numbers computed afterwards are noise.

Three checks:
  1. Point-in-time alignment: factor values must only use data announced
     on or before the factor's as-of date (announcement lag respected).
  2. Look-ahead expression scan: qlib-style expressions must not reference
     future bars (negative Ref offsets).
  3. Survivorship: delisted tickers must remain in the historical universe.

Agent-friendly: run_integrity_checks() -> IntegrityReport with pass/fail
and actionable issue list, same style as validation_gate.GateVerdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd

# Negative Ref offsets look into the future, e.g. Ref($close, -5).
_NEGATIVE_REF = re.compile(r"Ref\s*\(\s*\$\w+\s*,\s*-\s*\d+\s*\)")


@dataclass
class IntegrityIssue:
    """One concrete integrity problem, with machine-readable code."""

    code: str  # e.g. LOOKAHEAD_EXPRESSION, PIT_VIOLATION, SURVIVORSHIP_GAP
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
class IntegrityReport:
    """Result of all integrity checks for one factor submission."""

    factor_name: str
    passed: bool = True
    issues: list[IntegrityIssue] = field(default_factory=list)

    @property
    def blockers(self) -> list[IntegrityIssue]:
        return [i for i in self.issues if i.severity == "blocker"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor_name": self.factor_name,
            "passed": self.passed,
            "issues": [i.to_dict() for i in self.issues],
        }


def check_lookahead_expression(expression: str) -> list[IntegrityIssue]:
    """Scan a qlib-style factor expression for future references."""
    issues: list[IntegrityIssue] = []
    for match in _NEGATIVE_REF.finditer(expression or ""):
        issues.append(
            IntegrityIssue(
                code="LOOKAHEAD_EXPRESSION",
                severity="blocker",
                message=f"表达式引用了未来数据: {match.group(0)}",
                details={"expression": expression, "fragment": match.group(0)},
            )
        )
    return issues


def check_point_in_time(
    factor_df: pd.DataFrame,
    announcement_df: pd.DataFrame,
    *,
    as_of_col: str = "as_of_date",
    code_col: str = "code",
    announce_col: str = "announcement_date",
) -> list[IntegrityIssue]:
    """
    Verify every factor row's underlying announcement was known at as-of time.

    factor_df:       long panel with as_of_date + code (+ factor columns).
    announcement_df: one row per (code, announcement) with the announce date.
    """
    issues: list[IntegrityIssue] = []
    if factor_df.empty or announcement_df.empty:
        return issues

    merged = factor_df.merge(announcement_df, on=code_col, how="left")
    missing = merged[merged[announce_col].isna()]
    if not missing.empty:
        n_codes = missing[code_col].nunique()
        issues.append(
            IntegrityIssue(
                code="PIT_MISSING_ANNOUNCEMENT",
                severity="warning",
                message=f"{n_codes} 只股票缺少公告日期，无法核对时点",
                details={"codes": sorted(missing[code_col].unique())[:20]},
            )
        )

    known = merged.dropna(subset=[announce_col])
    if known.empty:
        return issues

    as_of = pd.to_datetime(known[as_of_col])
    announced = pd.to_datetime(known[announce_col])
    violated = known[announced > as_of]
    if not violated.empty:
        issues.append(
            IntegrityIssue(
                code="PIT_VIOLATION",
                severity="blocker",
                message=(
                    f"{len(violated)} 行因子值使用了公告日之后才可得的数据"
                    "（未来函数）"
                ),
                details={
                    "n_rows": int(len(violated)),
                    "n_codes": int(violated[code_col].nunique()),
                    "first_rows": violated.head(5).to_dict(orient="records"),
                },
            )
        )
    return issues


def check_survivorship(
    universe_codes: set[str],
    delisted_codes: set[str],
) -> list[IntegrityIssue]:
    """Delisted tickers must stay in the historical universe."""
    issues: list[IntegrityIssue] = []
    lost = delisted_codes - universe_codes
    if lost:
        issues.append(
            IntegrityIssue(
                code="SURVIVORSHIP_GAP",
                severity="blocker",
                message=(
                    f"{len(lost)} 只退市股票被从历史股票池剔除，"
                    "回测存在幸存者偏差"
                ),
                details={"missing_codes": sorted(lost)[:20]},
            )
        )
    return issues


def run_integrity_checks(
    factor_name: str,
    *,
    expression: Optional[str] = None,
    factor_df: Optional[pd.DataFrame] = None,
    announcement_df: Optional[pd.DataFrame] = None,
    universe_codes: Optional[set[str]] = None,
    delisted_codes: Optional[set[str]] = None,
) -> IntegrityReport:
    """Run all applicable integrity checks and return a single report."""
    issues: list[IntegrityIssue] = []

    if expression is not None:
        issues.extend(check_lookahead_expression(expression))

    if factor_df is not None and announcement_df is not None:
        issues.extend(check_point_in_time(factor_df, announcement_df))

    if universe_codes is not None and delisted_codes is not None:
        issues.extend(check_survivorship(universe_codes, delisted_codes))

    blockers = [i for i in issues if i.severity == "blocker"]
    return IntegrityReport(
        factor_name=factor_name,
        passed=not blockers,
        issues=issues,
    )
