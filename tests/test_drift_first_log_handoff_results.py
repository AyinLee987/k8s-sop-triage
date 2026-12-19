"""Replay the six one-shot reader responses against the precommitted matched pairs."""

from pathlib import Path

import pytest
from first_log_handoff import digest, score

from triage import holmes_io

_DATA = holmes_io.parse_object(
    (Path(__file__).parent / "fixtures/first_log_handoff_results.json").read_bytes()
)


def test_sealed_desks_are_complete_in_the_predeclared_order():
    assert _DATA["protocol"] == "d4000d9454bd4eed649ffab5427c0c3aae64b3eb"
    assert [(r["wave"], r["case"], r["view"]) for r in _DATA["readers"]] == [
        (1, "a", "full"),
        (1, "b", "short"),
        (1, "c", "full"),
        (2, "a", "short"),
        (2, "b", "full"),
        (2, "c", "short"),
    ]
    for row in _DATA["readers"]:
        assert row["sha256"] == digest(row["case"], row["view"] == "short")


@pytest.mark.parametrize("case,issued,receipts", [("a", [3], [2]), ("b", [3, 5], [2, 1]), ("c", [], [])])
def test_reader_pairs_agree_including_arrivals_and_explicit_no_finding(case, issued, receipts):
    replies = [r for r in _DATA["readers"] if r["case"] == case]
    a, b = [score(case, r["view"] == "short", r["body"]) for r in replies]
    assert a == b
    assert a["state"] == "checked" and not a["missed"] and not a["unverified"]
    assert a["reported_count"] == len(issued)
    assert a["paired_matches"] == a["first_issued"] == issued
    assert [r["receipt"] for r in a["citations"]] == receipts
    if issued:
        assert a["reported_turn"] == a["first_turn"] == 2
        assert a["exact_first"] is True
    else:
        assert a["reported_turn"] is a["first_turn"] is a["exact_first"] is None
