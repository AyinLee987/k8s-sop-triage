"""Synthetic R432 candidate pools."""

import json

import pytest

from scripts.omitted_cpu_score import evaluate


def row(d=False, t=True, hits=1, periods=4, omitted=True, cap=False, loose=False):
    m = d is True and t is True
    return {
        "D": d,
        "T": t,
        "M": m,
        "W": m or loose,
        "cap": cap,
        "omitted": omitted,
        "hits": hits,
        "periods": periods,
    }


def test_omitted_only_no_cpu_and_missing_observations():
    cases = {
        "a": {"x": row(True), "y": row(True, omitted=False)},
        "b": {
            "x": row(None, None, None, None, cap=None),
            "y": row(True, None, loose=True),
        },
    }
    result = evaluate(cases, {"a": {"x": "cpu", "y": "network"}, "b": {"x": "network"}})
    assert json.loads(json.dumps(result)) == result
    total = result["groups"]["all"]
    assert (total["services"], total["omitted"], total["omitted_targets"]) == (4, 3, 1)
    assert total["methods"]["M"]["alerts"] == total["methods"]["M"]["hits"] == 1
    assert total["methods"]["none"]["alerts"] == 0
    clean = result["groups"]["no_cpu"]
    assert clean["n"] == 1 and clean["targets"] == 0
    assert clean["coverage"]["T"]["cases_with_known"] == 0
    assert clean["coverage"]["D"]["omitted_missing"] == 1
    assert clean["coverage"]["D_and_T"]["missing"] == 2
    assert clean["methods"]["D"]["triggered"] == ["b"]
    assert clean["methods"]["W"]["false"] == 1
    assert clean["methods"]["rank"]["triggered"] == []
    assert not result["advance"]


def test_equal_budget_exact_ties_and_two_dual_faults():
    cases = {
        "a": {"x": row(True, cap=True), "y": row(hits=3, periods=12), "z": row()},
        "b": {
            "x": row(True, cap=True),
            "y": row(hits=2),
            "z": row(False, False, hits=0),
        },
    }
    labels = {k: {"x": "cpu", "y": "network"} for k in cases}
    r = evaluate(cases, labels)
    assert r["by_case"]["a"]["rank"] == {"x": "1/3", "y": "1/3", "z": "1/3"}
    stats = r["groups"]["double"]["methods"]
    assert stats["rank"]["hits_exact"] == "1/3"
    assert stats["rank"]["alerts"] == 2 and stats["rank"]["false"] == pytest.approx(
        5 / 3
    )
    assert r["advance"] and r["cap_tied"]
    cases["c"] = {"x": row(True)}
    labels["c"] = {"x": "app"}
    result = evaluate(cases, labels)
    assert not result["advance"] and not result["gate"]["clean"]


def test_exact_fraction_beats_false_floating_point_tie():
    n = 10**18
    cases = {"a": {"a": row(True, hits=n - 1, periods=n), "b": row(hits=n, periods=n)}}
    r = evaluate(cases, {"a": {"a": "cpu"}})
    assert r["by_case"]["a"]["rank"] == {"b": "1"}
    assert r["gate"]["beats_rank"]
    assert not r["gate"]["double"]


def test_budget_local_and_mentioned_cpu_not_counted():
    cases = {
        "a": {"a": row(True), "b": row(True), "c": row(hits=4)},
        "b": {"a": row(True, omitted=False), "b": row(hits=4)},
    }
    result = evaluate(cases, {"a": {"a": "cpu"}, "b": {"a": "cpu"}})
    assert result["by_case"]["a"]["rank"] == {"a": "1/2", "b": "1/2", "c": "1"}
    assert result["by_case"]["b"]["rank"] == {}
    assert result["groups"]["all"]["targets"] == 2
    assert result["groups"]["all"]["omitted_targets"] == 1
    assert result["groups"]["no_cpu"]["n"] == 0


def test_strict_improvement_required_and_bad_flags_rejected():
    cases = {k: {"a": row(True), "b": row(False, False, hits=0)} for k in ("a", "b")}
    labels = {k: {"a": "cpu", "b": "network"} for k in cases}
    r = evaluate(cases, labels)
    assert r["gate"] == {"double": True, "clean": True, "beats_rank": False}
    assert not r["advance"]
    cases["a"]["a"]["M"] = False
    with pytest.raises(ValueError, match="strict intersection"):
        evaluate(cases, labels)
    cases["a"]["a"] = row(True, periods=0)
    with pytest.raises(ValueError, match="positive counts"):
        evaluate(cases, labels)
