"""Tests for research_core.factor_lab.trial_registry."""

from __future__ import annotations

import json

import pytest

from research_core.factor_lab.trial_registry import (
    TrialRegistry,
    effective_trials,
)


def test_record_and_load_roundtrip(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    assert reg.load_all() == []
    assert reg.count() == 0

    reg.record("t1", "mom_5d", expression="Ref($close,5)", outcome="fail",
               metrics={"ic": 0.01})
    reg.record("t2", "mom_10d", outcome="pass", metrics={"ic": 0.08})
    records = reg.load_all()
    assert [r.trial_id for r in records] == ["t1", "t2"]
    assert records[0].expression == "Ref($close,5)"
    assert records[1].metrics == {"ic": 0.08}
    assert reg.count() == 2


def test_record_creates_parent_dirs_and_iso_timestamp(tmp_path):
    reg = TrialRegistry(tmp_path / "a" / "b" / "trials.jsonl")
    rec = reg.record("t1", "x")
    assert rec.timestamp.endswith("+00:00") or rec.timestamp.endswith("Z")
    assert (tmp_path / "a" / "b" / "trials.jsonl").exists()


def test_missing_file_reads_as_empty(tmp_path):
    reg = TrialRegistry(tmp_path / "nope.jsonl")
    assert reg.load_all() == []
    assert reg.count() == 0
    assert reg.count_malformed() == 0


def test_malformed_lines_skipped_but_counted(tmp_path):
    path = tmp_path / "trials.jsonl"
    good = {"trial_id": "t1", "name": "x", "expression": "", "outcome": "fail",
            "metrics": {}, "timestamp": "2026-12-15T00:00:00+00:00"}
    path.write_text(
        json.dumps(good) + "\n" + "not json\n" + "[1,2,3]\n", encoding="utf-8"
    )
    reg = TrialRegistry(path)
    records = reg.load_all()
    assert len(records) == 1
    assert records[0].trial_id == "t1"
    assert reg.count_malformed() == 2


def test_count_since_filters_by_timestamp(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    reg.record("old", "a", timestamp="2026-12-01T00:00:00+00:00")
    reg.record("new", "b", timestamp="2026-12-14T00:00:00+00:00")
    assert reg.count() == 2
    assert reg.count(since="2026-12-10") == 1
    assert reg.count(since="2027-01-01") == 0


def test_effective_trials_without_registry_is_batch_size():
    assert effective_trials(batch_size=7) == 7
    assert effective_trials(batch_size=0) == 0


def test_effective_trials_union_of_history_and_batch(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    for tid in ["A", "B", "C"]:
        reg.record(tid, f"fac_{tid}", timestamp="2026-12-10T00:00:00+00:00")
    # Union of {A,B,C} with the batch IDs — not registry size + batch size.
    assert effective_trials(["D", "E"], reg) == 5
    assert effective_trials(["B", "D"], reg) == 4
    assert effective_trials(["A", "B"], reg) == 3
    # History entirely before `since`: only the batch counts.
    assert effective_trials(["D", "E"], reg, since="2026-12-14") == 2


def test_effective_trials_duplicate_registration_counted_once(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    for tid in ["A", "B", "C"]:
        reg.record(tid, f"fac_{tid}", timestamp="2026-12-10T00:00:00+00:00")
    reg.record("A", "fac_A", timestamp="2026-12-11T00:00:00+00:00")
    # A registered twice is still one trial in the union.
    assert effective_trials(["D", "E"], reg) == 5


def test_effective_trials_all_outcomes_count(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    reg.record("A", "x", outcome="pass")
    reg.record("B", "y", outcome="fail")
    reg.record("C", "z", outcome="abandoned")
    assert effective_trials(["D"], reg) == 4


def test_effective_trials_research_family_scopes_history(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    reg.record("A", "x", research_family="mom")
    reg.record("B", "y", research_family="reversal")
    assert effective_trials(["C"], reg, research_family="mom") == 2
    assert effective_trials(["B"], reg, research_family="mom") == 2


def test_effective_trials_with_registry_requires_batch_ids(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    reg.record("A", "x")
    # A bare batch size cannot tell which members overlap the ledger.
    with pytest.raises(ValueError, match="batch_trial_ids"):
        effective_trials(5, reg)


def test_effective_trials_rejects_negative_batch(tmp_path):
    with pytest.raises(ValueError):
        effective_trials(batch_size=-1)
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    with pytest.raises(ValueError):
        effective_trials(["A"], reg, batch_size=-1)


def test_jsonl_lines_are_valid_json_objects(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    reg.record("t1", "x", metrics={"ic": 0.1, "tags": ["a", "b"]})
    line = (tmp_path / "trials.jsonl").read_text(encoding="utf-8").strip()
    parsed = json.loads(line)
    assert parsed["trial_id"] == "t1"
    assert parsed["metrics"]["tags"] == ["a", "b"]
