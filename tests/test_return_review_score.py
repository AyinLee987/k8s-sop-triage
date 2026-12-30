"""Regression, joint rollback and item accuracy are different outcomes."""

import pytest

from scripts import return_review_score as q


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "passes,expected",
    [({(2, 3)}, [[2, 3]]), ({(2, 3), (2,)}, [[2]]), ({(2, 3), (2,), (3,)}, [[2], [3]])],
)
def test_inclusion_minimal(reverse, passes, expected):
    start, end = ([2, 3], []) if reverse else ([], [2, 3])
    result = q.event(start, end, lambda v: "11" if v in passes else "00")
    assert result["minimum"] == expected
    assert result["effect"] == ("regression" if reverse else "recovery")


def test_not_a_loss():
    assert q.event([3], [], lambda move: "11" if move else "01") == {
        "reads": ["11", "01"],
        "effect": "disputed",
    }
    assert q.transition("10", "10") == "disputed"
    with pytest.raises(ValueError):
        q.transition("00", "0?")


def test_archived_outcomes():
    obj = q.check()
    for arm, d in obj["trials"].items():
        assert d["unchanged"] + len(d["changed"]) == 33
        assert d["fallback"] == (["N002"] if arm == "S1" else [])
        for m in q.METRICS:
            x = d["rules"][m]
            assert x["restore"]["review"] == 5
            assert x["restore"]["caught"] == 2 and x["restore"]["blocked"] == 1
            assert x["restore"]["blocked_real_restore"] == 3
            assert x["restore"]["final_pass"] == 1 + x["none"]["final_pass"]
            assert d["changed"]["FV08-r2"][m]["minimum"] == (
                [[2, 3]] if arm in ("I2", "S1") else [[3]]
            )
            assert x["all_changes"]["final_pass"] == x["none"]["before_pass"]
