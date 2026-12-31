from copy import deepcopy

import pytest

from scripts import option_packets as p


def example():
    return {
        "service": "b",
        "evidence": "输出枚举缺少 a，故填次选 b。",
        "dispatch": "hold",
    }


def test_marks_offsets_do_not_publish_prose():
    x = example()
    r = p.inspect(x, ["a", "b"], "extra")
    assert r["claim"] == "a"
    start, end = r["span"]
    assert x["evidence"][start:end] == "a"
    assert "evidence" not in r
    assert r["order"] is False
    assert p.inspect(None, ["a", "b"], "S") is None


def test_unreadable_missing_and_unmatched_slots():
    rows = {"q": {"S": None, "E": p.inspect(example(), ["a", "b"], "E")}}
    votes = {("q", "S"): [None, None], ("q", "E"): ["a", "a"]}
    original = deepcopy(rows)
    observed = p.join(rows, votes)
    assert rows == original and observed["q"]["S"] is None
    assert observed["q"]["E"]["votes"] == ["a", "a"]
    with pytest.raises(ValueError):
        p.join(rows, {})
    votes["q", "S"] = ["", ""]
    with pytest.raises(ValueError):
        p.join(rows, votes)


def test_wrong_schema_cannot_enter_screen():
    with pytest.raises(ValueError):
        p.inspect(example(), ["a"], "extra")
    with pytest.raises(ValueError):
        p.rows_from({("q", "S"): example()}, {"q": {"services": ["a", "b"]}})


def test_previous_schedules():
    order = p.a.verified()
    assert len(set(order["prefixes"].values())) == 90
    assert order["seal"]["effort"] == "high"
    assert order["seal"]["model"] == p.h.EXECUTOR
