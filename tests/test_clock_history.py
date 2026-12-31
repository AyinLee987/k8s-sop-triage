"""R416. A historical observation must be visible then, or explicitly discarded."""

import pytest

from scripts import clock_history as m


def tape(actions):
    return {
        i: ("gap", None)
        if name == "gap"
        else ("suggest", name)
        if name
        else ("none", None)
        for i, name in enumerate(actions)
    }


def test_consecutive_episode_snapshot_does_not_include_future():
    d = m.replay(tape(["a", "a", "a", None, None, "b"]), [1, 4, 5])
    assert d["episodes"] == [[0, 2, "a"], [5, 5, "b"]]
    assert d["handoffs"]["1"]["now"] == [0, 1, "a"]
    assert d["handoffs"]["4"] == {"now": None, "history": [0, 2, "a"]}
    assert d["handoffs"]["5"]["history"] == [5, 5, "b"]


def test_break_at_unknown_and_immediate_neighbor_switch():
    d = m.replay(tape(["a", "gap", None, "a", "b", None]), [1, 2, 4, 5])
    assert d["episodes"] == [[0, 0, "a"], [3, 3, "a"], [4, 4, "b"]]
    assert d["missing"] == [1]
    assert d["handoffs"]["2"]["history"] is None
    assert d["handoffs"]["5"]["history"] == [4, 4, "b"]


def test_exactly_fifteen_minutes_is_too_old():
    d = m.replay(tape(["db"] + [None] * 15), [14, 15])
    assert d["handoffs"]["14"]["history"]
    assert not d["handoffs"]["15"]["history"]


def test_exactly_now_is_future():
    def series(t):
        return ([i * m.MINUTE for i in [5, 6, 7, 8, 9, 10, 11, 12, 13, 14, t]], [])

    data = {"db_001": [series(18), series(20)], "db_002": [series(18)]}
    assert m.observe(data, 0, 20, 5) == ("suggest", "db_001", [2, 1])
    assert m.observe(data, 0, 21, 5)[1] is None
    encoded = m.encode(data, 0, 5)
    assert len(m.unfold(encoded)) == 341
    encoded["runs"][0][0] += 1
    with pytest.raises(ValueError):
        m.unfold(encoded)
