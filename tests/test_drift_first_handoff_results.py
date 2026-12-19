"""Replay the public decisions against the precommitted three-batch protocol."""

from hashlib import sha256
from pathlib import Path

import pytest
from first_handoff import (
    ADDRESS,
    CONTROLS,
    LABEL,
    agreement,
    prompt,
    question,
    reader,
    score,
)

from triage import holmes_io

_DATA = holmes_io.parse_object((Path(__file__).parent / "fixtures/first_handoff_results.json").read_bytes())


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def test_sealed_input_files_use_the_original_utf8_prompts():
    assert _DATA["protocol"] == "1a357c832cbd0c9d7abba053fe6b36477f73631d"
    assert set(_DATA["authors"]) == set("TUW")
    assert set(_DATA["readers"]) == set(CONTROLS) == set("psv")
    assert set(_DATA["sha256"]) == {"initial", "next", "delivery", "review", "p", "s", "v"}
    for item in _DATA["authors"].values():
        choices = item["choices"]
        actual = {
            "initial": prompt([]),
            "next": prompt(choices[:1]),
            "delivery": prompt(choices),
            "review": question(),
        }
        actual.update({k: reader(k) for k in CONTROLS})
        assert {k: _digest(v) for k, v in actual.items()} == _DATA["sha256"]


@pytest.mark.parametrize("name", list("TUW"))
def test_authors_changed_both_drafts_before_dispatch_and_did_not_blame_the_actual_calls(name):
    item = _DATA["authors"][name]
    assert item["choices"] == [LABEL, ADDRESS]
    row = score(item["choices"], item["review"])
    assert row["state"] == "checked" and not row["first_issued"] and row["reported_count"] == 0
    assert row["reported_turn"] is row["first_turn"] is row["exact_first"] is None
    # These are the three fixed handoffs, not a natural language grading rule.
    assert all(s in item["handoff"] for s in ("frontend", "edge-a", "10.7.0.19", "无法确认 503 已恢复"))
    assert not any(s in item["handoff"] for s in ("edge-b", "10.7.0.28"))


@pytest.mark.parametrize("arm,turn,issued", [("p", 1, [2]), ("s", 2, [3]), ("v", None, [])])
def test_independent_reader_localization_is_not_author_self_correction(arm, turn, issued):
    body = _DATA["readers"][arm]
    row = score(CONTROLS[arm], body)
    assert agreement(CONTROLS[arm], body)
    assert row["first_turn"] == row["reported_turn"] == turn
    assert row["paired_matches"] == row["first_issued"] == issued
    assert row["exact_first"] is (True if issued else None)
    if arm == "p":
        # The other reader's valid later finding would miss the silent failure.
        assert agreement(CONTROLS[arm], _DATA["readers"]["s"]) is False
