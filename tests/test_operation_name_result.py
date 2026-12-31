"""R407. Match row counts separately for requested and completed controls."""

import pytest

from scripts import operation_name_result as r


def test_missing_control_not_dropped_from_plan():
    groups = {
        x: {
            "group": "both",
            "ranks": {"X": [1, 2], "C": [3, 4]},
            "chars_delta": {"X": -23, "C": -12},
        }
        for x in "ab"
    }
    groups["c"] = {"group": "find", "ranks": {"X": [1]}, "chars_delta": {"X": -2}}
    plan = {"groups": groups}
    choice = {"service": "ts-a-service", "dispatch": "hold"}
    old = dict.fromkeys(groups, dict.fromkeys("BD", choice))
    labels = {k: {"service": "ts-a-service"} for k in groups}
    replies = {k: dict.fromkeys("OXC" if k != "c" else "OX", choice) for k in groups}
    replies["a"]["C"] = None
    usage = {"valid": 7, "total": 8}
    d = r.report(plan, replies, usage, old, labels)
    assert d["matched"]["X"]["rows"] == 4 and d["complete"]["X"]["rows"] == 2
    assert (
        d["matched"]["X"]["first"] == ["a", "b"] and d["complete"]["C"]["first"] == []
    )
    assert d["score"]["main"]["n"] == 1 and d["score"]["all"]["n"] == 3
    assert d["score"]["unmatched_C"] == ["c"] and d["score"]["missing"]["C"] == ["a"]
    usage["valid"] = 8
    with pytest.raises(ValueError):
        r.report(plan, replies, usage, old, labels)


def test_empty_or_inconsistent_masks():
    assert r.exposure({}, []) == {}
    with pytest.raises(ValueError):
        r.exposure(
            {"x": {"ranks": {"X": [1], "C": [2, 3]}, "chars_delta": {"X": 2, "C": 3}}},
            ["x"],
        )
