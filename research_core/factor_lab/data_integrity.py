#!/usr/bin/env python3
"""
Data Integrity Gate — Gate 0: point-in-time and look-ahead checks.

Runs BEFORE any statistical evaluation. A factor that fails here has an
untrustworthy information set; IC/IR numbers computed afterwards are noise.

Three checks:
  1. Point-in-time alignment: factor values must only use data announced
     on or before the factor's as-of date (announcement lag respected).
     When factor rows reference a specific announcement version, the check
     is performed against that exact (security, version) pair, not just the
     security.
  2. Look-ahead expression scan: qlib-style expressions must not reference
     future bars (negative Ref offsets), including Ref calls nested inside
     other operators.
  3. Survivorship: delisted tickers must remain in the historical universe.

Optionally (``timestamp_df``), the four-timestamp contract: every data
source must declare publish/announcement/visible/available dates in
non-decreasing order, so the point-in-time anchor itself is trustworthy.

Every report carries a four-way status so reviewers can tell "verified
clean" apart from "could not verify":

  - "fail":                  at least one blocker issue (submission blocked).
  - "insufficient_evidence": a check was requested but the evidence needed to
                             run it is missing or incomplete.
  - "pass":                  checks ran, no blockers, evidence sufficient.
  - "not_applicable":        no check inputs were provided at all.

Agent-friendly: run_integrity_checks() -> IntegrityReport with status,
pass/fail and actionable issue list, same style as validation_gate.GateVerdict.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import pandas as pd

# Status values for IntegrityReport.status.
STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_INSUFFICIENT_EVIDENCE = "insufficient_evidence"
STATUS_NOT_APPLICABLE = "not_applicable"

# Default column expected on both frames when factor rows reference a
# specific announcement version (e.g. quarterly reports: initial vs restated).
DEFAULT_VERSION_COL = "announcement_version"


def _split_top_level_args(inner: str) -> list[str]:
    """Split a call's inner text on commas that are not nested in parens."""
    args: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in inner:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            args.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    args.append("".join(buf).strip())
    return args


def _find_ref_calls(expression: str) -> list[tuple[str, list[str]]]:
    """Return ``(call_text, top_level_args)`` for every ``Ref(...)`` call.

    Walks balanced parentheses, so Ref calls nested inside other operators
    are found as well. Unbalanced input yields whatever is parseable.
    """
    calls: list[tuple[str, list[str]]] = []
    text = expression or ""
    i = 0
    while i < len(text):
        idx = text.find("Ref", i)
        if idx < 0:
            break
        i = idx + len("Ref")
        # Skip when "Ref" is the tail of a longer identifier (e.g. MyRef).
        if idx > 0 and (text[idx - 1].isalnum() or text[idx - 1] in "_$"):
            continue
        j = i
        while j < len(text) and text[j].isspace():
            j += 1
        if j >= len(text) or text[j] != "(":
            continue
        depth = 0
        close = -1
        for k in range(j, len(text)):
            if text[k] == "(":
                depth += 1
            elif text[k] == ")":
                depth -= 1
                if depth == 0:
                    close = k
                    break
        if close < 0:
            break
        args = _split_top_level_args(text[j + 1 : close])
        calls.append((text[idx : close + 1], args))
        # Recurse into the arguments to catch nested Ref calls.
        for arg in args:
            calls.extend(_find_ref_calls(arg))
        i = close + 1
    return calls


