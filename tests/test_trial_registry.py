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
    assert effective_trials(7) == 7
    assert effective_trials(0) == 0


def test_effective_trials_counts_registered_plus_unregistered(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    for i in range(3):
        reg.record(f"t{i}", f"f{i}")
    # Batch of 5, none registered: 3 registered + 2 fresh = 5.
    assert effective_trials(5, reg) == 5
    # Batch no larger than the registry: denominator stays at registry size.
    assert effective_trials(2, reg) == 3
    # Since-restriction drops the old trials from the registered count; the
    # 3 batch members already registered (any time) are not re-counted as
    # fresh, leaving only the 2 never-registered ones.
    assert effective_trials(5, reg, since="2099-01-01") == 2


def test_effective_trials_rejects_negative_batch(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    with pytest.raises(ValueError):
        effective_trials(-1, reg)


def test_jsonl_lines_are_valid_json_objects(tmp_path):
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    reg.record("t1", "x", metrics={"ic": 0.1, "tags": ["a", "b"]})
    line = (tmp_path / "trials.jsonl").read_text(encoding="utf-8").strip()
    parsed = json.loads(line)
    assert parsed["trial_id"] == "t1"
    assert parsed["metrics"]["tags"] == ["a", "b"]
