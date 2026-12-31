"""Invented ticket registrations and visible columns only."""

import json
from copy import deepcopy

import pytest

from scripts.ticket_first_score import score


def _fixture():
    names = ["store", "billing", "search"]
    first = {
        k: {"service": "search", "dispatch": "send", "sha": "private"} for k in "abcdef"
    }
    labels = {k: {"service": "store", "fault": "cpu"} for k in "abcdef"}
    metrics = [["store-db_cpu", 100], ["search_cpu", 50]]
    metrics += [[f"billing_{i}", 20 - i] for i in range(18)]
    pages = {k: {"eligible": True, "metrics": deepcopy(metrics)} for k in first}
    return first, labels, pages, names


def test_missing_and_unavailable_tickets_are_distinct_from_mistakes():
    first, labels, pages, names = _fixture()
    first["a"]["service"] = "store"
    first["b"]["dispatch"] = "hold"
    first["c"] = None
    del first["d"]
    pages["d"] = {"eligible": False, "metrics": [["store_cpu", 2]]}
    labels["e"] = {"service": "unavailable", "fault": "delay"}
    labels["f"] = {"service": "search", "fault": "delay"}
    inputs = first, labels, pages, names
    before = deepcopy(inputs)
    out = score(*inputs)
    assert before == inputs and "private" not in json.dumps(out)
    assert (out["n"], out["eligible"], out["valid"]) == (6, 5, 4)
    assert out["insufficient"] == ["d"]
    assert out["missing"] == ["c"]
    assert out["outside"] == ["e"]
    assert out["all"]["correct"] == ["a", "f"]
    assert out["all"]["wrong"] == ["b", "e"]
    assert out["hold"]["wrong"] == ["b"]
    assert out["send"]["wrong"] == ["e"]
    assert out["all"]["selectable_wrong"] == ["b"]
    assert out["by_fault"]["delay"]["send_wrong"] == 1
    assert out["by_service"]["store"]["hold_wrong"] == 1
    metric = out["metric"]
    assert metric["all"]["hit"] == 4
    assert metric["eligible"]["hit"] == 3
    assert metric["valid"]["hit"] == 2
    assert metric["valid"]["coverage"] == 3
    assert metric["win"] == ["f"] and metric["loss"] == ["b"]


def test_ties_follow_displayed_services_and_top20_coverage_is_independent():
    first, labels, pages, names = _fixture()
    pages["a"]["metrics"][1] = ["store_mem", 100]
    pages["b"]["metrics"][1][1] = 100
    pages["c"]["metrics"] = [[f"store_{i}", 3] for i in range(20)]
    pages["d"]["metrics"][0] = ["outside_mem", 100]
    pages["e"] = {"eligible": False, "metrics": []}
    del first["e"]
    metric = score(first, labels, pages, names)["metric"]
    assert metric["picks"] == {
        "a": "store",
        "b": None,
        "c": None,
        "d": None,
        "e": None,
        "f": "store",
    }
    assert metric["valid"]["missing"] == ["b", "c", "d"]
    assert metric["all"]["uncovered"] == ["d", "e"]
    assert metric["valid"]["coverage"] == 4


def test_only_selectable_errors_supply_the_two_services_and_five_tickets():
    args = _fixture()
    first, labels, _, _ = args
    labels["a"]["service"] = "unavailable"
    assert not score(*args)["advance"]
    labels["b"]["service"] = "billing"
    assert score(*args)["send_eligible"]
    first["b"]["dispatch"] = "hold"
    result = score(*args)
    assert result["advance"] and not result["send_eligible"]
    assert len(result["send"]["wrong"]) == 5
    first["c"] = None
    assert not score(*args)["advance"]


def test_no_registration_cannot_trigger_the_next_stage():
    first, labels, pages, names = _fixture()
    out = score(dict.fromkeys(first), labels, pages, names)
    assert out["valid"] == 0 and out["metric"]["valid"]["n"] == 0
    assert not out["advance"] and not out["send_eligible"]
    assert not out["all"]["wrong"] and not out["metric"]["loss"]


def test_mismatched_keys_and_out_of_range_model_answers_are_rejected():
    first, labels, pages, names = _fixture()
    first["a"]["service"] = "unavailable"
    with pytest.raises(ValueError):
        score(first, labels, pages, names)
    del first["a"]
    with pytest.raises(ValueError):
        score(first, labels, pages, names)
