"""R401 toy rankings with synthetic incident identifiers."""

import json

import pytest

from scripts.source_disagreement_score import score


def point(name, gap=None, other=None):
    return {"pick": name, "second": gap, "other": other}


def row(a="x", b="y", x=0.2, y=0.1):
    return {
        "std": point(a, x, y),
        "top": point(b, y, x),
        "duo": point(b),
        "drop": point(b),
        "raw": point(None),
    }


def label(target, fault="cpu"):
    return {"service": target, "fault": fault}


def test_states_abstentions_and_gains():
    items = {
        "k1": row(),
        "k2": row(x=0.1, y=0.3),
        "k3": row(),
        "k4": row(b=None),
        "k5": row(b="x"),
        "k6": row(b="x"),
        "k7": row(x=0.1, y=0.1),
        "k8": row(y=0),
        "k9": row(x=None),
    }
    labels = {k: label("x") for k in items}
    labels.update(k2=label("y"), k3=label("z"), k6=label("z"))
    out = score(items, labels)
    assert json.loads(json.dumps(out)) == out
    p = out["plans"]["std-top"]
    assert not out["passed"]
    assert p["states"] == {
        "missing": ["k4"],
        "agree_hit": ["k5"],
        "agree_wrong": ["k6"],
        "metric_only": ["k1", "k7", "k8", "k9"],
        "trace_only": ["k2"],
        "both_wrong": ["k3"],
    }
    methods = p["policies"]
    assert methods["metric"]["both"] == methods["trace"]["both"] == 0
    assert methods["second"] == {
        "hit": ["k1", "k2"],
        "abstain": ["k7", "k8", "k9"],
        "wrong": ["k3"],
        "gain": ["k2"],
        "loss": [],
        "both": 1,
        "both_same_fault": 1,
    }
    assert methods["other"]["loss"] == ["k1"]
    assert methods["trace"]["loss"] == ["k1", "k7", "k8", "k9"]
    assert out["plans"]["std-duo"]["policies"]["second"]["abstain"] == sorted(
        p["conflicts"]["x>y"]
    )
    assert not out["plans"]["drop-top"]["conflicts"]
    assert out["plans"]["raw-top"]["states"]["missing"] == sorted(items)


def test_sorted_disjoint_pairs_recomputed_within_fault():
    labels = {
        "k4": label("y"),
        "k3": label("x"),
        "k1": label("x", "disk"),
        "k2": label("y", "loss"),
    }
    items = {k: row() for k in labels}
    p = score(items, labels)["plans"]["std-top"]
    assert p["pairs"] == [
        {"direction": "x>y", "metric": "k1", "trace": "k2"},
        {"direction": "x>y", "metric": "k3", "trace": "k4"},
    ]
    assert p["same_fault"] == [p["pairs"][1]]
    items["k4"] = row("y", "x")
    assert len(score(items, labels)["plans"]["std-top"]["pairs"]) == 1


@pytest.mark.parametrize(
    ("n", "directions", "ok"), [(5, 3, True), (4, 3, False), (6, 2, False)]
)
def test_gate_needs_three_matched_directions_and_five_pairs(n, directions, ok):
    items, labels = {}, {}
    for i in range(n):
        a = f"a{i % directions}"
        for j, service in enumerate((a, "b")):
            key = f"k{i}{j}"
            items[key] = row(a, "b")
            labels[key] = label(service)
    items["unpaired"] = row("third", "b")
    labels["unpaired"] = label("third")
    result = score(items, labels)
    assert result["passed"] is ok
    assert len(result["plans"]["std-top"]["directions"]) == directions
    for item in items.values():
        item["std"], item["raw"] = item["raw"], item["std"]
    assert not score(items, labels)["passed"]


def test_labels_must_match():
    with pytest.raises(ValueError):
        score({"k": row()}, {})
