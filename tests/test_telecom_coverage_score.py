"""R412 observability checks on invented counts only."""

import json
from copy import deepcopy

import pytest

from scripts.telecom_coverage_score import score


def _inputs():
    labels, windows = {}, {}
    for key, node, db in [
        ("p1", "docker_001", "db_003"),
        ("p2", "docker_002", "db_003"),
        ("d1", "docker_001", "db_003"),
        ("d2", "docker_001", "db_004"),
    ]:
        pod = key.startswith("p")
        labels[key] = {
            "level": "pod" if pod else "service",
            "component": node if pod else db,
            "reason": "cpu" if pod else "lock",
        }
        windows[key] = {
            "metrics": {node: [5, 6], db: [10, 5]},
            "pairs": [[node, db, 10, 0]],
            "calls": [20, 0],
            "overlap": False,
        }
    history = {"pod": {"cpu": 10}, "service": {"lock": 15}, "node": {"disk": 26}}
    return windows, labels, history


def test_pre_window_threshold_and_zero_after_are_allowed_but_reason_is_bound():
    args = _inputs()
    before = deepcopy(args)
    out = score(*args)
    assert args == before and json.loads(json.dumps(out)) == out
    assert out["passed"] and out["one_way_only"]
    assert out["taxonomy"]["n"] == 51
    assert out["shared"] == [
        {"docker": "docker_001", "db": "db_003", "pod": ["p1"], "service": ["d1"]}
    ]
    pod = out["by_level"]["pod"]
    assert pod["qualified"] == ["p1", "p2"]
    assert pod["rate"] == [0.5, None]
    assert pod["no_target_pairs"] == [[], ["p1", "p2"]]
    assert out["tickets"]["p1"]["metrics"] == [5, 6]


def test_separate_edges_can_support_an_endpoint_but_not_replace_a_shared_edge():
    windows, labels, history = _inputs()
    windows["p1"]["pairs"] = [
        ["docker_001", "db_003", 9, 40],
        ["docker_001", "db_005", 1, 0],
        ["docker_002", "db_003", 10, 2],
    ]
    windows["p1"]["calls"] = [20, 45]
    out = score(windows, labels, history)
    assert out["tickets"]["p1"]["target_pairs"] == [10, 40]
    assert out["tickets"]["p1"]["paired"] == [20, 42]
    assert out["by_level"]["pod"]["rate"] == [30 / 40, 42 / 45]
    assert out["gate"] == {"pod": True, "service": True, "shared": False}
    assert not out["passed"]


@pytest.mark.parametrize("reason", ["overlap", "before", "after", "few", "missing"])
def test_an_ineligible_endpoint_cannot_supply_the_only_common_edge(reason):
    windows, labels, history = _inputs()
    row = windows["d1"]
    if reason == "overlap":
        row["overlap"] = True
    elif reason == "missing":
        del row["metrics"]["db_003"]
    elif reason == "few":
        row["pairs"][0][2] = 9
    else:
        row["metrics"]["db_003"][int(reason == "after")] = 4
    out = score(windows, labels, history)
    assert not out["passed"] and not out["shared"]
    side = out["by_level"]["service"]
    assert side["qualified"] == ["d2"]
    assert side["missing"] == (["d1"] if reason == "missing" else [])
    assert side["overlap"] == (["d1"] if reason == "overlap" else [])


def test_exact_endpoint_only_and_taxonomy_uses_history_not_sample():
    windows, labels, history = _inputs()
    labels["d2"]["component"] = "db_04"
    history["node"]["cpu"] = 1
    history["service"]["cpu"] = 0
    result = score(windows, labels, history)
    assert not result["passed"] and result["gate"]["shared"]
    assert result["tickets"]["d2"]["target_pairs"] == [0, 0]
    assert result["one_way_only"] and not result["taxonomy"]["all_level_bound"]
    history["service"]["cpu"] = 1
    result = score(windows, labels, history)
    assert not result["one_way_only"]
    assert result["taxonomy"]["shared_reasons"] == ["cpu"]


def test_mismatched_keys_and_duplicate_aggregate_edges_rejected():
    windows, labels, history = _inputs()
    windows["d1"]["pairs"] *= 2
    with pytest.raises(ValueError):
        score(windows, labels, history)
    del windows["d1"]
    with pytest.raises(ValueError):
        score(windows, labels, history)
