"""Exact probability checks with synthetic groups and verdicts only."""

import json
from fractions import Fraction as F

import pytest
from test_review_retry import _pool

from scripts import review_retry_budget as budget
from triage import retry_queue as queue


def test_choose_using_currently_available_reports_only():
    groups = (("syntax",), ("tools", "nonfinal"), ("none",), ("nonfinal",), ("syntax", "syntax", "tools"))
    assert queue.choices(groups, "uniform") == (0, 1, 3)
    assert queue.choices(groups, "blind") == (0, 2, 3)
    assert queue.choices(groups, "breadth") == (0, 3)
    assert queue.choices(groups, "depth") == (1,)
    assert queue.choices(groups, "format_first") == (0, 3)
    assert queue.choices(groups, "tool_first") == (1,)
    assert queue.choices((("none",), ("syntax",) * 3), "format_first") == ()
    assert queue.selected(("nonfinal", "tools")) == 0
    assert queue.selected(("nonfinal", "tools"), prefer_final=True) == 1
    assert queue.selected(("tools", "none", "none"), prefer_final=True) == 1
    assert queue.selected(("syntax", "nonfinal"), prefer_final=True) == 0


@pytest.mark.parametrize(
    "history", [("invalid",), ("unverified",), ("feedback",), (), ("tools",) * 4, "none", ("syntax", True)]
)
def test_unknown_cases_do_not_silently_consume_or_release_budget(history):
    with pytest.raises(ValueError):
        queue.choices((history,), "depth")
    with pytest.raises(ValueError):
        queue.selected(history)


def test_only_complete_policies_can_be_used():
    with pytest.raises(ValueError):
        queue.choices((), "depth")
    with pytest.raises(ValueError):
        queue.choices((("tools",),), "grade")
    with pytest.raises(ValueError):
        queue.selected(("syntax",), prefer_final=1)


def test_stepwise_mass_not_uniform_over_end_states_or_paths():
    # A becomes clear on its second try. B still needs a third.
    # A then B has mass 1/2. B then A and B then B have mass 1/4 each.
    histories = (("tools", "none", "syntax"), ("tools", "tools", "none"))
    start = {(1, 1): F(1)}
    middle = budget._frontier(histories, start, "uniform")
    assert middle == {(2, 1): F(1, 2), (1, 2): F(1, 2)}
    assert budget._frontier(histories, middle, "uniform") == {(2, 2): F(3, 4), (1, 3): F(1, 4)}
    assert budget._frontier(histories, middle, "breadth") == {(2, 2): 1}
    assert budget._frontier(histories, middle, "depth") == {(2, 2): F(1, 2), (1, 3): F(1, 2)}


def _plans(pair):
    screens, labels = pair
    return budget.evaluate(budget.freeze(screens), labels, screens.keys())


def _one(plans, policy, n, order="123"):
    (result,) = [p for p in plans if (p["order"], p["budget"], p["policy"]) == (order, n, policy)]
    return result


def test_exactly_one_gain_only_when_both_extras_reach_same_target():
    plans = _plans(
        _pool(
            (("tools", "none", "syntax"), (True, True, False)),
            (("tools", "tools", "none"), (False, False, True)),
        )
    )
    assert len(plans) == 108
    uniform = _one(plans, "uniform", 2)
    assert uniform["terminal_states"] == 2
    assert (uniform["min_tokens"], uniform["max_tokens"]) == (27, 57)
    assert uniform["passed_distribution"] == {"1": "3/4", "2": "1/4"}
    assert uniform["means"]["tokens"] == "69/2"
    assert uniform["means"]["third"] == uniform["means"]["improved"] == "1/4"
    assert uniform["means"]["runs"] == "4"
    assert _one(plans, "depth", 2)["means"]["passed"] == "3/2"
    assert _one(plans, "breadth", 2)["means"]["passed"] == "1"
    assert _one(plans, "depth", 1)["means"]["passed"] == "1"
    assert _one(plans, "depth", 4)["means"]["runs"] == "5"
    assert _one(plans, "blind", 4)["means"]["runs"] == "6"
    assert _one(plans, "depth", 2, "321")["means"]["first_tokens"] == "36"
    text = json.dumps(plans)
    assert "FL01" not in text and "FL02" not in text and ".json" not in text


