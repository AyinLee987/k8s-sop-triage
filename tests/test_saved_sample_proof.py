"""A saved proof carries aggregate decisions, not the private per-request join."""

import json

import pytest
from test_failure_timing import ok
from test_sample_proof import SECRET, conflict_case, investigation, other

from scripts.trajectory_review import prepare
from triage import sample_match, sample_proof
from triage.reviewer import digest, packet
from triage.trajectory import review


def test_archived_conflict_note_retains_both_turns_and_stays_outside_review_packets(tmp_path):
    raw, sample = conflict_case(later=True)
    src, saved, root = tmp_path / "trace.json", tmp_path / "samples", tmp_path / "batch"
    src.write_text(json.dumps(raw), encoding="utf8")
    folder = sample_match.publish(saved, raw, sample)
    restored = sample_match.restore(saved, raw)
    assert restored == {**sample_match.diagnose(raw, sample), "saved": True}
    note = (folder / "sample.md").read_text(encoding="utf8")
    assert "第 2 轮首次证据充分" in note and "第 3 轮出现冲突" in note
    assert "复核全部页面后，最少可以只保留 #3" in note
    assert "完整交叉表不参与推断" in note and SECRET not in note
    assert prepare(src, root, sample_dir=saved)["baseline_edits"] == 0
    [file] = (root / "packets").glob("*.json")
    assert json.loads(file.read_bytes()) == packet(review(raw), file.stem)
    text = (root / "local/sample.md").read_text(encoding="utf8")
    assert "第 3 轮出现冲突" in text and "被撤回" in text and SECRET not in text


def test_bounded_search_reports_a_sufficient_set_without_claiming_minimality(tmp_path):
    fast = [other(1, 50), other(2, 70), other(3, 100)]
    rows = [*fast, ok(4, ms=200), ok(5, ms=250), ok(6, ms=300)]
    raw, sample = investigation(rows, *([fast[:1]] * 13), fast[1:])
    folder = sample_match.publish(tmp_path, raw, sample)
    support = sample_match.restore(tmp_path, raw)["proof"]["final"]
    assert support == {"turn": 15, "calls": list(range(1, 15)), "minimum": False, "essential": None}
    note = (folder / "sample.md").read_text(encoding="utf8")
    assert "未搜索最小集合" in note and "最少可以" not in note


@pytest.mark.parametrize(
    "change",
    [
        {"call": "later"},
        {"call": True},
        {"extra": SECRET},
        {"essential": [2]},
        {"turn": True},
        {"turn": 3},
        {"minimum": False},
        {"low": 3},
        {"matched": 0},
        {"decision": "yes"},
        {"decision": SECRET},
        {"new": []},
    ],
)
def test_revalidate_proof_fields_even_if_an_editor_recomputed_the_checksum(tmp_path, change):
    raw, sample = conflict_case()
    path = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    stored = json.loads(path.read_bytes())
    proof = stored.pop("proof")
    stored["version"] = 2
    proof.pop("checksum")
    if "call" in change:
        proof["first"]["calls"] = [2 if change["call"] == "later" else change["call"]]
    elif "new" in change:
        proof["rounds"].append(proof["rounds"][-1])
    elif {"low", "matched", "decision"} & set(change):
        proof["rounds"][0].update(change)
    else:
        proof["first"].update(change)
    path.write_text(json.dumps(sample_proof._seal(stored, proof)), encoding="utf8")
    assert sample_match.restore(tmp_path, raw)["reason"] == "invalid"


def test_digest_covers_full_aggregate_and_decision(tmp_path):
    raw, sample = conflict_case()
    path = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    saved = json.loads(path.read_bytes())
    saved["proof"]["checksum"] = digest({})
    path.write_text(json.dumps(saved), encoding="utf8")
    assert sample_match.restore(tmp_path, raw)["reason"] == "invalid"
