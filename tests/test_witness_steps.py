import pytest

from scripts import witness_steps as s


def rows():
    return {
        k: {"first": x, "final": y, "send": go, "target": "cart"}
        for k, x, y, go in [
            ("a", "mail", "mail", True),
            ("b", "cart", "mail", False),
            ("c", "cart", "cart", True),
            ("d", "mail", "cart", True),
        ]
    }


def test_earliest_step_is_not_the_complete_pair():
    cases = rows()
    exact = {k: s.truth(v) for k, v in cases.items()}
    assert exact == {"a": "both", "b": "review", "c": "neither", "d": "first"}
    guess = {**exact, "a": "first"}
    out = s.score(cases, guess)
    assert out["exact"] == 3 and out["earliest"] == 4
    assert out["earliest_release"] == 1 and out["located_release"] == 0
    assert out["keys"]["impossible"] == ["a"]
    assert out["steps"]["review"] == {"tp": 1, "fn": 1, "fp": 0, "tn": 2}


def test_no_abstention_or_invalid_response_gets_credit():
    cases = rows()
    guess = {"a": "unknown", "b": None, "c": "both", "d": "neither"}
    out = s.score(cases, guess)
    assert out["unknown"] == out["missing"] == out["false_alarm"] == out["missed"] == 1
    assert not out["earliest"] and not out["exact"]
    with pytest.raises(ValueError):
        s.score(cases, {**guess, "b": "send"})


def test_paired_change_requires_both_controls_beaten():
    cases = rows()
    ans = {
        k: {"A": "neither", "G": s.truth(row), "S": s.truth(row)}
        for k, row in cases.items()
    }
    assert not s.compare(cases, ans)["passed"]
    ans["b"]["G"] = "unknown"
    report = s.compare(cases, ans)
    assert report["passed"] and report["pairs"]["G"]["gain"] == ["b"]
    ans["a"]["S"] = None
    assert not s.compare(cases, ans)["passed"]


def test_wrong_turn_and_false_alarm_are_separate():
    out = s.score(rows(), {"a": "review", "b": "first", "c": "review", "d": "neither"})
    assert out["moved"] == 2 and out["missed"] == out["false_alarm"] == 1
    assert out["exact"] == 0 and out["earliest"] == 0
