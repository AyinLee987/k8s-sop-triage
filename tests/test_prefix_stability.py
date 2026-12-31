"""R350 synthetic membership changes, including exact reference ties."""

import json
from copy import deepcopy

import pytest

from scripts.prefix_stability import evaluate


def sample(names):
    early = {k: [["a"], ["a"], ["a"]] for k in names}
    late = {k: [["a", "x"], ["x", "a"]] for k in names}
    truth = {k: ["a"] for k in names}
    later = {k: {"x": [[15, 9]]} for k in names}
    return early, late, truth, ["a", "x"], later


def test_all_four_directions_on_one_report_with_nonchanges_at_risk():
    args = (
        {"X-r1": [["a", "x"]] * 3},
        {"X-r1": [["b", "y"]] * 2},
        {"X-r1": ["a", "b"]},
        ["a", "b", "x", "y", "z"],
        {"X-r1": {"a": [[4, 10]]}},
    )
    original = deepcopy(args)
    out = evaluate(*args)
    assert args == original and out == json.loads(json.dumps(out))
    main = out["main"]
    for d, s in (
        ("added_extra", "y"),
        ("lost_true", "a"),
        ("removed_extra", "x"),
        ("found_true", "b"),
    ):
        item = main["robust"][d]
        assert item["count"] == 1 and item["items"] == [["X-r1", s]]
        assert item["risk"] == item["denominator"] == (2 if s == "y" else 1)
    assert main["both"] == ["X-r1"]
    assert main["robust"]["lost_true"]["locatable"] == [["X-r1", "a", [[4, 10]]]]
    assert not out["advance"]


def test_two_questions_need_new_visible_pages_for_the_changed_service():
    args = sample(["X-r1", "X-r2", "Y-r1"])
    args[4]["Y-r1"] = {"a": [[9, 10]]}
    out = evaluate(*args)
    assert not out["advance"] and out["gate"]["added_extra"]["above"]
    assert out["main"]["robust"]["added_extra"]["locatable_questions"] == ["X"]
    args[4]["Y-r1"] = {"x": [[8, 9]]}
    out = evaluate(*args)
    assert out["advance"] and out["gate"]["added_extra"]["passed"]
    assert not out["gate"]["lost_true"]["passed"]


def test_pair_subsets_and_oriented_reference_do_not_count_as_stable_changes():
    args = sample(["X-r1"])
    args[0]["X-r1"][0].append("x")
    result = evaluate(*args)["main"]
    assert result["robust"]["added_extra"]["risk"] == 0
    assert result["pairs"]["12"]["added_extra"]["count"] == 1
    assert result["pairs"]["01"]["added_extra"]["count"] == 0
    assert result["pairs"]["02"]["added_extra"]["count"] == 0
    assert result["reread"]["added_extra"] == {
        "count": 2,
        "denominator": 4,
        "rate": 0.5,
    }
    assert result["reread"]["removed_extra"] == {
        "count": 2,
        "denominator": 2,
        "rate": 1.0,
    }
    assert len(result["cross"]) == 6
    assert result["cross"]["00"]["added_extra"]["denominator"] == 0
    assert result["cross"]["11"]["added_extra"]["count"] == 1
    assert result["disagreement"]["early"] == {"objects": 1, "reports": ["X-r1"]}


def test_late_disagreement_excluded_from_denominator_only():
    args = sample(["X-r1", "Y-r1"])
    args[1]["Y-r1"][1] = ["a"]
    main = evaluate(*args)["main"]
    change = main["robust"]["added_extra"]
    assert (change["risk"], change["denominator"], change["count"]) == (2, 1, 1)
    assert main["disagreement"]["late"]["reports"] == ["Y-r1"]
    assert main["robust"]["found_true"]["rate"] is None


def test_empty_changes_sensitivity_only_and_invalid_is_never_included():
    args = sample(["X-r1", "Y-r1", "Z-r1"])
    args[0]["Z-r1"][0] = None
    for k in ("X-r1", "Y-r1"):
        args[1][k] = [[], []]
        args[4][k] = {"a": [[18, 11]]}
    out = evaluate(*args)
    assert out["main"]["n"] == 0 and out["sensitivity"]["n"] == 2
    assert len(out["empty"]) == 4 and out["invalid"] == [["Z-r1", "e0"]]
    assert out["sensitivity"]["robust"]["lost_true"]["count"] == 2
    assert not out["advance"]


def test_equal_rate_is_insufficient_even_with_two_localizable_questions():
    args = sample([f"X{i}-r1" for i in range(15)])
    for i in range(2, 6):
        args[1][f"X{i}-r1"] = [["a"], ["a"]]
    for i in range(6, 15):
        args[0][f"X{i}-r1"] = [["a"], ["a", "x"], ["a", "x"]]
    out = evaluate(*args)
    main = out["main"]
    assert (
        main["robust"]["added_extra"]["rate"]
        == main["reread"]["added_extra"]["rate"]
        == 1 / 3
    )
    assert out["gate"]["added_extra"] == {
        "above": False,
        "enough": True,
        "passed": False,
    }
    assert not out["advance"]


def test_incomplete_input_is_not_an_abstention():
    args = sample(["X"])
    args[1]["X"].pop()
    with pytest.raises(ValueError):
        evaluate(*args)
