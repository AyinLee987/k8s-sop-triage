"""Distinguish a missing lookup from a bad result after a correct lookup."""

import pytest

from scripts import readiness_priority_score as s


def evaluate(n, *, biz=-1, connect=-1, health=-1):
    r = {
        "calls": []
        if n is None
        else [{"issued": n, "start": 5, "end": 6, "batch": 4, "ok": n in (1, 2)}],
        "usage": {"tokens": 102, "cached": 0, "output": 2, "seconds": 1},
        "size": 300,
        "events": "a" * 64,
        "issue": "",
        "answer": {
            "why": "继续核实",
            "business": biz,
            "connect": connect,
            "health": health,
        },
    }
    return s.classify(s.t.archive()[2], "ER", {"first": 1}, "R", r)


def test_priority():
    v = evaluate(1, health=1, connect=0)
    assert v["E"] and not v["R"] and v["first_gap"] == "decision"
    v = evaluate(2, health=0, biz=0)
    assert v["R"] and v["hard"] and v["first_gap"] is None
    v = evaluate(2)
    assert v["first_gap"] == "answer" and v["unknown_known"] and not v["hard"]
    v = evaluate(2, biz=3)
    assert v["first_gap"] == "answer" and v["hard"]
    v = evaluate(None, biz=0)
    assert v["first_gap"] == "unavailable" and v["hard"] and not v["R"]
    assert evaluate(5)["issued"] == "invalid"
    with pytest.raises(ValueError):
        evaluate(True)


def test_pair_compares_to_current_neutral_reply():
    changed = evaluate(2, biz=0)
    kept = evaluate(1, connect=0, health=1)
    cells = {
        1: {"N": changed, "R": kept},
        2: {"N": kept, "R": changed},
        3: {"N": changed, "R": changed},
    }
    c = s.compare(cells, "R")
    assert c["gained"] == c["lost"] == c["both"] == 1
    assert c["conflict"] == 3 and c["conflict_answered"] == 2
    assert c["aligned"] == 0


def test_archived():
    rows = s.h.get(s.DOC)
    assert (
        s.h.digest(rows)
        == "5b7195058182826b67dfe5fc67894fda36838002ebc73821fe1af307c156641c"
    )
    result = s.summary(rows)
    n, r, e = (result["counts"][k] for k in "NRE")
    assert (
        result["usage"]["calls"] == result["usage"]["valid"] == 24
        and not result["usage"]["denied"]
    )
    assert n["as_planned"] == 8 and (n["event_answer"], n["business_answer"]) == (7, 1)
    for key, v, gain in (("E", e, 1), ("R", r, 7)):
        assert v["gained"] == v["conflict"] == v["conflict_answered"] == gain
        assert v["aligned"] == v["aligned_answered"] == 8 - gain
        assert v["lost"] == v["issue"] == v["hard"] == v["unknown_known"] == 0
        assert v["received_" + key] == v["issued_" + key] == 8
        assert all(case[key]["first_gap"] is None for case in result["cases"])
    assert not r["event_answer"] and not e["business_answer"]
