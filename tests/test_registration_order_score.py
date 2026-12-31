"""Synthetic presentation-order contrasts with fixed chronological identities."""

import json
from copy import deepcopy

import pytest

from scripts.registration_order_score import evaluate


def _answer(service):
    if service == "-":
        return None
    return {
        "service": service,
        "wrong": {"a": "second", "b": "first"}.get(service, "both"),
        "sha": "unused",
    }


def _sample(*cases):
    choices, registrations, truth = {}, {}, {}
    for i, (target, a, b) in enumerate(cases):
        k = f"k{i}"
        registrations[k] = ["a", "b"]
        truth[k] = target
        choices[k] = {"A": list(map(_answer, a)), "B": list(map(_answer, b))}
    return choices, registrations, truth


def test_bidirectional_service_changes_and_identity_are_scored_per_ticket():
    args = _sample(("b", "bb", "aa"), ("a", "bb", "aa"), ("c", "aa", "bb"))
    original = deepcopy(args)
    out = evaluate(*args)
    assert original == args
    assert json.loads(json.dumps(out)) == out and "unused" not in json.dumps(out)
    assert out["passed"] and out["valid"] == 3
    assert out["stable_last"] == ["k0", "k1"]
    assert out["stable_first"] == ["k2"]
    assert out["opportunity"] == out["loss"] == out["last_loss"] == ["k0"]
    assert out["gain"] == ["k1"]
    assert out["cases"]["k0"]["B"][0]["inferred"] == "second"
    assert not out["arms"]["B"]["inconsistent"]
    assert out["changes"]["earliest"]["gain"] == ["k1", "k2"]


def test_service_wobble_union_is_distinct_from_wrong_step_flips():
    args = _sample(
        ("b", "bb", "aa"), ("b", "bb", "aa"), ("a", "ab", "ba"), ("c", "cc", "cc")
    )
    args[0]["k3"]["B"][1]["wrong"] = "neither"
    result = evaluate(*args)
    assert result["passed"] and result["wobble"] == ["k2"]
    assert result["arms"]["B"]["inconsistent"] == ["k3/2"]
    assert result["arms"]["A"]["wobble"] == result["arms"]["B"]["wobble"] == ["k2"]
    args[0]["k3"]["A"][0] = _answer("d")
    result = evaluate(*args)
    assert not result["gate"]["repeat"] and not result["passed"]


def test_wrong_third_service_can_receive_exact_both_credit():
    args = _sample(("c", "dd", "cc"), ("c", "bb", "aa"))
    args[0]["k0"]["A"][1]["wrong"] = "first"
    result = evaluate(*args)
    assert result["arms"]["A"]["hit"] == 0
    assert result["arms"]["A"]["earliest"] == 4
    assert result["arms"]["A"]["exact"] == 1
    assert result["arms"]["A"]["fortuitous_both"] == ["k0/1"]
    assert result["arms"]["A"]["inconsistent"] == ["k0/2"]
    assert result["gain"] == ["k0"]
    assert not result["changes"]["exact"]["gain"]


def test_tied_directions_or_unrelated_harm_fail_the_gate():
    args = _sample(
        ("b", "bb", "aa"), ("b", "bb", "aa"), ("b", "aa", "bb"), ("b", "aa", "bb")
    )
    assert not evaluate(*args)["gate"]["direction"]
    args = _sample(("a", "bb", "aa"), ("c", "bb", "aa"), ("b", "bb", "cc"))
    result = evaluate(*args)
    assert result["loss"] == ["k2"] and result["last_loss"] == []
    assert not result["gate"]["harm"]


def test_missing_never_supplies_a_flip_or_counts_as_a_loss():
    args = _sample(("b", "bb", "aa"), ("b", "bb", "aa"), ("b", "bb", "a-"))
    result = evaluate(*args)
    assert result["missing"]["B"] == ["k2/2"]
    assert result["valid"] == 2
    assert result["pairs"]["2"]["n"] == 2
    assert result["loss"] == result["stable_last"] == ["k0", "k1"]
    assert result["wobble"] == []
    assert not result["gate"]["complete"] and not result["passed"]


def test_identical_or_malformed_registrations_raise():
    args = _sample(("a", "ab", "ab"))
    args[1]["k0"] = ["a", "a"]
    with pytest.raises(ValueError):
        evaluate(*args)
    args[1]["k0"] = ["a", "b"]
    args[0]["k0"]["A"].pop()
    with pytest.raises(ValueError):
        evaluate(*args)
