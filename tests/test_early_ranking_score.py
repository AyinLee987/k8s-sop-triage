"""R402. All rankings here use invented services and scores."""

import json
from copy import deepcopy

import pytest

from scripts.early_ranking_score import ARMS, MAIN, WINDOWS, score


def _rank(service, gap):
    return {"pick": service, "second": gap, "other": 0.99}


def _window(metric="x", trace="t", a=0.2, b=0.8):
    return {
        "metric": _rank(metric, a),
        "trace": {arm: _rank(trace, b) for arm in ARMS},
    }


def _sample(*keys):
    return (
        {k: {w: _window() for w in WINDOWS} for k in keys},
        {k: {"service": "t", "fault": "cpu"} for k in keys},
    )


def test_fallback_and_denominators_on_incomplete_and_tied_evidence():
    items, labels = _sample("a", "b", "c", "d", "e", "f")
    items["a"]["180"] = _window(None, "t")
    items["b"]["180"] = _window("t", None)
    items["c"]["180"] = _window("t", "t")
    items["d"]["180"] = _window("t", "x", 0.5, 0.5)
    items["e"]["180"] = _window("x", "y")
    old = deepcopy(items)
    result = score(items, labels)
    json.dumps(result)
    assert items == old
    r = result["windows"]["180"][MAIN]
    assert (r["n"], r["metric"], r["trace"], r["combined"]) == (6, 3, 3, 4)
    assert r["no_metric"] == ["a"] and r["no_trace"] == ["b"]
    assert r["abstain"] == ["d"]
    assert r["conflict"] == {
        "n": 3,
        "ids": ["d", "e", "f"],
        "metric": 1,
        "trace": 1,
        "combined": 2,
    }
    assert r["switch"] == ["e", "f"] and r["gain"] == ["f"] and not r["loss"]
    assert result["passed"]


@pytest.mark.parametrize("gap", [None, 0, -1, False, float("nan"), float("inf")])
def test_r401_invalid_gap_falls_back_to_metric(gap):
    items, labels = _sample("a")
    items["a"]["60"] = _window(a=gap)
    result = score(items, labels)
    window = result["windows"]["60"][MAIN]
    assert window["abstain"] == ["a"] and window["combined"] == 0
    assert not result["gate"]["gain_60"] and not result["passed"]


def test_shared_conflict_requires_both_leaders_to_disagree_in_each_window():
    items, labels = _sample("a", "b", "c")
    items["a"]["180"] = _window("t", "x", 0.9, 0.1)
    items["b"]["180"] = _window("y", "y")
    items["c"]["600"]["trace"][MAIN] = _rank(None, None)
    out = score(items, labels)
    assert out["common"][MAIN]["ids"] == ["a"]
    assert out["common"]["start_old"]["ids"] == ["a", "c"]
    assert out["common"][MAIN]["windows"]["60"]["gain"] == ["a"]
    assert out["common"][MAIN]["windows"]["180"]["gain"] == []
    assert out["flips"]["metric"]["60>180"] == {
        "changed": ["a", "b"],
        "gain": ["a"],
        "loss": [],
    }
    changes = out["flips"]["combined"][MAIN]
    assert changes["60>180"] == {"changed": ["b"], "gain": [], "loss": ["b"]}
    assert changes["180>600"] == {"changed": ["b", "c"], "gain": ["b"], "loss": ["c"]}
    assert changes["60>600"]["loss"] == ["c"]


def test_gate_uses_new_tickets_and_reports_all_packet_losses_separately():
    items, labels = _sample("q068", "q082", "q090", "new")
    for label in labels.values():
        label["fault"] = "loss"
    items["new"]["180"]["trace"][MAIN] = _rank("x", None)
    out = score(items, labels)
    assert not out["passed"] and not out["gate"]["new_gain_180"]
    assert out["sensitivity"]["without_three"]["180"]["n"] == 1
    assert out["sensitivity"]["without_loss"]["180"]["n"] == 0
    items["new"]["180"] = _window()
    assert score(items, labels)["passed"]


def test_harm_at_180_blocks_promotion_despite_net_gains():
    items, labels = _sample("a", "b", "c")
    items["b"]["180"] = _window("t", "x")
    result = score(items, labels)
    assert result["windows"]["180"][MAIN]["net"] == 1
    assert not result["gate"]["no_loss_180"] and not result["passed"]
    items["b"]["180"], items["b"]["60"] = items["b"]["60"], items["b"]["180"]
    assert score(items, labels)["passed"]


def test_ticket_keys_must_match():
    items, labels = _sample("a", "b")
    del labels["b"]
    with pytest.raises(ValueError):
        score(items, labels)
