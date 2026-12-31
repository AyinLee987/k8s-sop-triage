"""R357 synthetic repeated decisions only."""

import json
from copy import deepcopy

import pytest

from scripts.cited_page_score import evaluate


def study(full=True):
    targets = {"x": "mail", "y": "cart"}
    exact = {"E": 1, "L": 3}
    if full:
        exact.update(A=3, B=1, C=2, D=4)
    return {
        k: {
            f"{arm}{i}": [service] if i <= n else []
            for arm, n in exact.items()
            for i in range(1, 5)
        }
        for k, service in targets.items()
    }, targets


def test_first_stage_thresholds_and_absent_second_stage():
    picks, targets = study(False)
    out = evaluate(picks, targets)
    assert out["proceed"] and not out["advance"] and out["stage"] == 1
    assert out["cases"]["x"]["add"] is out["cases"]["x"]["remove"] is None
    assert out["cases"]["x"]["arms"]["E"]["empty"] == 3
    picks["y"]["E2"] = ["cart"]
    picks["y"]["L4"] = ["cart"]
    assert not evaluate(picks, targets)["proceed"]  # L−E=2 alone is not enough.
    picks["y"]["E1"] = picks["y"]["E2"] = []
    picks["y"]["L4"] = picks["y"]["L3"] = []
    assert not evaluate(picks, targets)["proceed"]


def test_opposite_direction_contrasts_and_two_cases_required():
    picks, targets = study()
    old = deepcopy(picks)
    out = evaluate(picks, targets)
    assert picks == old and out == json.loads(json.dumps(out))
    assert out["proceed"] and out["advance"] and out["stage"] == 2
    assert (
        out["cases"]["y"]["add"]["exact"] == out["cases"]["y"]["remove"]["exact"] == 2
    )
    picks["x"]["D2"] = ["mail", "extra"]
    out = evaluate(picks, targets)
    assert not out["advance"]
    assert out["cases"]["x"]["remove"]["hit"] == 2
    assert out["cases"]["x"]["remove"]["exact"] == 1
    assert not evaluate({"y": picks["y"]}, {"y": "cart"})["proceed"]


@pytest.mark.parametrize("arm", ["E", "L", "A", "B", "C", "D"])
def test_no_invalid_response_can_pass(arm):
    picks, targets = study()
    picks["x"][arm + "4"] = None
    out = evaluate(picks, targets)
    row = out["cases"]["x"]["arms"][arm]
    assert row["invalid"] == 1 and row["runs"][3] is None
    assert out["proceed"] == (arm not in ("E", "L"))
    assert not out["advance"]


def test_repeated_extras_count_once_per_read_and_exact_is_not_hit():
    picks, targets = study()
    for i in range(1, 5):
        picks["x"][f"E{i}"] = ["mail", "extra", "extra"] if i < 4 else ["mail", "other"]
    row = evaluate(picks, targets)["cases"]["x"]["arms"]["E"]
    assert row["hit"] == 4 and row["exact"] == row["empty"] == 0
    assert row["frequency"] == {"extra": 3, "other": 1}
    assert row["extras"] == 4 and row["stable"] == ["extra"]


def test_new_stable_extras_report_both_directions():
    picks, targets = study()
    for i in range(1, 4):
        picks["x"][f"A{i}"] = ["mail", "new"]
        picks["x"][f"B{i}"] = ["old"]
    contrast = evaluate(picks, targets)["cases"]["x"]["add"]
    assert contrast["new_stable"] == ["new"] and contrast["removed_stable"] == ["old"]
    assert not contrast["passed"]


def test_partial_phase_must_use_explicit_missing_slots():
    picks, targets = study()
    del picks["y"]["A3"]
    with pytest.raises(ValueError):
        evaluate(picks, targets)
