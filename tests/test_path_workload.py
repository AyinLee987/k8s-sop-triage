"""Synthetic dispatch queues, including an exact cross-source lottery check."""

import json
from itertools import combinations, product

import pytest

from scripts import dispatch_policy as prior
from scripts import path_workload as w


def _sample(n):
    ids = [f"q{i:03}" for i in range(1, n + 1)]
    rows = {
        k: {
            r: {"service": "cart", "dispatch": "hold", "word": False}
            for r in prior.SOURCES
        }
        for k in ids
    }
    truth = dict.fromkeys(ids, "cart")
    signals = {k: {s: set() for s in ("B", "P", "C")} for k in ids}
    risks = {k: {r: {"A": 0, "B": 0} for r in prior.SOURCES[1:]} for k in ids}
    return rows, truth, signals, risks


@pytest.fixture
def packet():
    rows, truth, signals, risks = _sample(4)
    for k in rows:
        for r in ("A1", "B1"):
            rows[k][r]["dispatch"] = "send"
            rows["q001"][r]["service"] = "checkoutservice"
            risks["q001"][r]["B"] = 200
    rows["q002"]["A1"]["service"] = "checkoutservice"
    rows["q002"]["first"].update(service="checkoutservice", dispatch="send")
    rows["q004"]["B1"]["dispatch"] = "hold"
    signals["q001"]["C"].add("checkoutservice")
    signals["q001"]["P"].add("checkoutservice")
    signals["q002"]["B"].add("checkoutservice")
    signals["q002"]["P"].add("cart")
    signals["q003"]["B"].add("cart")
    signals["q003"]["P"].add("cart")
    return rows, truth, signals, risks


def test_natural_workloads_distinguish_changed_service_and_new_send(packet):
    result = w.compare(*packet)
    total = result["total"]
    assert (total["send"], total["wrong"], total["budget"], total["c_budget"]) == (
        7,
        3,
        2,
        2,
    )
    assert total["wrong_cases"] == ["q001", "q002"]
    outcomes = total["methods"]
    expected = {
        "none": (0, 0, 0),
        "change": (2, 1, 1),
        "checkout": (3, 0, 2),
        "to_checkout": (2, 0, 1),
        "B": (1, 2, 1),
        "P": (2, 3, 1),
        "C": (2, 0, 1),
        "riskB": (2, 0, 1),
    }
    for method, (caught, delayed, unique) in expected.items():
        row = outcomes[method]
        assert (row["caught"], row["delayed"], row["unique"]) == (
            caught,
            delayed,
            unique,
        )
        assert row["reviewed"] == caught + delayed and row["remaining"] == 3 - caught
    assert outcomes["C"]["caught_cases"] == ["q001"]
    assert outcomes["B"]["caught_cases"] == ["q002"]
    for source in ("A2", "B2"):
        x = result["sources"][source]
        assert x["send"] == x["c_budget"] == x["budget"] == 0
        assert all(v["reviewed"] == 0 for v in x["methods"].values())
        assert all(
            v["expected"] == v["unique_expected"] == 0 for v in x["matched"].values()
        )


def test_lottery_matches_independent_enumeration_only_for_wrong_occurrences(packet):
    result = w.compare(*packet)
    a, b = (result["sources"][r] for r in ("A1", "B1"))
    wrong_a, wrong_b = set(a["wrong_cases"]), set(b["wrong_cases"])
    draws = product(combinations(packet[0], 1), combinations(list(packet[0])[:3], 1))
    sets = [
        (wrong_a.intersection(left), wrong_b.intersection(right))
        for left, right in draws
    ]
    matched = result["total"]["matched"]
    for method in ("none", "random", "riskA"):
        observed = matched[method]
        assert observed["expected"] == sum(len(x) + len(y) for x, y in sets) / len(sets)
        assert observed["unique_expected"] == sum(len(x | y) for x, y in sets) / len(
            sets
        )
    assert a["matched"]["random"]["expected"] == 1 / 2
    assert b["matched"]["random"]["expected"] == 1 / 3
    assert matched["P"] == {"expected": 5 / 6, "unique_expected": 2 / 3}
    assert matched["C"] == matched["riskB"] == {"expected": 2.0, "unique_expected": 1.0}


def test_filling_boolean_negatives_and_cutting_a_score_tie():
    rows, truth, signals, risks = _sample(5)
    for k, g in rows.items():
        g["A1"]["dispatch"] = "send"
        if k != "q005":
            risks[k]["A1"]["A"] = 70
        if k in ("q001", "q002", "q003"):
            signals[k]["C"].add("cart")
            signals[k]["P"].add("cart")
    risks["q001"]["A1"]["A"] = 80
    signals["q005"]["B"].add("cart")
    truth["q002"] = truth["q005"] = "different"
    a = w.compare(rows, truth, signals, risks)["sources"]["A1"]
    assert a["methods"]["riskA"]["selected"] == ["q001"]
    assert a["methods"]["B"]["reviewed"] == 1
    assert a["matched"]["B"]["expected"] == 1 + 2 / 4
    assert a["matched"]["riskA"]["expected"] == 2 / 3
    assert a["matched"]["C"]["expected"] == 1
    assert a["matched"]["random"]["expected"] == 6 / 5


def test_prior_risk_selection_and_stable_json_without_c_alerts():
    rows, truth, signals, risks = _sample(11)
    votes = {}
    for i, (k, group) in enumerate(rows.items()):
        if i % 3 == 0:
            truth[k] = "different"
        for r, v in group.items():
            v["dispatch"] = "send"
            votes[k, r] = {"A": [20, 30], "B": [10, 90 if i % 2 else 30]}
            if r != "first":
                risks[k][r] = {arm: sum(pair) for arm, pair in votes[k, r].items()}
    reference = prior.score(
        rows, {k: {"service": t} for k, t in truth.items()}, votes=votes
    )
    actual = w.compare(rows, truth, signals, risks)
    for origin, source in actual["sources"].items():
        assert source["budget"] == 2 and source["c_budget"] == 0
        for arm in ("A", "B"):
            stored = reference["sources"][origin]["methods"][arm]
            assert source["methods"]["risk" + arm] == {
                **stored,
                "unique": stored["caught"],
            }
            assert source["matched"]["risk" + arm]["expected"] == 0
    reversed_rows = dict(reversed(rows.items()))
    assert json.dumps(w.compare(reversed_rows, truth, signals, risks)) == json.dumps(
        actual
    )


@pytest.mark.parametrize("bad", [True, 1.2, 201, -1, None])
def test_no_invalid_or_implicit_zero_risk(packet, bad):
    packet[3]["q002"]["B1"]["A"] = bad
    with pytest.raises(ValueError):
        w.compare(*packet)


@pytest.mark.parametrize("position", range(4))
def test_no_silent_dropping_of_incomplete_ticket(packet, position):
    del packet[position]["q003"]
    with pytest.raises(ValueError):
        w.compare(*packet)


def test_missing_signal_is_distinct_from_empty_endpoints(packet):
    packet[2]["q001"].pop("P")
    with pytest.raises(ValueError):
        w.compare(*packet)
