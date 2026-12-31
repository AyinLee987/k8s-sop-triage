"""Synthetic R343 samples. No local trajectories or model output required."""

import json
from copy import deepcopy

import pytest

from scripts.upstream_counts import PRIMARY, evaluate


def record(**channels):
    data = {"log": {}, "body": {}, "alias": {}, "todo": {}, **channels}
    spoken = {t for c in ("body", "alias") for seq in data[c].values() for t in seq}
    return {
        "last": 12,
        "spoken": sorted(spoken),
        "todos": sorted({t for seq in data["todo"].values() for t in seq}),
        "channels": data,
    }


def label(*services, passed=False, correct=()):
    return {
        "pass": passed,
        "correct": list(correct),
        "extras": [{"kind": PRIMARY, "service": s} for s in services],
    }


def test_two_cases_require_public_body_or_alias_on_the_matching_service():
    records = {
        "X-r1": record(body={"a": [3, 1, 1]}, alias={"a": [1, 4]}),
        "X-r2": record(alias={"b": [5]}),
        "Y-r1": record(body={"c": [1]}, log={"b": [1]}, todo={"b": [2]}),
        "Z-r1": record(body={"a": [2]}),
    }
    labels = {
        "X-r1": label("a", None, "a"),
        "X-r2": label("b"),
        "Y-r1": label("b"),
        "Z-r1": label(),
    }
    labels["Z-r1"]["extras"].append({"service": "a", "kind": "其他"})
    snapshot = deepcopy((records, labels))
    out = evaluate(records, labels)
    assert (records, labels) == snapshot and out == json.loads(json.dumps(out))
    assert out["extras"] == {PRIMARY: 5, "其他": 1}
    assert out["unmapped"] == 1 and len(out["details"]) == 3
    assert out["details"][0]["text"] == [1, 3, 4]
    assert out["details"][0]["last"] == 12
    main = out["main"]
    assert main["all"] == {"pairs": 3, "cases": 2, "reports": 3, "services": 2}
    assert main["text"]["cases"] == 1 and main["text"]["pairs"] == 2
    assert main["any"]["pairs"] == 3 and main["none"]["pairs"] == 0
    assert main["todo_added"]["cases"] == 1
    assert not out["advance"]
    records["Y-r1"] = record(alias={"b": [5]})
    assert evaluate(records, labels)["advance"]


def test_peers_are_passing_reports_from_same_case_not_repeated_per_failure():
    records = {
        "X-r1": record(body={"a": [1]}),
        "X-r2": record(),
        "X-r3": record(log={"b": [1]}, alias={"a": [3]}, body={"c": [4]}),
        "X-r4": record(),
        "Y-r1": record(body={"a": [1]}),
    }
    labels = {
        "X-r1": label("a", "b", correct=["d", "d"]),
        "X-r2": label("a", correct=["d"]),
        "X-r3": label(passed=True, correct=["c", "d"]),
        "X-r4": label(passed=True, correct=["d"]),
        "Y-r1": label(passed=True, correct=["a"]),
    }
    out = evaluate(records, labels)
    assert out["peers"]["all"] == {"pairs": 4, "reports": 2, "cases": 1, "services": 2}
    assert out["peers"]["text"]["pairs"] == out["peers"]["log"]["pairs"] == 1
    assert out["peers"]["none"]["pairs"] == 2
    assert out["details"][0]["peers"]["X-r3"]["alias"] == [3]
    assert set(out["details"][0]["peers"]) == {"X-r3", "X-r4"}
    assert out["correct"]["all"]["pairs"] == 6
    assert out["correct"]["text"]["pairs"] == 2
    assert not out["advance"]


def test_todo_increment_deduplicates_at_each_level():
    records = {
        "X-r1": record(body={"a": [1]}, todo={"a": [2], "b": [3]}),
        "X-r2": record(todo={"b": [2]}),
        "Y-r1": record(log={"a": [1]}),
        "Z-r1": record(),
    }
    records["Z-r1"]["spoken"] = [2]  # A public remark may name no service.
    labels = {k: label("a", "b") for k in records}
    out = evaluate(records, labels)
    assert out["reports"] == {
        "n": 4,
        "cases": 3,
        "passed": 0,
        "no_spoken": 2,
        "no_todos": 2,
        "no_text": 1,
    }
    assert out["main"]["todo_extra"]["reports"] == 2
    assert out["main"]["todo_added"] == {
        "pairs": 2,
        "reports": 1,
        "cases": 0,
        "services": 1,
    }
    assert out["main"]["none"]["pairs"] == 4
    assert not out["advance"]


def test_no_known_target_does_not_advance_or_generate_peers():
    records = {"X-r1": record(body={"a": [1]})}
    out = evaluate(records, {"X-r1": label(None)})
    assert out["unmapped"] == 1 and not out["details"] and not out["advance"]
    assert out["main"]["all"]["pairs"] == out["peers"]["all"]["pairs"] == 0
    with pytest.raises(ValueError):
        evaluate(records, {})