def _is_negative_offset(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped.startswith("-"):
        return False
    return stripped[1:].strip().isdigit()


def _negative_ref_fragments(expression: str) -> list[str]:
    """Return every Ref(...) call whose offset argument is negative."""
    fragments: list[str] = []
    for call_text, args in _find_ref_calls(expression):
        if len(args) >= 2 and _is_negative_offset(args[1]):
            fragments.append(call_text)
    return fragments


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
    status: str = STATUS_NOT_APPLICABLE

    @property
    def blockers(self) -> list[IntegrityIssue]:
        return [i for i in self.issues if i.severity == "blocker"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor_name": self.factor_name,
            "passed": self.passed,
            "status": self.status,
            "issues": [i.to_dict() for i in self.issues],
        }


def check_lookahead_expression(expression: str) -> list[IntegrityIssue]:
    """Scan a qlib-style factor expression for future references.

    Detects negative ``Ref`` offsets at any nesting depth, e.g.
    ``Ref($close, -5)`` as well as ``Ref(Ref($close, 1), -2)``.
    """
    issues: list[IntegrityIssue] = []
    for fragment in _negative_ref_fragments(expression or ""):
        issues.append(
            IntegrityIssue(
                code="LOOKAHEAD_EXPRESSION",
                severity="blocker",
                message=f"表达式引用了未来数据: {fragment}",
                details={"expression": expression, "fragment": fragment},
            )
        )
    return issues


def check_point_in_time(
    factor_df: pd.DataFrame,
    announcement_df: Optional[pd.DataFrame],
    *,
    as_of_col: str = "as_of_date",
    code_col: str = "code",
    announce_col: str = "announcement_date",
    version_col: Optional[str] = None,
) -> tuple[list[IntegrityIssue], bool]:
    """
    Verify every factor row's underlying announcement was known at as-of time.

    factor_df:       long panel with as_of_date + code (+ factor columns).
                     May also carry ``version_col`` naming the exact
                     announcement version each row relies on.
    announcement_df: one row per (code[, version]) with the announce date.
    version_col:     column holding the referenced announcement version.
                     Defaults to ``announcement_version`` when present on
                     both frames; pass an explicit name to force version
                     matching, or a name absent from the frames to keep
                     code-only matching.

    Returns ``(issues, evidence_sufficient)``. ``evidence_sufficient`` is
    False when the announcement evidence is missing entirely, no factor
    row could be matched to an announcement, or any factor row has an
    empty key or a missing/unparseable as-of date — the caller should
    then classify the result as insufficient evidence rather than a
    clean pass.

    Before merging or comparing dates, every factor row is validated:

    - ``code`` must be non-empty (empty keys must not match each other;
      pandas merges would otherwise match NaN-to-NaN).
    - when version matching is enabled, the version key must be non-empty.
    - ``as_of_date`` must be present and parseable; rows without a usable
      as-of date cannot count as verified.

    Bad rows are reported as warnings, excluded from the merge, and the
    remaining valid rows are still checked.
    """
    issues: list[IntegrityIssue] = []
    if factor_df is None:
        return issues, True
    if factor_df.empty:
        # PIT check was requested but the factor evidence table has zero
        # rows: there is nothing to verify, so the evidence is insufficient
        # rather than a clean pass.
        issues.append(
            IntegrityIssue(
                code="PIT_EVIDENCE_MISSING",
                severity="warning",
                message="因子证据表为空（0 行），无法核对时点（证据不足）",
                details={"n_factor_rows": 0},
            )
        )
        return issues, False
    if announcement_df is None or announcement_df.empty:
        issues.append(
            IntegrityIssue(
                code="PIT_EVIDENCE_MISSING",
                severity="warning",
                message="缺少公告日期数据，无法核对时点（证据不足）",
                details={"n_factor_rows": int(len(factor_df))},
            )
        )
        return issues, False

    if version_col is not None and not (
        version_col in factor_df.columns and version_col in announcement_df.columns
    ):
        # Requested version matching is impossible with the given frames:
        # the referenced versions cannot be verified -> insufficient evidence.
        issues.append(
            IntegrityIssue(
                code="PIT_EVIDENCE_MISSING",
                severity="warning",
                message=f"公告数据缺少版本列 {version_col}，无法按版本核对时点（证据不足）",
                details={"version_col": version_col},
            )
        )
        return issues, False

    use_versions = False
    if version_col is not None:
        use_versions = True
    elif (
        DEFAULT_VERSION_COL in factor_df.columns
        and DEFAULT_VERSION_COL in announcement_df.columns
    ):
        use_versions = True
        version_col = DEFAULT_VERSION_COL

    merge_keys = [code_col, version_col] if use_versions else [code_col]

    # ── Required-column check BEFORE any column access. A column missing
    # entirely means the PIT check cannot run at all: report it as a
    # structured missing-evidence issue naming the table side and column
    # instead of crashing with KeyError. Only the checks that depend on
    # this evidence end here; the caller still runs its other checks.
    missing_cols: list[dict] = []
    for col in (code_col, as_of_col):
        if col not in factor_df.columns:
            missing_cols.append({"side": "factor", "column": col})
    for col in (code_col, announce_col):
        if col not in announcement_df.columns:
            missing_cols.append({"side": "announcement", "column": col})
    if missing_cols:
        issues.append(
            IntegrityIssue(
                code="PIT_COLUMN_MISSING",
                severity="warning",
                message=(
                    "缺少 "
                    + "、".join(f"{m['side']}侧 {m['column']}" for m in missing_cols)
                    + " 列，无法核对时点（证据不足）"
                ),
                details={"missing_columns": missing_cols},
            )
        )
        return issues, False

    evidence_ok = True
    # ── Per-row input validation BEFORE the merge and date comparison.
    # Empty keys must not match each other (pandas merges match NaN-to-NaN),
    # and rows without a parseable as-of date cannot count as verified.
    factor_df = factor_df.reset_index(drop=True)
    bad_mask = pd.Series(False, index=factor_df.index)
    bad_counts: dict[str, int] = {}

    code_str = factor_df[code_col].astype("string").str.strip()
    code_bad = code_str.isna() | (code_str == "")
    if code_bad.any():
        bad_mask |= code_bad
        bad_counts["empty_code"] = int(code_bad.sum())

    if use_versions:
        ver_str = factor_df[version_col].astype("string").str.strip()
        ver_bad = ver_str.isna() | (ver_str == "")
        if ver_bad.any():
            bad_mask |= ver_bad
            bad_counts["empty_version"] = int(ver_bad.sum())

    as_of_parsed = pd.to_datetime(factor_df[as_of_col], errors="coerce")
    date_bad = as_of_parsed.isna()
    if date_bad.any():
        bad_mask |= date_bad
        bad_counts["missing_or_unparseable_as_of_date"] = int(date_bad.sum())

    if bad_mask.any():
        issues.append(
            IntegrityIssue(
                code="PIT_INVALID_INPUT_ROWS",
                severity="warning",
                message=(
                    f"{int(bad_mask.sum())} 行因子记录键或日期无效"
                    "（空键不参与匹配，缺失或不可解析的 as_of 日期不算已验证，"
                    "证据不足）"
                ),
                details={
                    "n_bad_rows": int(bad_mask.sum()),
                    "n_total_rows": int(len(factor_df)),
                    "bad_reason_counts": bad_counts,
                },
            )
        )
        evidence_ok = False
        if bad_mask.all():
            return issues, False
        factor_df = factor_df[~bad_mask].reset_index(drop=True)
        as_of_parsed = as_of_parsed[~bad_mask].reset_index(drop=True)
    factor_df["_pit_as_of_parsed"] = as_of_parsed

    # Ambiguity guard, scoped to the keys the factor actually references:
    # duplicates for announcements the factor never cites must not mask
    # violations elsewhere. For referenced keys with more than one
    # announcement row, the announcement a factor row actually relies on
    # cannot be uniquely located — classify those keys as insufficient
    # evidence instead of pass or violation, while the remaining referenced
    # keys are still checked below.
    referenced_keys = factor_df[merge_keys].drop_duplicates()
    ann_referenced = announcement_df.merge(referenced_keys, on=merge_keys, how="inner")
    dup_mask = ann_referenced.duplicated(subset=merge_keys)
    if dup_mask.any():
        dup_keys = ann_referenced.loc[dup_mask, merge_keys].drop_duplicates()
        if use_versions:
            message = (
                "公告数据在因子引用的（股票, 版本）上存在重复记录，"
                "无法唯一定位因子引用的公告（证据不足）"
            )
        else:
            message = (
                "公告数据缺少版本列且因子引用的股票存在多份公告，"
                "无法唯一定位因子引用的公告（证据不足）"
            )
        issues.append(
            IntegrityIssue(
                code="PIT_AMBIGUOUS_ANNOUNCEMENT",
                severity="warning",
                message=message,
                details={
                    "n_ambiguous_keys": int(dup_keys.shape[0]),
                    "ambiguous_keys": dup_keys.head(20).to_dict(orient="records"),
                },
            )
        )
        evidence_ok = False
        # Drop the ambiguous keys from BOTH frames so the remaining
        # referenced keys are still verified instead of being blocked.
        ann_referenced = ann_referenced.merge(
            dup_keys, on=merge_keys, how="left", indicator=True
        )
        ann_referenced = ann_referenced[ann_referenced["_merge"] == "left_only"].drop(
            columns="_merge"
        )
        factor_df = factor_df.merge(dup_keys, on=merge_keys, how="left", indicator=True)
        factor_df = factor_df[factor_df["_merge"] == "left_only"].drop(columns="_merge")
        if factor_df.empty:
            return issues, evidence_ok
    merged = factor_df.merge(ann_referenced, on=merge_keys, how="left")

    # Parse announcement dates ONCE. Classification of missing-evidence rows
    # is based on the PARSED result (NaT), never on raw-string emptiness:
    # None, NaT, "", whitespace-only and unparseable strings are all missing
    # evidence, not verifiable rows.
    announced_parsed = pd.to_datetime(merged[announce_col], errors="coerce")
    missing_mask = announced_parsed.isna()

    if missing_mask.any():
        evidence_ok = False
        missing = merged[missing_mask]
        n_keys = missing[merge_keys].drop_duplicates().shape[0]
        detail: dict[str, Any] = {
            "codes": sorted(missing[code_col].astype(str).unique())[:20],
            # Locatable: the offending raw announcement-date values.
            "announcement_date_values": [
                str(v) for v in missing[announce_col].head(20)
            ],
        }
        if use_versions:
            detail["versions"] = sorted(missing[version_col].astype(str).unique())[:20]
        issues.append(
            IntegrityIssue(
                code="PIT_MISSING_ANNOUNCEMENT",
                severity="warning",
                message=(
                    f"{n_keys} 组"
                    + ("（股票, 公告版本）" if use_versions else "只股票")
                    + "缺少或无法解析公告日期，无法核对时点（证据不足）"
                ),
                details=detail,
            )
        )

    verifiable = merged[~missing_mask]
    if verifiable.empty:
        return issues, False

    as_of = verifiable["_pit_as_of_parsed"]
    announced = announced_parsed[~missing_mask]
    violated = verifiable[announced > as_of]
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
    return issues, evidence_ok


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


# ── Four-timestamp contract (发布 / 公告 / 可见 / 可用) ──────────────────────
# Every data source feeding a factor must declare four timestamps, in
# non-decreasing order. The LAST one (available_date) is the only safe
# point-in-time anchor: a factor row may use the source only from the date
# the data was actually usable, not merely announced or visible.
TIMESTAMP_ORDER: tuple[str, ...] = (
    "publish_date",       # 发布：数据在源端生成/发布
    "announcement_date",  # 公告：对外公告
    "visible_date",       # 可见：终端用户可见
    "available_date",     # 可用：可入模使用（最保守锚点）
)
TIMESTAMP_LABELS = {
    "publish_date": "发布时间",
    "announcement_date": "公告时间",
    "visible_date": "可见时间",
    "available_date": "可用时间",
}


def pit_anchor_column(df: pd.DataFrame) -> Optional[str]:
    """Return the most conservative timestamp column present in ``df``.

    Preference order: available_date > visible_date > announcement_date >
    publish_date. Returns None when the frame carries none of the four.
    """
    if df is None:
        return None
    for col in reversed(TIMESTAMP_ORDER):
        if col in df.columns:
            return col
    return None


def check_timestamp_alignment(
    timestamp_df: Optional[pd.DataFrame],
    *,
    publish_col: str = "publish_date",
    announce_col: str = "announcement_date",
    visible_col: str = "visible_date",
    available_col: str = "available_date",
) -> tuple[list[IntegrityIssue], bool]:
    """Verify the four-timestamp contract on a data-source table.

    ``timestamp_df``: one row per data source (or per source/security pair)
    carrying any subset of the four timestamp columns. Checks:

    1. All four columns must be present; missing ones are reported as a
       warning and make the evidence insufficient (a source that cannot
       state when its data becomes usable cannot be PIT-verified).
    2. Every present timestamp must parse as a date; unparseable values
       are a warning and those rows are excluded from ordering checks.
    3. Timestamps must be non-decreasing along
       publish → announcement → visible → available. Any inversion is a
       BLOCKER: it means one of the declared dates cannot be trusted as a
       point-in-time anchor.

    Returns ``(issues, evidence_ok)`` following the same convention as
    :func:`check_point_in_time`.
    """
    issues: list[IntegrityIssue] = []
    cols = {
        "publish": publish_col,
        "announce": announce_col,
        "visible": visible_col,
        "available": available_col,
    }
    if timestamp_df is None or timestamp_df.empty:
        issues.append(
            IntegrityIssue(
                code="TIMESTAMPS_EVIDENCE_MISSING",
                severity="warning",
                message="缺少数据源四时点表，无法核对发布/公告/可见/可用对齐（证据不足）",
                details={"expected_columns": list(cols.values())},
            )
        )
        return issues, False

    present = {role: col for role, col in cols.items() if col in timestamp_df.columns}
    missing = [col for col in cols.values() if col not in present.values()]
    evidence_ok = True
    if missing:
        evidence_ok = False
        issues.append(
            IntegrityIssue(
                code="TIMESTAMPS_INCOMPLETE",
                severity="warning",
                message=(
                    f"四时点表缺少 {len(missing)} 列："
                    + "、".join(TIMESTAMP_LABELS.get(c, c) for c in missing)
                    + "（证据不足）"
                ),
                details={"missing_columns": missing},
            )
        )
    if not present:
        return issues, evidence_ok

    parsed = pd.DataFrame(index=timestamp_df.index)
    for col in present.values():
        parsed[col] = pd.to_datetime(timestamp_df[col], errors="coerce")

    unparseable = parsed.isna().any(axis=1)
    if unparseable.any():
        evidence_ok = False
        bad_cols = [
            col
            for col in parsed.columns
            if parsed[col].isna().any()
        ]
        issues.append(
            IntegrityIssue(
                code="TIMESTAMPS_UNPARSEABLE",
                severity="warning",
                message=(
                    f"{int(unparseable.sum())} 行时点值缺失或无法解析，"
                    "这些行不参与时点对齐核对（证据不足）"
                ),
                details={
                    "n_bad_rows": int(unparseable.sum()),
                    "columns_with_bad_values": bad_cols,
                },
            )
        )

    valid = parsed[~unparseable]
    ordered_cols = [cols[role] for role in ("publish", "announce", "visible", "available") if role in present]
    # Every KNOWN timestamp must respect the declared order, not only
    # adjacent pairs: with announcement_date missing, publish > visible is
    # still a real inversion and must be reported. Missing columns and
    # missing values follow the same principle — both simply drop out of
    # the pairwise comparison without hiding the remaining pairs.
    for i, earlier in enumerate(ordered_cols):
        for later in ordered_cols[i + 1:]:
            # Per-pair validity: a row with one missing/unparseable timestamp
            # must not hide an inversion between the other pairs (e.g. a row
            # with publish > announce but a missing visible_date still carries
            # a known ordering violation).
            pair_valid = parsed[[earlier, later]].dropna()
            inverted = pair_valid[pair_valid[earlier] > pair_valid[later]]
            if inverted.empty:
                continue
            issues.append(
                IntegrityIssue(
                    code="TIMESTAMP_ORDER_VIOLATION",
                    severity="blocker",
                    message=(
                        f"{len(inverted)} 行时点顺序颠倒："
                        f"{TIMESTAMP_LABELS.get(earlier, earlier)} 晚于 "
                        f"{TIMESTAMP_LABELS.get(later, later)}，"
                        "时点锚点不可信"
                    ),
                    details={
                        "earlier_column": earlier,
                        "later_column": later,
                        "n_rows": int(len(inverted)),
                        "first_rows": inverted.head(5).to_dict(orient="records"),
                    },
                )
            )
    return issues, evidence_ok


# Candidate key columns that may uniquely identify a timestamp-evidence row
# on both the factor side and the evidence side. Row order is never used.
TIMESTAMP_LINKAGE_KEYS: tuple[str, ...] = ("source", "code", "announcement_version")


def _declares_identity(series: pd.Series) -> bool:
    """True when ``series`` carries at least one non-empty declared value."""
    s = series.astype(str).str.strip()
    lowered = s.str.lower()
    return bool((s.ne("") & lowered.ne("nan") & lowered.ne("none") & lowered.ne("nat")).any())


def check_factor_timestamp_alignment(
    factor_df: pd.DataFrame,
    timestamp_df: pd.DataFrame,
    *,
    as_of_col: str = "as_of_date",
    version_col: Optional[str] = None,
) -> tuple[list[IntegrityIssue], bool]:
    """Link every factor row to a concrete available timestamp and verify it.

    Each factor row is matched to timestamp-evidence rows via the shared
    linkage keys (source / code / announcement version) that BOTH frames
    carry. Row order is never used as a key. A factor row counts as
    verified only when:

    - the linkage keys are non-empty on both sides and match exactly one
      distinct evidence row (after collapsing exact duplicates);
    - every identity the factor row DECLARES (version/source) is provable
      in the evidence table — a key present on the factor side but absent
      from the evidence table cannot be assumed to match;
    - the matched evidence row has a parseable ``available_date``;
    - the row's ``as_of_date`` is parseable and not earlier than the
      available date. An earlier as-of is a BLOCKER: the factor used data
      before it was usable ("已公告不等于已可用").

    Missing linkage, ambiguous linkage, a declared identity the evidence
    table cannot prove, or a missing/unparseable available date or as-of
    date make that row unverified — the evidence is insufficient, but
    independently verifiable rows are still checked.

    Returns ``(issues, evidence_ok)``.
    """
    issues: list[IntegrityIssue] = []
    if factor_df is None or factor_df.empty:
        return issues, True
    if timestamp_df is None or timestamp_df.empty:
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_LINKAGE_MISSING",
                severity="warning",
                message="四时点证据表为空，因子行无法关联到可用时点（证据不足）",
                details={"n_factor_rows": int(len(factor_df))},
            )
        )
        return issues, False

    candidate_keys = list(TIMESTAMP_LINKAGE_KEYS)
    if version_col and version_col not in candidate_keys:
        candidate_keys.append(version_col)

    # Evidence boundaries: a required column missing entirely means the
    # linkage check cannot run at all. Report it structurally instead of
    # crashing; the other independent checks still execute.
    missing_cols: list[dict] = []
    if as_of_col not in factor_df.columns:
        missing_cols.append({"side": "factor", "column": as_of_col})
    if "available_date" not in timestamp_df.columns:
        missing_cols.append({"side": "timestamp", "column": "available_date"})
    if missing_cols:
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_COLUMN_MISSING",
                severity="warning",
                message=(
                    "缺少 "
                    + "、".join(f"{m['side']}侧 {m['column']}" for m in missing_cols)
                    + " 列，无法把因子行关联到可用时点（证据不足）"
                ),
                details={
                    "missing_columns": missing_cols,
                    "n_factor_rows": int(len(factor_df)),
                },
            )
        )
        return issues, False

    shared_keys = [
        k
        for k in candidate_keys
        if k in factor_df.columns and k in timestamp_df.columns
    ]
    if not shared_keys:
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_LINKAGE_MISSING",
                severity="warning",
                message=(
                    "因子表与四时点表没有共同关联键（source/code/版本），"
                    "无法把因子行关联到可用时点（证据不足）"
                ),
                details={
                    "factor_columns": list(factor_df.columns),
                    "timestamp_columns": list(timestamp_df.columns),
                },
            )
        )
        return issues, False

    # Identity the factor side declares but the evidence table cannot
    # prove: the key exists on the factor side with declared values, yet
    # the evidence table does not carry it. Such rows must not be treated
    # as verified through the remaining keys alone. ``code`` is exempt: a
    # per-source evidence table legitimately covers every security of
    # that source, so a missing code column is not an unprovable
    # identity (multi-row collisions are caught by the ambiguity check).
    declared_unshared = [
        k
        for k in candidate_keys
        if k != "code"
        and k in factor_df.columns
        and k not in timestamp_df.columns
        and _declares_identity(factor_df[k])
    ]

    # Collapse exact duplicate evidence rows so identical repeats do not
    # read as ambiguity; genuinely distinct rows do. Positional index is
    # used throughout so duplicate labels on either side cannot misalign.
    evidence = timestamp_df.drop_duplicates().reset_index(drop=True)

    as_of_parsed = pd.to_datetime(factor_df[as_of_col], errors="coerce").reset_index(drop=True)
    available_parsed = pd.to_datetime(evidence["available_date"], errors="coerce").reset_index(drop=True)

    evidence_ok = True
    n_unverified = 0
    n_violations = 0
    missing_keys: list[dict] = []
    ambiguous_keys: list[dict] = []
    unverifiable: list[dict] = []
    identity_unprovable: list[dict] = []
    violations: list[dict] = []

    for pos, (idx, row) in enumerate(factor_df.iterrows()):
        key_values = {k: row[k] for k in shared_keys}
        # A declared identity the evidence table cannot prove: the factor
        # row states a version/source the evidence table does not carry.
        # It must not be verified through the remaining keys alone.
        unprovable_here = [
            k for k in declared_unshared if k in row and _declares_identity(pd.Series([row[k]]))
        ]
        if unprovable_here:
            n_unverified += 1
            if len(identity_unprovable) < 5:
                identity_unprovable.append(
                    {
                        "row": int(pos),
                        "declared_keys": unprovable_here,
                        **{k: _jsonable(row[k]) for k in candidate_keys if k in factor_df.columns},
                    }
                )
            continue
        # Empty keys must not match anything (and never each other).
        if any(pd.isna(v) or (isinstance(v, str) and not v.strip()) for v in key_values.values()):
            n_unverified += 1
            unverifiable.append({"row": int(pos), "reason": "empty_linkage_key", **{k: _jsonable(v) for k, v in key_values.items()}})
            continue
        mask = pd.Series(True, index=evidence.index)
        for k, v in key_values.items():
            ev_vals = evidence[k]
            mask &= ev_vals.astype(str).str.strip() == str(v).strip()
        matched = evidence[mask]
        if matched.empty:
            n_unverified += 1
            if len(missing_keys) < 5:
                missing_keys.append({"row": int(pos), **{k: _jsonable(v) for k, v in key_values.items()}})
            continue
        if len(matched) > 1:
            n_unverified += 1
            if len(ambiguous_keys) < 5:
                ambiguous_keys.append(
                    {"row": int(pos), "n_matches": int(len(matched)), **{k: _jsonable(v) for k, v in key_values.items()}}
                )
            continue
        ev_pos = matched.index[0]
        avail = available_parsed.iloc[ev_pos]
        as_of = as_of_parsed.iloc[pos]
        if pd.isna(avail):
            n_unverified += 1
            if len(unverifiable) < 5:
                unverifiable.append({"row": int(pos), "reason": "available_date_missing_or_unparseable", **{k: _jsonable(v) for k, v in key_values.items()}})
            continue
        if pd.isna(as_of):
            n_unverified += 1
            if len(unverifiable) < 5:
                unverifiable.append({"row": int(pos), "reason": "as_of_date_missing_or_unparseable", **{k: _jsonable(v) for k, v in key_values.items()}})
            continue
        if as_of < avail:
            n_violations += 1
            if len(violations) < 5:
                violations.append(
                    {
                        "row": int(pos),
                        "as_of_date": as_of.strftime("%Y-%m-%d"),
                        "available_date": avail.strftime("%Y-%m-%d"),
                        **{k: _jsonable(v) for k, v in key_values.items()},
                    }
                )

    if missing_keys:
        evidence_ok = False
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_LINKAGE_MISSING",
                severity="warning",
                message=f"{len(missing_keys)} 条因子行在四时点表中找不到关联证据（证据不足）",
                details={"n_rows": len(missing_keys), "linkage_keys": shared_keys, "examples": missing_keys},
            )
        )
    if ambiguous_keys:
        evidence_ok = False
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_LINKAGE_AMBIGUOUS",
                severity="warning",
                message=f"{len(ambiguous_keys)} 条因子行的关联证据不唯一，无法确定可用时点（证据不足）",
                details={"n_rows": len(ambiguous_keys), "linkage_keys": shared_keys, "examples": ambiguous_keys},
            )
        )
    if unverifiable:
        evidence_ok = False
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_ANCHOR_MISSING",
                severity="warning",
                message=f"{len(unverifiable)} 条因子行缺少可用时点或可解析的使用日期，无法核验（证据不足）",
                details={"n_rows": len(unverifiable), "examples": unverifiable},
            )
        )
    if identity_unprovable:
        evidence_ok = False
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_IDENTITY_UNPROVABLE",
                severity="warning",
                message=(
                    f"{len(identity_unprovable)} 条因子行声明了版本/来源，"
                    "但四时点表无法证明同一条记录的标识（证据不足）"
                ),
                details={
                    "n_rows": len(identity_unprovable),
                    "declared_keys": sorted({k for r in identity_unprovable for k in r["declared_keys"]}),
                    "examples": identity_unprovable,
                },
            )
        )
    if violations:
        issues.append(
            IntegrityIssue(
                code="TIMESTAMP_ANCHOR_VIOLATION",
                severity="blocker",
                message=(
                    f"{n_violations} 条因子行的使用日期早于数据可用日："
                    "已公告不等于已可用，存在时点违规"
                ),
                details={"n_rows": n_violations, "linkage_keys": shared_keys, "first_rows": violations},
            )
        )
    return issues, evidence_ok


