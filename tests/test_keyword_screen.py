"""Separate missing rules, negative matches and failed dispatches in temporary keyword screens."""

from copy import deepcopy

import pytest
from test_batch_answer_binding import batch_setup
from test_batch_usage import row

from scripts import holmes_batch as batch
from triage import keyword_screen

CAUSE = {"object": {"name": "store"}, "accept_cause_keywords": ["LIMIT"], "key_evidence": ["250m"]}


@pytest.mark.parametrize(
    "answer,hits", [("STORE Limit 250m", True), ("limit", False), ("250m", False), ("store", False)]
)
def test_keyword_coverage_is_independent_of_positive_match(answer, hits):
    grade = batch.grade(answer, CAUSE)
    assert grade["auto_correct"] is hits
    assert grade["keyword_status"] == ("matched" if hits else "unmatched")
    assert grade["object_mentioned"] == ("store" in answer.lower())
    assert grade["cause_hits"] == (["LIMIT"] if "limit" in answer.lower() else [])
    assert grade["evidence_hits"] == (["250m"] if "250m" in answer else [])


@pytest.mark.parametrize("missing", ["accept_cause_keywords", "key_evidence"])
@pytest.mark.parametrize("empty", [True, False])
@pytest.mark.parametrize("answer", ["", "store LIMIT 250m"])
@pytest.mark.parametrize("position", [0, 1, 2])
def test_one_missing_rule_abstains_for_the_whole_investigation(missing, empty, answer, position):
    causes = [deepcopy(CAUSE) for _ in range(3)]
    if empty:
        causes[position][missing] = []
    else:
        del causes[position][missing]
    expected = dict(causes[0], also=causes[1:])
    original = deepcopy(expected)
    grade = batch.grade(answer, expected)
    assert expected == original
    assert grade["keyword_status"] == "missing_rules" and grade["auto_correct"] is None
    assert [p["ok"] for p in grade["root_causes"]] == [
        None if i == position else bool(answer) for i in range(3)
    ]


def test_missing_cause_vocabulary_retains_evidence_noise_and_decoy_mentions():
    expected = {"object": {"name": "store"}, "key_evidence": ["250m"], "not_cause": [{"name": "other"}]}
    grade = batch.grade("other STORE 250m task", expected, noise_keywords=("Task",))
    assert grade["object_mentioned"] and grade["evidence_hits"] == ["250m"] and not grade["cause_hits"]
    assert grade["decoy_named"] == ["other"] and grade["noise_named"] == ["Task"]
    assert grade["auto_correct"] is None and grade["keyword_status"] == "missing_rules"


def test_mixed_summary_uses_only_screened_completed_runs_in_match_denominator():
    rows = [
        row(1, grade=batch.grade("limit 250m", CAUSE)),
        row(2, repeat=2, grade=batch.grade("limit", CAUSE)),
        row(3, repeat=3, grade=batch.grade("limit 250m", {})),
        row(4, repeat=4, grade={"auto_correct": False}),
        row(5, repeat=5, grade={"auto_correct": True}),
        row(6, repeat=6, grade=None, error="pilot_timeout"),
    ]
    previous = deepcopy(rows)
    summary = batch.summarise(rows, ["X"])
    assert "| X | 6 (1 failed) | 1/2 | 1 | 2 | 0/5 |" in summary
    assert "Runs: 5 finished, 1 failed" in summary
    assert "Keyword matches among eligible answers 1/2. Missing rules 1. Unverified rules 2." in summary
    assert "all wrong" not in summary and "1/5 correct" not in summary
    assert "| All | 6 | 21 |" in summary and rows == previous


@pytest.mark.parametrize(
    "state,value",
    [
        ("matched", 1),
        ("matched", False),
        ("unmatched", True),
        ("unmatched", 0),
        ("missing_rules", False),
        ("unknown", True),
        (None, False),
        ([], True),
    ],
)
def test_inconsistent_state_is_unverified(state, value):
    item = row(1, grade={"keyword_status": state, "auto_correct": value})
    assert keyword_screen.counts([item]) == ("n/a", 0, 1)
    assert "unverified" in keyword_screen.progress(item)


def test_completed_but_unevaluable_is_never_retried_or_reported_as_wrong(tmp_path, monkeypatch, capsys):
    attempts, folder = batch_setup(tmp_path, monkeypatch)
    assert batch.main() == batch.main() == 0
    assert len(attempts) == 1
    output = capsys.readouterr()
    assert "needs grading" in output.out and "WRONG?" not in output.out
    (item,) = batch.read_runs(folder / "runs.jsonl")
    assert not item.get("error") and item["grade"]["auto_correct"] is None
    summary = (folder / "summary.md").read_text(encoding="utf8")
    assert "Keyword matches among eligible answers n/a. Missing rules 1. Unverified rules 0." in summary
    assert "successes for 1/1 planned" in summary and "| Successful | 1 | 17 |" in summary
