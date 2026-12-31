"""Synthetic leader selection using R405 arrays and the historical dictionary format."""

import json

import pytest

from scripts import shortcut_sources as s


def mark(service, dispatch="hold"):
    return {"service": service, "dispatch": dispatch, "sha": "unused"}


def test_array_headers_use_recording_service_not_method_and_hide_same_case_p():
    metrics = [["a_mem", 1.5], ["a_cpu", 1.5]]
    trace = [["b", "call a", None, None, 4.2], ["b", "read", None, None, 4.2]]
    args = (["a", "b", "c"], metrics, trace, mark("c"), mark("a"))
    row = s._blind(mark("a"), mark("b", "send"), *args)
    assert row == {
        "a": "a",
        "b": "b",
        "T": "b",
        "M": "a",
        "send": True,
        "old": "c",
        "new": "a",
    }
    same = s._blind(mark("b", "send"), mark("b"), *args)
    assert same["old"] is same["new"] is None and not same["send"]


@pytest.mark.parametrize(
    "names", [[], ["missing"], ["missing", "a"], ["a", "b"], ["a"] * 20]
)
def test_unusable_leader_never_promotes_runner_up(names):
    board = [{"service": v, "change": 4.0} for v in names]
    if names and len(board) < 20:
        board.append({"service": "b", "change": 3.0})
    assert s._leader(board, ["a", "b"]) is None


def test_historical_format_uses_extra_and_never_fills_p():
    pages = {
        "x": {
            "services": ["a", "b"],
            "trace": [{"service": "a", "operation": "b", "change": 2}],
            "metrics": [
                {"name": "b-db_cpu", "score": 3},
                {"name": "b_mem", "score": 3},
            ],
        }
    }
    decisions = {
        "x": {"first": mark("b"), "plain": mark("b", "send"), "extra": mark("a")},
        "excluded": {"first": mark("a"), "extra": None},
    }
    out = s._extra(pages, decisions)
    assert out == {
        "x": {
            "a": "b",
            "b": "a",
            "T": "a",
            "M": "b",
            "send": False,
            "old": None,
            "new": None,
        }
    }
    assert json.loads(json.dumps(out)) == out
    pages["x"]["metrics"][0]["name"] = "a_cpu"
    assert s._extra(pages, decisions)["x"]["M"] is None


def test_unanswered_review_stays_missing_and_unmapped_service_rejected():
    r = s._blind(mark("a"), mark("b"), ["a", "b"], [], [], None, mark("a"))
    assert r["old"] is r["M"] is r["T"] is None and r["new"] == "a"
    with pytest.raises(ValueError):
        s._blind(mark("a"), mark("b"), ["a", "b"], [], [], mark("outside"))
