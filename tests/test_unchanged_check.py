"""Check the skip-on-agreement audit with synthetic choices."""

import json

import pytest

from scripts import unchanged_check as u


def mark(name, send=False):
    return {
        "service": name,
        "dispatch": "send" if send else "hold",
        "evidence": "not-public",
    }


def test_same_wrong_both_ways_and_changes():
    truth = {k: "x" for k in "abcdefghij"}
    first = {k: mark("a") for k in truth}
    first.update(a=mark("x"), b=mark("a", True), f=mark("x"), h=None)
    last = {k: mark("a") for k in "abcdfh"}
    last.update(a=mark("x", True), c=mark("a", True), e=mark("x"), g=mark("y"), i=None)
    out = u.compare(first, last, truth)
    assert "not-public" not in json.dumps(out)
    assert out["n"] == 10 and out["valid"] == 7 and out["changed"] == 3
    assert out["missing"] == ["h", "i"] and out["outside"] == ["j"]
    assert out["same"] == list("abcd")
    assert out["same_wrong"] == list("bcd")
    assert out["same_wrong_send"] == ["b", "c"]
    assert out["first"] == ["e"] and out["second"] == ["f"] and out["both"] == ["g"]


def test_j_uses_declared_step_and_p_uses_service_on_clean_paths_only():
    path = {"same": ["s", "t", "u"], "same_wrong": ["u"]}
    reviews = {
        "s": {"J": {"wrong": "both", "service": "x"}, "P": None},
        "t": {"J": {"wrong": "neither", "service": "y"}, "P": {"service": "y"}},
    }
    result = u._false_alarms(path, reviews, {"s": "x", "t": "x", "u": "x"})
    assert result["n"] == 2
    assert result["J"] == {"missing": [], "false_error": ["s"]}
    assert result["P"] == {"missing": ["s"], "false_error": ["t"]}


def test_separate_arms_and_reject_unknown_tickets():
    rows = {"a": {"first": mark("y"), "plain": mark("y"), "extra": mark("x")}}
    out = u._branches(rows, {"a": "x"})
    assert out["plain"]["same_wrong"] == ["a"]
    assert out["extra"]["same_wrong"] == []
    assert out["extra"]["first"] == ["a"]
    with pytest.raises(ValueError):
        u.compare({}, {"outside": mark("x")}, {})
