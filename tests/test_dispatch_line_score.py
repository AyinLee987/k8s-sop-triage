"""Synthetic services, cuts and line identifiers for R430."""

import json

import pytest

from scripts.dispatch_line_score import evaluate


def d(mechanism="cpu", line=7):
    return ["dispatch", mechanism, line]


def pair(s=None, a=None):
    return {"S": [s or {}] * 2, "A": [a or {}] * 2}


def run(early, late=None):
    return evaluate({"c": {"E": early, "L": late or pair()}}, {"c": {"x": "network"}})


def test_omission_is_neither_exclusion_nor_a_shared_line():
    counts = run(pair({"x": d(), "y": d()}, {"x": ["exclude", "unknown", 7]}))
    s = counts["S"]
    assert s["wrong"] == s["broad"]["caught"] == 2
    assert s["listed"]["alerts"] == s["strict"]["alerts"] == 1
    assert s["strict"]["by_action"] == {"exclude": {"alerts": 1, "caught": 1}}
    assert s["broad"]["by_action"]["unlisted"]["caught"] == 1
    assert s["missed"] == {"targets": 2, "both": 1, "one": 0}
    assert counts["rows"][1]["A"]["action"] == "unlisted"
    assert counts["rows"][1]["same_line"] is None
    assert not counts["advance"]
    assert json.loads(json.dumps(counts)) == counts


def test_stable_watch_ignores_conjecture_but_requires_all_four_citations():
    trial = pair({"x": d("network"), "y": d("cpu")})
    trial["A"] = [
        {"x": ["watch", "network", 7], "y": ["watch", "cpu", 7]},
        {"x": ["watch", "app", 7], "y": ["watch", "network", 8]},
    ]
    result = run(trial)
    assert result["line"] == {"same": 1, "four_listed": 2}
    assert result["S"]["listed"]["caught"] == 1
    assert result["S"]["strict"]["disturbed"] == 1
    assert result["S"]["strict"]["per_catch"] is None
    assert result["A"]["variation"]["different"] == 0
    assert not result["gate"]["less_work"]


def test_reverse_direction_and_agreement_are_checked_against_truth():
    r = run(pair({"x": d("network"), "y": d()}, {"x": d("app"), "y": d()}))
    assert r["S"]["wrong"] == 1
    assert r["A"]["wrong"] == 2
    assert r["A"]["strict"]["by_action"]["redirect"]["caught"] == 1
    assert r["S"]["broad"]["disturbed"] == 1
    assert r["S"]["strict"]["caught"] == 0
    assert r["A"]["broad"]["alerts"] == 1
    assert r["rows"][1]["same_line"] == 7


def test_unavailable_peer_does_not_remove_error_from_denominator():
    early = {"S": [{"x": d()}] * 2, "A": [None, {}]}
    late = {"S": [None, None], "A": [{}, {}]}
    result = run(early, late)
    assert result["S"]["wrong"] == 1
    assert result["S"]["broad"]["alerts"] == 0
    assert result["S"]["invalid_reads"] == 2
    assert result["A"]["invalid_reads"] == 1
    assert result["A"]["missed"] == {"targets": 1, "both": 1, "one": 0}
    assert not result["advance"]


def test_natural_variation_is_not_an_alert_or_stable_error():
    r = run(
        {
            "S": [{"x": d("app"), "y": d()}, {"y": d("network")}],
            "A": [{"x": d("cpu")}, {"x": d("cpu")}],
        }
    )
    assert r["S"]["variation"] == {
        "comparable": 3,
        "different": 2,
        "with_dispatch": 2,
        "wrong_upper": 2,
    }
    assert r["S"]["missed"]["one"] == 1
    assert r["S"]["wrong"] == r["A"]["broad"]["alerts"] == 0
    assert not any(r["gate"].values())


def test_gate_requires_distinct_scenes_and_less_work_at_half_coverage():
    bad = pair({"x": d("cpu")}, {"x": ["watch", "unknown", 7]})
    other = pair({"x": d("network"), "y": d()})
    one = run(bad, bad)
    assert not one["gate"]["two_cases"] and not one["gate"]["less_work"]
    assert one["rows"][0]["S"]["first_strict"]
    assert not one["rows"][1]["S"]["first_strict"]
    choices = {k: {"E": bad, "L": other} for k in ("a", "b")}
    truth = {k: {"x": "network"} for k in choices}
    result = evaluate(choices, truth)
    assert result["S"]["broad"]["per_catch"] == 1.5
    assert result["S"]["strict"]["per_catch"] == 1
    assert result["S"]["strict"]["caught_cases"] == ["a", "b"]
    assert result["advance"] and all(result["gate"].values())
    choices["b"]["L"] = pair({"x": d("network"), "y": d(), "z": d()})
    result = evaluate(choices, truth)
    assert not result["gate"]["half"] and not result["advance"]


def test_failed_audits_must_be_passed_as_none():
    with pytest.raises(ValueError, match="invalid R430"):
        run(pair({"x": d("unknown")}))
    with pytest.raises(ValueError, match="two reads"):
        run({"S": [{}], "A": [{}, {}]})