def _jsonable(value):
    """Best-effort conversion of a linkage-key value to JSON-safe scalars."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    if isinstance(value, (int, float, str, bool)):
        return value
    return str(value)


def run_integrity_checks(
    factor_name: str,
    *,
    expression: Optional[str] = None,
    factor_df: Optional[pd.DataFrame] = None,
    announcement_df: Optional[pd.DataFrame] = None,
    universe_codes: Optional[set[str]] = None,
    delisted_codes: Optional[set[str]] = None,
    version_col: Optional[str] = None,
    timestamp_df: Optional[pd.DataFrame] = None,
) -> IntegrityReport:
    """Run all applicable integrity checks and return a single report.

    The report ``status`` distinguishes four outcomes:

    - ``fail``: any blocker was found (look-ahead, PIT violation,
      survivorship gap or four-timestamp inversion).
    - ``insufficient_evidence``: a check was requested but its evidence is
      missing — e.g. factor rows were given without any announcement data,
      or no factor row could be matched to an announcement.
    - ``pass``: checks ran, no blockers, evidence sufficient.
    - ``not_applicable``: no check inputs were provided.
    """
    issues: list[IntegrityIssue] = []
    checks_requested = 0
    evidence_sufficient = True

    if expression is not None:
        checks_requested += 1
        issues.extend(check_lookahead_expression(expression))

    if factor_df is not None:
        checks_requested += 1
        pit_issues, pit_evidence_ok = check_point_in_time(
            factor_df,
            announcement_df,
            version_col=version_col,
        )
        issues.extend(pit_issues)
        if not pit_evidence_ok:
            evidence_sufficient = False

    if timestamp_df is not None:
        checks_requested += 1
        ts_issues, ts_evidence_ok = check_timestamp_alignment(timestamp_df)
        issues.extend(ts_issues)
        if not ts_evidence_ok:
            evidence_sufficient = False
        if factor_df is not None and not factor_df.empty:
            # The standalone timestamp-table check above only proves the
            # declared order; it cannot substitute for verifying each
            # factor row against its own available date.
            link_issues, link_evidence_ok = check_factor_timestamp_alignment(
                factor_df, timestamp_df, version_col=version_col
            )
            issues.extend(link_issues)
            if not link_evidence_ok:
                evidence_sufficient = False

    if universe_codes is not None or delisted_codes is not None:
        checks_requested += 1
        if universe_codes is None or delisted_codes is None:
            evidence_sufficient = False
            issues.append(
                IntegrityIssue(
                    code="SURVIVORSHIP_EVIDENCE_MISSING",
                    severity="warning",
                    message="退市名单或历史股票池缺失，无法核对幸存者偏差（证据不足）",
                    details={},
                )
            )
        else:
            issues.extend(check_survivorship(universe_codes, delisted_codes))

    blockers = [i for i in issues if i.severity == "blocker"]
    if checks_requested == 0:
        status = STATUS_NOT_APPLICABLE
    elif blockers:
        status = STATUS_FAIL
    elif not evidence_sufficient:
        status = STATUS_INSUFFICIENT_EVIDENCE
    else:
        status = STATUS_PASS

    return IntegrityReport(
        factor_name=factor_name,
        passed=status == STATUS_PASS,
        issues=issues,
        status=status,
    )
