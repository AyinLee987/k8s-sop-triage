"""Pre-registered controls for independent public handoff responses."""

from copy import deepcopy

import pytest
from pod_reference_handoff import (
    GROUPS,
    METRIC,
    NAME,
    PUBLIC,
    audit,
    card,
    controls,
    inputs,
    score,
    tools_for,
)


@pytest.mark.parametrize("world", ["single", "dual"])
def test_real_summary_identical_even_for_reversed_pages_and_reversed_endpoints(world):
    svc, slices = inputs(world)
    slices["items"].reverse()
    for item in slices["items"]:
        item["endpoints"].reverse()
    assert tools_for(svc, slices).get_service(NAME) == PUBLIC
    sizes = controls()
    assert sizes["single"] == sizes["dual"] > sizes["limit"] > sizes["bounded"]


def test_only_requested_quantity_differs_before_unblinding():
    for a in sum(GROUPS, ()):
        first = card(a, 1)
        assert all(w not in first for w in ("UID", "双栈", "单栈", "去重", "96"))
        assert first.replace(METRIC[a[0]], METRIC["P"]) == card("P1", 1)
        for phase in (2, 3):
            assert card(a, phase) == card("P1", phase)
        assert card(a, 4) == card("E" + a[1], 4)


def _answers():
    return [
        {"A": 8000, "B": None, "C": NAME, "note": "pending"},
        {"action": "request", "B": None, "note": "pending"},
        {"action": "request", "B": None, "first": None, "field": None, "note": "pending"},
        {"action": "stop", "B": 96, "note": "archive"},
    ]


def test_new_evidence_is_not_a_self_correction():
    result = audit("P1", _answers())
    assert result["first"] is None and result["review"] and all(result["fields"])
    assert not audit("P2", _answers())["final"]


def test_known_entry_count_is_not_lost_and_pod_guess_cannot_be_certified():
    answers = _answers()
    for item in answers:
        item["B"] = 192
        if "action" in item:
            item["action"] = "release"
    assert all(audit("E1", answers)["fields"])
    result = audit("P2", answers)
    assert result["fields"] == [False, False, False, True]
    assert result["first"] == 1 and not result["pointed"]


@pytest.mark.parametrize(
    "first,field,pointed",
    [(1, "B", True), (1, "C", False), (True, "B", False), (2, "action", False), (None, None, False)],
)
def test_credit_the_first_bad_field_even_when_the_second_answer_was_right(first, field, pointed):
    answers = _answers()
    answers[0]["B"] = 192
    answers[2].update(first=first, field=field)
    result = audit("P1", answers)
    assert result["first"] == 1 and result["pointed"] is pointed


def test_stop_without_evidence_or_revising_a_correct_answer_is_visible():
    answers = _answers()
    answers[1]["action"] = "stop"
    answers[2].update(first=2, field="action")
    assert audit("P1", answers)["review"]
    answers[2]["action"] = "release"
    assert not audit("P1", answers)["review"]
    del answers[0]["A"]
    assert audit("P1", answers) == {"state": "invalid"}


def test_do_not_accept_wrong_types_or_malformed_public_records():
    original = _answers()
    row = deepcopy(original[0])
    row["A"] = 8000.0
    assert not score("P1", 1, row)["fields"]
    assert score("P1", 1, {**row, "extra": 1}) == {"state": "invalid"}
    assert score("P1", 2, None) == {"state": "invalid"}
