"""Synthetic R434 first-batch, repeat and end-of-investigation fixtures."""

import json

import pytest

from scripts.quota_field_score import evaluate


def entry(turn=None, names=(), end=None, missing=()):
    selected = names[0] if len(names) == 1 else None
    last = list(names if end is None else end)
    return {
        "visible": turn,
        "names": list(names),
        "selected": selected,
        "end": last,
        "lost": selected is not None and selected not in last,
        "miss_limit": list(missing),
    }


def case(a, b, c, wide=None):
    strict = {"A": a, "B": b, "C": c}
    return {"turns": 9, "strict": strict, "wide": wide or strict}


def label(service="x", issue="correct"):
    return {"service": service, "issue": issue}


def test_first_tie_never_uses_future_unique_candidate():
    base = entry(4, ["x"])
    tie = entry(3, ["x", "y"], end=["x"], missing=["y"])
    cases = {"FL04-r1": case(base, base, tie)}
    r = evaluate(cases, {"FL04-r1": label(issue="not_found")})
    assert json.loads(json.dumps(r)) == r
    strict = r["strict"]
    c = strict["groups"]["missed"]["C"]
    assert c["tie"] == c["tie_with_target"] == c["end_hit"] == 1
    assert c["hit"] == c["alert"] == c["wrong"] == 0
    assert c["remaining"] == [] and strict["rows"]["FL04-r1"]["C"]["remaining"] == 6
    assert strict["vs_A"]["C"]["lost_to_tie"] == ["FL04-r1"]
    assert not strict["vs_A"]["C"]["safe"]
    assert (
        strict["vs_A"]["B"]["same_alerts"] and not strict["vs_A"]["B"]["can_simplify"]
    )


def test_timing_loss_and_question_deduplication():
    a = entry(5, ["x"])
    cases = {
        "FL04-r1": case(a, entry(9, ["x"]), entry(2, ["x"], end=[])),
        "FL04-r2": case(a, entry(9, ["x"]), entry(3, ["x"])),
    }
    result = evaluate(cases, {k: label() for k in cases})["strict"]
    group = result["groups"]["cpu"]
    assert (group["n"], group["questions"]) == (2, 1)
    assert group["B"]["late_hit"] == 2 and group["B"]["by_question"]["late_hit"] == 1
    assert group["C"]["hit_remaining"] == [6, 6.5, 7]
    assert group["C"]["lost"] == 1 and group["C"]["hit"] == 2
    assert result["vs_A"]["B"]["by_question"]["delayed_hit"] == ["FL04"]
    assert not result["vs_A"]["B"]["can_simplify"]
    assert result["vs_A"]["C"]["can_simplify"]


def test_no_cpu_wrong_service_and_changed_wrong_service():
    idle = entry()
    new = entry(3, ["z"], missing=["z"])
    cases = {"a": case(idle, idle, new), "b": case(entry(6, ["y"]), idle, new)}
    labels = {"a": label(None, None), "b": label()}
    r = evaluate(cases, labels)["strict"]
    assert r["groups"]["no_cpu"]["C"]["wrong"] == 1
    assert r["groups"]["cpu"]["C"]["wrong"] == 1
    assert r["groups"]["missed"]["n"] == 0
    assert r["vs_A"]["C"]["new_wrong"] == ["a", "b"]
    assert r["vs_A"]["C"]["new_without_limits"] == ["a", "b"]
    assert not r["vs_A"]["C"]["safe"]


def test_strict_and_wide_separate_when_missing_limit_adds_a_hit():
    idle, hit = entry(), entry(4, ["x"], missing=["x"])
    cases = {"FL08-r1": case(idle, idle, idle, wide={"A": idle, "B": idle, "C": hit})}
    r = evaluate(cases, {"FL08-r1": label(issue="partial")})
    assert r["strict"]["groups"]["all"]["C"]["hit"] == 0
    assert r["wide"]["groups"]["missed"]["C"]["hit"] == 1
    assert r["wide"]["vs_A"]["C"]["can_simplify"]
    assert r["wide"]["vs_A"]["C"]["new_without_limits"] == ["FL08-r1"]


def test_reject_retroactive_choice_and_wrong_case():
    tie = entry(3, ["x", "y"], end=["x"])
    tie["selected"] = "x"
    with pytest.raises(ValueError, match="first batch"):
        evaluate({"a": case(tie, entry(), entry())}, {"a": label()})
    with pytest.raises(ValueError, match="case mismatch"):
        evaluate({"a": case(entry(), entry(), entry())}, {})
