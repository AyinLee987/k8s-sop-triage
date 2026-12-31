import pytest

from scripts import recovery_result as result
from scripts import recovery_steps as r


def sample():
    return {
        k: {"target": "a", "emitter": "b", "operation": None, "first": x, "final": y}
        for k, x, y in (
            ("p", "a", "a"),
            ("q", "a", "b"),
            ("r", "b", "a"),
            ("s", "b", "b"),
            ("t", "b", "c"),
        )
    }


def test_distinguish_a_persistent_failure_from_another_wrong_choice():
    rows = sample()
    out = r.evaluate(rows)
    assert out["class"] == {
        "p": "clean",
        "q": "new",
        "r": "recovered",
        "s": "persistent",
        "t": "changed_wrong",
    }
    change = out["methods"]["change"]
    assert change["exact"] == 2 and change["terminal"] == 0
    assert change["first_wrong"] == 2
    assert change["macro"] == [1, 2]


def test_abstentions_remain_in_macro_denominator_and_inconsistencies_are_visible():
    guesses = {"p": "neither", "q": "unknown", "r": "review", "s": "first", "t": None}
    out = r.metrics(sample(), guesses)
    assert out["macro"] == [1, 4]
    assert out["inconsistent"] == out["unknown"] == out["missing"] == 1
    assert out["recovered_flagged"] == out["false_terminal"] == 1
    assert out["terminal"] == 0
    with pytest.raises(ValueError):
        r.metrics(sample(), {"p": "unknown"})


def test_anonymous_does_not_call_the_operation_rule():
    rows = sample()
    for x in rows.values():
        x.pop("operation")
    guess = {k: r.steps.truth(x) for k, x in rows.items()}
    out = r.evaluate(rows, True, {"test": guess})
    assert "operation" not in out["methods"]
    assert out["methods"]["test"]["terminal"] == 3
    assert out["gate"]["test"]["passed"]
    del rows["q"], guess["q"]
    out = r.evaluate(rows, True, {"test": guess})
    assert out["methods"]["test"]["macro"] == [1, 1]
    assert not out["gate"]["test"]["passed"]


def test_controls_do_not_change_when_truth_changes():
    rows = sample()
    initial = r.controls(rows, False)
    for x in rows.values():
        x["target"] = "other"
    assert r.controls(rows, False) == initial


def test_prior_drafts_and_shared_initial_choice_count_once():
    old = result.infrastructure()
    assert len(old["any"]["class"]["new"]) == 2
    assert not old["any"]["methods"]["change"]["terminal"]
    assert [g["methods"]["change"]["exact"] for g in old["groups"].values()] == [
        85,
        87,
        82,
        88,
    ]
    assert all(
        g["methods"]["operation"]["unknown"] == 22 for g in old["groups"].values()
    )


def test_rebuild_frozen_report_with_agents():
    d = result.verified()
    assert d["RE3"]["T"]["methods"]["operation"]["exact"] == 30
    assert "operation" not in d["RE3"]["M"]["methods"]
    assert d["RE3"]["M"]["counts"]["new"] == 0
    for group in d["RE3"].values():
        assert all(not g["passed"] for g in group["gate"].values())
