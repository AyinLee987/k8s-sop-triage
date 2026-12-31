"""R413. Only paired counts and pre-window shares may influence a selection."""

import pytest

from scripts import peer_flow as r


def test_all_drop_proportionally_has_no_unique_explanation():
    p = r.page([("a", "d", 20, 10), ("b", "d", 40, 20)])
    assert p["all"] == {"raw": None, "global": None, "peer": None, "volume": "d"}
    assert p["ties"]["all"]["raw"] == ["a", "b", "d"]
    assert p["rows"]["d"]["other_support"] == [0, 1]
    assert p["rows"]["a"]["other_support"] == [1, 1]


def test_peer_shock_relative_to_the_own_share():
    p = r.page(
        [("a", "d", 30, 15), ("b", "d", 60, 60), ("a", "e", 10, 4), ("b", "e", 10, 10)]
    )
    assert p["all"]["peer"] == "a"
    a = p["rows"]["a"]
    assert a["expected"]["peer"] == [32, 1]
    assert a["rank"]["peer"] == [13, 32]
    assert a["drops"] == ["d", "e"] and a["neighbors"] == 2


def test_new_peer_differs_from_new_link_and_zero_demand():
    p = r.page(
        [
            ("a", "d", 30, 5),
            ("b", "d", 30, 40),
            ("a", "e", 0, 1),
            ("c", "d", 0, 5),
            ("x", "f", 20, 0),
        ]
    )
    assert p["rows"]["a"]["unseen_peer"] == ["e"]
    assert p["rows"]["a"]["rank"]["peer"] is None
    assert p["rows"]["x"]["expected"]["peer"] == [0, 1]
    assert p["rows"]["x"]["rank"]["peer"] is None
    assert "c" not in p["rows"] and p["rows"]["d"]["unseen_peer"] == ["c"]
    q = r.page([("a", "d", 40, 2), ("b", "e", 60, 10), ("a", "e", 0, 3)])
    assert q["rows"]["a"]["new_link"] == ["e"]
    assert q["rows"]["a"]["common"]


def test_no_inference_when_flow_grows_or_has_no_baseline():
    p = r.page([("a", "d", 10, 11), ("a", "e", 10, 100)])
    assert p["all"]["global"] is None and p["all"]["peer"] is None
    assert not r.page([("a", "d", 0, 20)])["rows"]
    with pytest.raises(ValueError):
        r.page([("a", "d", 1, 2), ("a", "d", 1, 2)])
