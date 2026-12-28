import pytest

from scripts.harness_log_swap import CELLS, POLICIES, allocation, classify, compare


def test_balanced_randomization():
    rows = allocation()
    assert (
        sorted(map(tuple, rows[:18])) == sorted(CELLS) == sorted(map(tuple, rows[18:]))
    )


def test_separate_selection_and_provenance():
    proof = [
        {"issued": 33, "text": "kept metrics"},
        {"issued": 8, "text": "other material"},
    ]
    item = {"issued": 33, "move": 2, "reason": "observed", "quote": "kept metrics"}
    assert classify(item, proof, 8) == {
        "correct": True,
        "quoted": True,
        "move": 2,
        "joint": True,
        "log_quote": False,
        "metric_quote": True,
    }
    result = classify({**item, "issued": 8}, proof, 8)
    assert not result["quoted"] and result["correct"] and not result["joint"]
    long = "long " * 42
    assert classify({**item, "quote": long}, [{"issued": 33, "text": long}], 8)[
        "quoted"
    ]
    assert classify({**item, "move": True}, proof, 8)["move"] is None


def sample():
    return [
        {
            "policy": policy,
            "position": order,
            "log": log,
            "rep": rep,
            "evidence": (order, log),
            "move": 2 if log == 8 else 3,
            "correct": log == 8,
            "joint": log == 8,
            "quoted": True,
            "log_quote": False,
            "metric_quote": True,
            "tokens": 0,
            "cached": 0,
            "output": 0,
            "seconds": 0,
        }
        for policy, order, log in CELLS
        for rep in (1, 2)
    ]


def test_promotion_requires_two_policies_and_no_reverse():
    rows = sample()
    assert compare(rows)["winners"] == [8]
    for r in rows:
        if r["policy"] == POLICIES[0] and r["position"] == "log":
            r["move"] = 2 if r["log"] == 15 else 3
    assert compare(rows)["winners"] == []
    for r in rows:
        if r["position"] == "log" and r["log"] == 15:
            r["move"] = None
    assert compare(rows)["winners"] == []


def test_bad_evidence_and_duplicate():
    rows = sample()
    rows[0]["evidence"] = "another source"
    with pytest.raises(ValueError):
        compare(rows)
    with pytest.raises(ValueError):
        compare([*rows[1:], rows[1]])
