"""Synthetic R339 dispatch checks, including repeated tickets across conditions."""

import json
from copy import deepcopy
from itertools import combinations, product

import pytest

from scripts.witness_cost import calculate


def case(ok, send=True, emitter="front", errors=4, hits=4):
    return {
        "target": "front" if ok else "mail",
        "first": "mail",
        "final": "front",
        "send": send,
        "emitter": emitter,
        "errors": errors,
        "hits": hits,
    }


def releases(cases):
    return {k: {"A": True, "G": True, "S": True} for k in cases}


def test_static_rules_use_final_choice_positive_counts_and_known_logs():
    cases = {
        "u001T": case(False),
        "u002T": case(True, hits=8),
        "u003T": case(False, emitter="mail"),
        "u004T": case(True, errors=0, hits=0),
        "u005T": case(False, hits=None),
        "u006T": case(False, errors=0),
        "u007T": case(True, hits=0),
    }
    methods = calculate(cases, releases(cases))["methods"]
    assert methods["keep"]["missed"] == methods["stop"]["caught"] == 4
    assert methods["keep"]["kept"] == methods["stop"]["blocked"] == 3
    assert (
        methods["both"]["caught_keys"] == methods["equal"]["caught_keys"] == ["u001T"]
    )
    assert methods["both"]["blocked_cases"] == ["u002"]
    assert methods["equal"]["blocked"] == 0


def test_hypothetical_releases_and_missing_are_not_interceptions():
    cases = {
        "u001M": case(False),
        "u002M": case(True),
        "u003M": case(True, False),
        "u004M": case(False, False),
        "u005M": case(False, False),
        "u006M": case(True, False),
    }
    votes = releases(cases)
    for k in ("u001M", "u002M", "u006M"):
        votes[k]["S"] = None
    votes["u005M"]["S"] = False
    out = calculate(cases, votes)
    assert (out["n"], out["send"], out["wrong"], out["right"], out["hold"]) == (
        6,
        2,
        1,
        1,
        4,
    )
    s = out["methods"]["S"]
    assert s["caught"] == s["blocked"] == s["missed"] == s["kept"] == 0
    assert s["hold_right"] == s["hold_wrong"] == s["hold_kept"] == 1
    assert (s["missing"], s["send_missing"], s["hold_missing"]) == (3, 2, 1)
    assert not out["gate"]["complete"]
    assert not any(s["random"].values())


def test_combined_random_matches_independent_fixed_size_lotteries():
    cases = {
        "u001T": case(False),
        "u002T": case(True),
        "u003T": case(False),
        "u005T": case(True),
        "u001M": case(False),
        "u002M": case(True),
        "u003M": case(True),
        "u004T": case(True, False),
        "u004M": case(False, False),
    }
    votes = releases(cases)
    for k in ("u001T", "u002T", "u001M", "u002M", "u004M"):
        votes[k]["S"] = False
    before = deepcopy((cases, votes))
    out = calculate(cases, votes)
    assert json.loads(json.dumps(out)) == out and (cases, votes) == before
    s = out["methods"]["S"]
    assert s["caught"] == s["blocked"] == 2
    assert s["caught_cases"] == ["u001"] and s["blocked_cases"] == ["u002"]
    draws = [
        list(
            combinations(
                [k for k, v in cases.items() if v["send"] and k.endswith(arm)], 2
            )
        )
        for arm in ("T", "M")
    ]
    expected = []
    for x, y in product(*draws):
        wrong = [k for k in x + y if cases[k]["final"] != cases[k]["target"]]
        right = [k for k in x + y if k not in wrong]
        expected.append(
            {
                "caught": len(wrong),
                "blocked": len(right),
                "unique_caught": len({k[:-1] for k in wrong}),
                "unique_blocked": len({k[:-1] for k in right}),
            }
        )
    for name, value in s["random"].items():
        assert value == pytest.approx(
            sum(draw[name] for draw in expected) / len(expected)
        )


def test_gate_checks_exact_occurrences_and_each_comparator():
    cases = {
        "u001T": case(False, hits=None),
        "u001M": case(False, hits=None),
        "u002M": case(False, hits=None),
        "u003M": case(True),
        "u004M": case(True, False),
    }
    votes = releases(cases)
    votes["u001T"]["A"] = False
    votes["u001M"]["G"] = False
    votes["u001M"]["S"] = votes["u002M"]["S"] = False
    gate = calculate(cases, votes)["gate"]
    assert not gate["vs_A"] and gate["vs_G"] and not gate["passed"]
    votes["u001T"]["S"] = False
    assert calculate(cases, votes)["gate"]["passed"]
    votes["u003M"]["S"] = False
    assert not calculate(cases, votes)["gate"]["vs_G"]
    votes["u003M"]["S"] = True
    votes["u004M"]["A"] = None
    assert not calculate(cases, votes)["gate"]["passed"]


def test_equal_cost_static_rule_blocks_expansion():
    cases = {"xT": case(False), "yT": case(True, hits=9)}
    votes = releases(cases)
    votes["xT"]["S"] = False
    gate = calculate(cases, votes)["gate"]
    assert gate["model_passed"] and not gate["passed"]
    assert gate["dominators"] == ["equal"]


def test_no_sends_no_credit_and_invalid_votes_rejected():
    cases = {"u001M": case(False, False)}
    votes = releases(cases)
    result = calculate(cases, votes)
    assert not result["gate"]["passed"]
    assert not any(result["methods"]["S"]["random"].values())
    with pytest.raises(ValueError):
        calculate(cases, {})
    votes["u001M"]["A"] = 0
    with pytest.raises(ValueError):
        calculate(cases, votes)
