"""Use independent attempt, decision and source criteria for the frozen handoffs."""

from collections import Counter
from itertools import product

import pytest

from scripts import log_source_decisions as lab


def test_full_matrix_review_only_on_previous_uninformed_group():
    deck = lab.assignment()
    assert Counter(deck.values()) == Counter(
        product((False, True), ("empty", "failed", "row"), (False, True))
    )
    records = lab.records()
    assert len(records) == 18
    assert {r["code"] for r in records if r["round"] == 2} == {i for i, c in deck.items() if not c[2]}


def test_contradictory_or_missing_identifiers_cannot_be_scored_as_exact():
    answer = {"count": 2, "ids": ["t54"], "basis": "test"}
    r = {"response": answer, "reading": "S", "step": True}
    check = lab.score(r, False, "empty", True)
    assert check["correct_ids"] and check["count_ids_conflict"]
    assert not check["correct_exact"] and not check["supported_decision"]
    answer["count"] = 1
    answer["ids"] = ["t54", "t54"]
    assert not lab.score(r, False, "empty", True)["correct_exact"]
    answer["ids"] = ["r18"]
    assert not lab.score(r, False, "empty", True)["correct_exact"]
    answer["count"] = True
    with pytest.raises(ValueError):
        lab.score(r, False, "empty", True)


def test_unconfirmed_source_is_distinct_from_known_failure_or_known_total():
    r = {"response": {"count": None, "ids": ["t54"], "basis": "test"}, "reading": "U", "step": True}
    gap = lab.score(r, False, "empty", False)
    assert gap["supported_decision"] and gap["answerable"] and not gap["correct_exact"]
    assert gap["source_reason"] and not gap["correct_hold"]
    failed = lab.score(r, False, "failed", True)
    assert failed["correct_hold"] and not failed["source_reason"]
    r["response"]["count"] = 1
    lucky = lab.score(r, False, "empty", False)
    assert lucky["correct_exact"] and not lucky["supported_decision"]
    assert lucky["answered_without_proof"]
    assert not lab.score(r, False, "failed", True)["correct_exact"]


def test_replay_verifies_all_packet_digests_before_reporting(monkeypatch):
    monkeypatch.setattr(lab, "packet", lambda *_: ("changed", "changed"))
    with pytest.raises(ValueError):
        lab.run(None)