def test_readable_fallback_can_hurt_even_when_original_has_structural_issue():
    pair = _pool((("nonfinal", "tools", "none"), (True, False, True)))
    row = _one(_plans(pair), "format_first", 1)["means"]
    assert row["passed"] == row["final_regressed"] == row["final_worse"] == "1"
    assert row["passed_final"] == row["final_passed"] == row["final_passed_final"] == "0"


def test_relabeling_and_case_keys_do_not_affect_queue():
    pair = _pool(
        (("tools", "none", "syntax"), (True, False, False)),
        (("tools", "tools", "none"), (False, False, True)),
    )
    original = _plans(pair)
    screens, labels = pair
    assert _plans((dict(reversed(screens.items())), dict(reversed(labels.items())))) == original
    for label in labels.values():
        label["passed"] = not label["passed"]
    for before, after in zip(original, _plans(pair), strict=True):
        for k in ("tokens", "runs", "third"):
            assert before["means"][k] == after["means"][k]
        assert F(before["means"]["passed"]) + F(after["means"]["passed"]) == 2
    labels["FL01-r2.json"]["passed"] = 1
    with pytest.raises(ValueError):
        _plans(pair)
    del labels["FL01-r2.json"]
    with pytest.raises(ValueError):
        _plans(pair)


def test_unseen_suffixes_do_not_change_assignments_or_cost():
    screens, labels = _pool(*[(("tools", "none", "tools"), (True, False, True))] * 3)
    before = _plans((screens, labels))
    for name, row in screens.items():
        if name.endswith("r3.json"):
            row.update(group="nonfinal", priority=False, total_tokens=4999)
            labels[name]["passed"] = False
    after = _plans((screens, labels))
    for policy in queue.POLICIES:
        assert _one(before, policy, 1) == _one(after, policy, 1)
    assert _one(before, "blind", 4) != _one(after, "blind", 4)


def test_all_clear_can_leave_extra_budget_unspent():
    inputs = _pool(*[(("none",) * 3, (True, False, False))] * 2)
    plans = _plans(inputs)
    for policy in queue.POLICIES:
        row = _one(plans, policy, 4)
        assert row["means"]["runs"] == ("6" if policy == "blind" else "2")
        assert row["means"]["passed"] == "2"
        assert row["means"]["latest_passed"] == ("0" if policy == "blind" else "2")


@pytest.mark.parametrize("policy", ["blind", "blind_depth", "blind_uniform"])
def test_blind_allocations_ignore_all_group_values_even_after_clear(policy):
    assert (
        queue.choices((("none",), ("none", "none"), ("tools",)), policy)
        == {"blind": (0, 2), "blind_depth": (1,), "blind_uniform": (0, 1, 2)}[policy]
    )
    start = {(1, 1, 1): F(1)}
    a = b = start
    for _ in range(6):
        a = budget._frontier((("none",) * 3,) * 3, a, policy)
        b = budget._frontier((("tools",) * 3,) * 3, b, policy)
        assert a == b


def test_only_one_target_can_improve_and_only_on_its_third_answer():
    pool = _pool(
        (("tools", "tools", "none"), (False, False, True)),
        (("tools", "none", "none"), (True, True, True)),
        (("none",) * 3, (True, True, True)),
        (("none",) * 3, (True, True, True)),
    )
    screens, labels = pool
    plans = budget.evaluate(budget.freeze(screens, policies=queue.CONTROLLED), labels, screens.keys())
    assert len(plans) == 144
    assert [p for p in plans if p["policy"] in queue.POLICIES] == _plans(pool)
    for policy, probability in {
        "blind": 0,
        "breadth": 0,
        "blind_uniform": F(1, 16),
        "uniform": F(1, 4),
        "blind_depth": F(1, 4),
        "depth": F(1, 2),
    }.items():
        row = _one(plans, policy, 2)
        assert row["means"]["runs"] == "6"
        assert row["means"]["improved"] == str(probability)
        assert F(row["means"]["passed"]) == 3 + probability
    assert _one(plans, "blind_depth", 4)["means"]["improved"] == "1/2"
