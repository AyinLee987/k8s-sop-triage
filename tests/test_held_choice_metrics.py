"""Synthetic R381 controls, releases and repeated signals."""

import json
from copy import deepcopy

import pytest

from scripts.held_choice_metrics import decide, measure


def _sample():
    rows = {
        "z": {"T": "red", "M": "blue", "target": "red", "interface": "gray"},
        "a": {"T": "red", "M": "blue", "target": "blue", "interface": "gray"},
    }
    answers = {
        k: {
            a: {"service": row["target" if a == "N" else a], "dispatch": "send"}
            for a in ("T", "M", "N")
        }
        for k, row in rows.items()
    }
    return rows, answers


def test_repeat_even_when_gains_are_not_yet_confirmed():
    rows, first = _sample()
    trial = decide(rows, [first])
    assert trial["repeat"] and not trial["advance"] and not trial["repeated"]
    result = decide(rows, [first, deepcopy(first)])
    assert json.loads(json.dumps(result)) == result
    assert result["advance"] and not result["repeat"]
    assert result["repeated"] == ["a", "z"]
    assert result["services"] == ["blue", "red"]
    p = result["passes"][0]
    assert p["arms"]["N"]["net"] == 2
    assert p["arms"]["M"]["follow_send"] == 2
    assert p["controls"]["T"]["net"] == p["controls"]["M"]["net"] == 0
    assert p["controls"]["interface"]["net"] == -2
    assert p["cases"]["a"]["N"]["matches"] == ["M"]


def test_hidden_hold_is_weak_but_visible_hold_is_neither():
    rows, answers = _sample()
    answers["a"]["N"]["dispatch"] = "hold"
    answers["z"]["M"]["dispatch"] = "hold"
    result = decide(rows, [answers])
    assert not result["repeat"]
    p = result["passes"][0]
    assert p["strong"] == [] and p["weak"] == ["a"]
    assert p["arms"]["M"]["follow"] == 2
    assert p["arms"]["M"]["follow_send"] == 1
    assert p["arms"]["M"]["hold"] == 1


def test_unrelated_wrong_choice_or_both_wrong_do_not_qualify():
    rows, answers = _sample()
    answers["a"]["T"]["service"] = "other"
    rows["z"]["target"] = answers["z"]["N"]["service"] = "other"
    p = measure(rows, answers)
    assert p["strong"] == p["weak"] == []


@pytest.mark.parametrize("arm", ["T", "M", "N"])
def test_missing_in_one_pass_preserves_margins_and_blocks_comparison(arm):
    rows, first = _sample()
    rows["x"] = dict(rows["z"])
    first["x"] = deepcopy(first["z"])
    second = deepcopy(first)
    second["x"][arm] = None
    result = decide(rows, [first, second])
    assert result["repeated"] == ["a", "z"] and not result["advance"]
    p = result["passes"][1]
    assert p["incomplete"] == ["x"] and p["complete"] == 2
    assert p["arms"][arm]["missing"] == 1
    assert p["paired"][arm]["missing"] == 0
    assert p["controls"]["interface"]["wrong"] == 2
    assert not p["gates"]["complete"]


@pytest.mark.parametrize("bad_pass", [0, 1])
def test_hidden_mistake_relative_to_either_visible_arm_blocks_release(bad_pass):
    rows, first = _sample()
    rows["x"] = dict(rows["z"])
    first["x"] = deepcopy(first["z"])
    passes = [deepcopy(first), deepcopy(first)]
    passes[bad_pass]["x"]["N"]["service"] = "blue"
    result = decide(rows, passes)
    assert result["passes"][bad_pass]["new_wrong"] == {"T": ["x"], "M": []}
    assert not result["advance"]


def test_tying_interface_is_insufficient():
    rows, answers = _sample()
    for r in rows.values():
        r["interface"] = r["target"]
    result = decide(rows, [answers, answers])
    assert not result["advance"]
    assert not result["passes"][0]["gates"]["beats_direct_interface"]


def test_same_service_and_nonoverlap_cannot_pass():
    rows, answers = _sample()
    rows["a"] = dict(rows["z"])
    answers["a"] = deepcopy(answers["z"])
    result = decide(rows, [answers, answers])
    assert len(result["repeated"]) == 2 and not result["gates"]["cross_service"]
    other = deepcopy(answers)
    other["z"]["N"]["dispatch"] = "hold"
    result = decide(rows, [answers, other])
    assert result["repeated"] == ["a"] and not result["advance"]


def test_reject_missing_slots_and_bad_values():
    rows, answers = _sample()
    with pytest.raises(ValueError):
        decide(rows, [])
    answers["a"]["T"]["dispatch"] = "invalid"
    with pytest.raises(ValueError):
        measure(rows, answers)
    del answers["a"]["T"]
    with pytest.raises(ValueError):
        measure(rows, answers)
