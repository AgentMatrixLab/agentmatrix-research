#!/usr/bin/env python3
"""
Trial Registry — append-only log of every factor variant ever tried.

Backtests are the unit of research; without a ledger of past attempts,
multiple-testing corrections have no honest denominator. This module keeps
a JSON file (one JSON object per line, append-only) of every trial:

    {"trial_id": "...", "name": "...", "expression": "...",
     "outcome": "pass|fail|abandoned|...", "metrics": {...},
     "timestamp": "ISO-8601"}

The registry answers one question: *how many independent shots have we
taken?* ``effective_trials()`` combines the ledger with the current batch
(any factor in the batch not yet registered counts as a new trial), giving
``batch_evaluate(multiple_testing=...)`` a data-driven ``n_trials``
instead of a hand-waved one.

Agent-friendly: stdlib-only (json / pathlib / datetime), no pandas or
scipy dependency, safe to call from any pipeline stage.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# Recognised outcome values (free text is accepted but these are canonical).
OUTCOME_PASS = "pass"
OUTCOME_FAIL = "fail"
OUTCOME_ABANDONED = "abandoned"


@dataclass
class TrialRecord:
    """One recorded factor-variant attempt."""

    trial_id: str
    name: str
    expression: str = ""
    outcome: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    timestamp: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "trial_id": self.trial_id,
            "name": self.name,
            "expression": self.expression,
            "outcome": self.outcome,
            "metrics": self.metrics,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "TrialRecord":
        return cls(
            trial_id=str(raw.get("trial_id", "")),
            name=str(raw.get("name", "")),
            expression=str(raw.get("expression", "")),
            outcome=str(raw.get("outcome", "")),
            metrics=dict(raw.get("metrics") or {}),
            timestamp=str(raw.get("timestamp", "")),
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TrialRegistry:
    """Append-only JSONL ledger of factor trials.

    Parameters
    ----------
    path:
        Target JSONL file. Created (with parent directories) on first
        ``record()``. Read operations on a missing file return empty
        results rather than raising, so a fresh clone behaves like an
        empty registry.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    # ------------------------------------------------------------------
    # write path
    # ------------------------------------------------------------------
    def record(
        self,
        trial_id: str,
        name: str,
        *,
        expression: str = "",
        outcome: str = "",
        metrics: Optional[dict[str, Any]] = None,
        timestamp: Optional[str] = None,
    ) -> TrialRecord:
        """Append one trial. ``timestamp`` defaults to UTC now."""
        rec = TrialRecord(
            trial_id=str(trial_id),
            name=str(name),
            expression=str(expression or ""),
            outcome=str(outcome or ""),
            metrics=dict(metrics or {}),
            timestamp=timestamp or _utc_now_iso(),
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec.to_dict(), ensure_ascii=False) + "\n")
        return rec

    # ------------------------------------------------------------------
    # read path
    # ------------------------------------------------------------------
    def load_all(self) -> list[TrialRecord]:
        """Return every recorded trial, oldest first.

        Malformed lines are skipped (a partially written tail must not
        poison the ledger); they are surfaced via ``count_malformed``.
        """
        if not self.path.exists():
            return []
        records: list[TrialRecord] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    raw = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(raw, dict):
                    records.append(TrialRecord.from_dict(raw))
        return records

    def count(self, *, since: Optional[str] = None) -> int:
        """Number of recorded trials, optionally only those at/after ``since``.

        ``since`` is compared against the ISO-8601 ``timestamp`` field
        lexicographically, which is order-correct for same-format UTC
        timestamps (e.g. ``"2026-12-01"`` or a full ISO instant).
        """
        records = self.load_all()
        if since is None:
            return len(records)
        return sum(1 for r in records if r.timestamp >= since)

    def count_malformed(self) -> int:
        """Lines in the file that are not valid JSON objects."""
        if not self.path.exists():
            return 0
        bad = 0
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    parsed = json.loads(line)
                except json.JSONDecodeError:
                    bad += 1
                    continue
                if not isinstance(parsed, dict):
                    bad += 1
        return bad


def effective_trials(
    batch_size: int,
    registry: Optional[TrialRegistry] = None,
    *,
    since: Optional[str] = None,
) -> int:
    """Honest denominator for multiple-testing corrections.

    Counts every registered trial (optionally restricted to those at/after
    ``since``) plus every factor in the current batch that is *not* yet in
    the registry — each unregistered batch member is, by construction, a
    fresh attempt. Falls back to ``batch_size`` when no registry is given,
    matching the previous hand-supplied ``n_trials`` behaviour.
    """
    if batch_size < 0:
        raise ValueError(f"batch_size must be >= 0, got {batch_size}")
    if registry is None:
        return batch_size
    registered = registry.count(since=since)
    registered_ids = {r.trial_id for r in registry.load_all()}
    unregistered_in_batch = max(batch_size - len(registered_ids), 0)
    return registered + unregistered_in_batch
