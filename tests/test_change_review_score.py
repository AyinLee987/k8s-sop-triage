"""R408. The initial candidate and the follow-up candidate can both be wrong."""

from copy import deepcopy

import pytest

from scripts.change_review_score import score


def case(count=5):
    a, b, targets, old, new = ({} for _ in range(5))
    for case in ("first", "second", "both"):
        for i in range(count):
            k = f"{case}{i}"
            a[k] = {"service": "x"}
            b[k] = {"service": "y"}
            actual = {"first": "y", "second": "x", "both": "z"}[case] + str(i % 2)
            targets[k] = {"service": actual}
            if case == "second":
                a[k] = {"service": actual}
            if case == "first":
                b[k] = {"service": actual}
            old[k] = {
                "J": {"service": b[k]["service"], "wrong": "first"},
                "P": {"service": actual},
            }
            new[k] = {**deepcopy(old[k]), "S": {"service": a[k]["service"]}}
    return a, b, targets, old, new


def test_trivial_keepers_and_strict_gate():
    table = score(*case())
    assert table["passed"]
    methods = table["common"]["methods"]
    for k, a, b in (
        ("keep_first", 5, 5),
        ("keep_second", 10, 5),
        ("reject_both", 10, 5),
        ("P", 15, 15),
        ("J", 10, 5),
    ):
        assert (methods[k]["first"], methods[k]["exact"]) == (a, b)
    assert table["stable"] == [f"second{i}" for i in range(5)]
    assert table["groups"]["second"]["methods"]["P"]["exact"] == 5
    assert len(table["groups"]["both"]["methods"]["J"]["both_called_first"]) == 5
    assert table["pairs"]["J_service_to_J"]["changed"] == []
    assert table["service"]["S_to_P"]["net"] == 10


def test_joint_answer_can_disagree_with_its_own_pick():
    *args, new = case()
    new["second1"]["J"]["wrong"] = "second"
    d = score(*args, new)
    assert d["pairs"]["J_service_to_J"]["changed"] == ["second1"]
    assert d["pairs"]["J_service_to_J"]["exact"]["net"] == 1
    assert d["service"]["old_J_to_J"]["different_service"] == []


def test_missing_one_arm_shortens_every_comparison():
    *args, new = case()
    new["first0"]["S"] = None
    d = score(*args, new)
    assert d["common"]["n"] == 14 and d["missing"]["S"] == ["first0"]
    assert not d["gate"]["coverage"] and not d["passed"]
    assert d["common"]["methods"]["old_P"]["first"] == 14
    assert "first0" not in d["tickets"]


def test_service_scope_requires_repeat():
    a, b, labels, old, new = case()
    for i in (1, 3):
        old[f"second{i}"]["P"]["service"] = "y"
    d = score(a, b, labels, old, new)
    assert not d["gate"]["diverse"] and not d["passed"]
    assert d["services"] == ["x0"]


def test_joint_always_right_or_unchanged():
    a, b, labels, old, new = case()
    for k, row in new.items():
        row["J"]["wrong"] = k[:-1]
    d = score(a, b, labels, old, new)
    assert not d["gate"]["first"] and not d["gate"]["exact"] and not d["passed"]
    a["second0"] = b["second0"]
    with pytest.raises(ValueError):
        score(a, b, labels, old, new)
