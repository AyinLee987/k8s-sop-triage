"""R360 synthetic four-cell service choices."""

import json
from copy import deepcopy

import pytest

from scripts.split_receipts_score import evaluate


def votes(**counts):
    groups = {"A": (3, 3), "N": (1, 1), "L": (3, 3), "E": (3, 3), **counts}
    return {
        f"{name}{i + 1}": {"productcatalogservice": 4} if i % 4 < halves[i // 4] else {}
        for name, halves in groups.items()
        for i in range(8)
    }


def test_boundary_recovery_and_interaction():
    data = votes()
    before = deepcopy(data)
    out = evaluate(data)
    assert data == before and json.loads(json.dumps(out)) == out
    assert out["baseline"] and out["advance"]
    assert out["recovered"] == {"E": True, "L": True}
    assert out["interaction"] == -0.5
    assert out["delta"] == {"A_N": 4, "E_N": 4, "L_N": 4, "L_E": 0}
    assert out["classification"] == "interchangeable"


@pytest.mark.parametrize("high,low", [("E", "L"), ("L", "E")])
def test_only_one_high_page_requires_low_competitor_and_strict_halves(high, low):
    data = votes(**{high: (2, 4), low: (1, 1)})
    assert evaluate(data)["classification"] == high + "_only"
    for weak in ((2, 0), (1, 2)):
        out = evaluate(votes(**{high: (2, 4), low: weak}))
        assert out["classification"] == "unclassified"
        assert out["advance"] and out["recovered"][high]


def test_joint_requires_both_low_and_behind_full_in_both_halves():
    out = evaluate(votes(E=(1, 1), L=(1, 1)))
    assert out["classification"] == "joint" and not out["advance"]
    assert out["interaction"] == 0.5
    out = evaluate(votes(A=(2, 4), E=(2, 0), L=(1, 1)))
    assert out["classification"] == "unclassified" and not out["advance"]


def test_extra_answers_not_extra_services_and_not_just_target_hit():
    data = votes()
    data["L4"] = {"productcatalogservice": 13, "another": 2, "third": 3}
    out = evaluate(data)
    assert out["arms"]["L"]["hit"] == 7 and out["arms"]["L"]["exact"] == 6
    assert not out["recovered"]["L"]
    data["N4"] = {"another": 2}
    assert evaluate(data)["recovered"]["L"]


def test_equal_half_can_disqualify_only_one_page():
    out = evaluate(votes(N=(0, 2), L=(4, 2)))
    assert out["baseline"] and out["recovered"] == {"E": True, "L": False}
    assert out["advance"] and out["classification"] == "unclassified"


@pytest.mark.parametrize(
    "change", [{"A": (2, 3)}, {"N": (2, 1)}, {"A": (2, 4), "N": (2, 0)}]
)
def test_baseline_failure_suppresses_classification(change):
    out = evaluate(votes(**change))
    assert not out["baseline"] and not out["advance"]
    assert out["classification"] == "baseline_failed"


@pytest.mark.parametrize("name", "NELA")
def test_invalid_anywhere_blocks_but_is_not_an_empty_answer(name):
    data = votes()
    data[name + "4"] = None
    out = evaluate(data)
    assert not out["baseline"] and not out["advance"]
    assert out["arms"][name]["invalid"] == 1
    del data[name + "4"]
    with pytest.raises(ValueError):
        evaluate(data)
