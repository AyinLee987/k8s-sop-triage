"""R413 synthetic picks. All cases are artificial and no ranks are accessed."""

import json

import pytest

from scripts.peer_flow_score import score


def data():
    labels = {}
    pages = {}
    for i in range(1, 7):
        k = f"d{i:02d}"
        labels[k] = {
            "level": "pod" if i <= 3 else "service",
            "component": k,
            "reason": "low" if i % 2 else "high",
        }
        pages[k] = {
            "all": {
                "peer": k if i <= 4 else None,
                "global": k if i in (4, 5) else "x",
                "raw": None,
                "volume": k if i == 3 else "x",
            },
            "common": {"peer": None, "global": k, "raw": "y", "volume": "y"},
        }
    return pages, labels


def test_abstention_is_a_miss_and_common_pool_is_descriptive_only():
    p, l = data()
    out = score(p, l, ["d01"])
    assert json.loads(json.dumps(out)) == out
    assert out["passed"]
    full = out["with_short"]["all"]
    assert full["n"] == 6
    assert full["methods"]["peer"]["hit"] == 4
    assert full["methods"]["peer"]["abstain"] == ["d05", "d06"]
    assert full["methods"]["peer"]["wrong"] == []
    assert full["vs"]["global"] == {"gain": ["d01", "d02", "d03"], "loss": ["d05"]}
    assert full["by_level"]["pod"]["hit"]["peer"] == 3
    assert full["by_reason"]["low"]["hit"]["peer"] == 2
    assert out["without_short"]["all"]["n"] == 5
    assert out["without_short"]["common"]["methods"]["global"]["hit"] == 5
    assert out["without_short"]["all"]["vs"]["global"]["gain"] == ["d02", "d03"]


def test_excluding_short_window_can_remove_a_strict_win():
    p, l = data()
    p["d03"]["all"]["global"] = "d03"
    out = score(p, l, ["d01"])
    assert out["with_short"]["passed"]
    assert not out["without_short"]["gate"]["global"] and not out["passed"]


def test_both_levels_must_have_a_hit_in_each_population():
    p, l = data()
    p["d04"]["all"]["peer"] = "x"
    p["d05"]["all"]["global"] = None
    out = score(p, l, ["d01"])
    assert not out["with_short"]["gate"]["both_levels"] and not out["passed"]
    assert out["with_short"]["all"]["methods"]["peer"]["wrong"] == ["d04"]


def test_validate_case_alignment_and_missing_arm():
    p, l = data()
    with pytest.raises(ValueError):
        score(p, l, ["unseen"])
    del p["d03"]["common"]["peer"]
    with pytest.raises(ValueError):
        score(p, l, [])
