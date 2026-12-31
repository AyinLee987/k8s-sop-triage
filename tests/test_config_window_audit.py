from scripts import config_window_audit as m


def test_scope_only_uses_available_pages_and_does_not_borrow_another_window():
    record = {
        "cut": 8,
        "turns": {"2": 8, "3": 9},
        "cells": {
            "1": {"events": [[2, True, True, True, "both"]], "possible": [[3, "both"]]},
            "2": {"events": [[3, True, False, False, "both"]], "possible": []},
        },
    }
    start = m.states(record, True)
    assert list(start) == ["1"] and start["1"]["strict_loss"] and start["1"]["fallback"]
    end = m.states(record, False)
    assert end["1"]["alternate_both"] and not end["1"]["strict_loss"]
    assert end["2"]["fragment"] and not end["2"]["visible"]


def test_gate_depends_on_distinct_questions_and_cost():
    x = {"strict": ["FL05-r1", "FL05-r2"]}
    assert not m.decision(x, {"lost": 1})
    x["strict"].append("FL09-r1")
    assert m.decision(x, {"lost": 1}) and not m.decision(x, {"lost": 0})


def test_no_assignment_loss_claim_based_on_fragments():
    doc = m.verified()
    assert not doc["extend"]
    for phase, count, partial, d in (("early", 279, 12, 12), ("full", 314, 14, 14)):
        layer = doc[phase]
        assert layer["items"]["raw"][0] == count
        assert layer["items"]["visible"][0] == 0
        assert layer["items"]["fragment"][0] == partial
        assert layer["unknown"] == {"unbound": 21, "unsupported_object": 18}
        assert doc["impact"][phase]["D"] == d
        assert doc["impact"][phase]["F"] == 1
        assert doc["impact"][phase]["mismatch"] == 0
        assert doc["impact"][phase]["lost"] == d - 1
