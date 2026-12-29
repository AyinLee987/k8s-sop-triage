"""A declared revision must agree with both old and new decisions."""

import pytest

from scripts import symptom_self_score as score


def test_first_change_is_not_always_a_hit():
    classify = score.classify
    first = classify([2, 3], {3: True}, [], [2, 3])
    assert first["fixed"] == [3] and first["status"] == "unresolved"
    wrong = classify([2, 3], {2: False, 3: True}, [], [2, 3])
    assert wrong["fixed"] == [3] and wrong["status"] == "wrong"
    assert wrong["guarded"] == 0 and wrong["lost"] == [2]
    missed = classify([2, 3], {2: False, 3: True}, [], [])
    assert missed["guarded"] == 1 and missed["status"] == "missed"
    hit = classify([2, 3], {2: False, 3: True}, [], [3])
    assert hit["status"] == "hit" and hit["first"] == 3 and hit["fixed"] == [3]
    invalid = classify([2, 3], {2: False, 3: True}, [], None)
    assert invalid["guarded"] == 0 and invalid["status"] == "invalid"
    assert not invalid["fixed"] and not invalid["lost"]


def test_exposed_actions_require_explicit_revision():
    mark = {
        "move": [],
        "quotes": [[2, [0, 6], [0, 9], "current", "target"]],
        "changes": [],
        "shifted": False,
    }
    assert score.decision([2], [2], "I", mark) == []
    with pytest.raises(ValueError):
        score.decision([2], [2], "S", mark)
    assert score.decision([2], [2], "S", {**mark, "changes": [2]}) == []
    with pytest.raises(ValueError):
        score.decision([2], [2], "I", {**mark, "changes": [2]})


def test_first_report_matches_blind_and_visible_inputs():
    slots, _, plans, truth = score.previous.archive()
    actions = score.trial.actions()
    errors = [(s, i) for (s, i), val in truth.items() if (i in actions[s]) != val]
    assert len(truth) == 31 and len(errors) == 7 and len({s for s, _ in errors}) == 7
    assert len(actions) == 33 and sum(map(len, slots.values())) == 43
    assert all(move == plans[s]["B1"] for s, move in actions.items())
    calls = score.trial.design()
    assert len(calls) == 132
    assert {tuple(v) for v in calls.values()} == {
        (s, a, rep) for s in actions for a in "IS" for rep in (1, 2)
    }


def test_public_records():
    result = score.check()
    for name, row in result["scores"]["all"].items():
        assert row["n"] == 33 and row["counts"]["errors"] == 7
        assert len(row["missed"]) + row["counts"]["fixed"] == 7
        assert sum(row["first_on_errors"].values()) == 7
        assert len(row["regression"]) == row["counts"]["lost"]
        assert (
            sum(
                v[name]["counts"]["errors"]
                for k, v in result["scores"].items()
                if k != "all"
            )
            == 7
        )
