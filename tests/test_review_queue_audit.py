"""Synthetic matched review sets with known outcomes and independent repeat choices."""

import json
from copy import deepcopy

import pytest

from scripts import review_queue_audit as audit

_COUNTS = ("questions", "runs", "passed", "failed", "total_tokens", "passed_tokens", "failed_tokens")


def _cohort(*questions):
    screens, labels = {}, {}
    for number, repeats in enumerate(questions, 1):
        for repeat, (group, passed, tokens) in enumerate(repeats, 1):
            name = f"FL{number:02d}-r{repeat}.json"
            screens[name] = {"group": group, "priority": group in ("syntax", "tools"), "total_tokens": tokens}
            labels[name] = {"passed": passed}
    return screens, labels


@pytest.fixture
def pair():
    return _cohort(
        [("tools", False, 3), ("none", True, 1), ("nonfinal", False, 4)],
        [("syntax", False, 4), ("tools", True, 2), ("none", True, 3)],
    )


def _counts(row):
    assert all(type(row[key]) is int for key in _COUNTS)
    return tuple(row[key] for key in _COUNTS)


def _matched(report, expected, within, at_least, both):
    matched = report["matched"]
    assert matched["by_failures"] == expected
    assert all(type(count) is int for count in matched["by_failures"].values())
    for key, value in zip(
        ("plans", "within_tokens", "at_least", "both"),
        (sum(expected.values()), within, at_least, both),
        strict=True,
    ):
        assert type(matched[key]) is int and matched[key] == value


def test_one_of_three_and_two_of_three_are_independent_choices_with_one_joint_budget(pair):
    screens, labels = pair
    before = deepcopy(pair)
    result = audit.summarize(screens, labels)
    assert pair == before
    assert _counts(result["all"]) == (2, 6, 3, 3, 17, 6, 11)
    assert _counts(result["priority"]) == (2, 3, 1, 2, 9, 2, 7)
    assert _counts(result["rest"]) == (2, 3, 2, 1, 8, 4, 4)
    assert _counts(result["groups"]["tools"]) == (2, 2, 1, 1, 5, 2, 3)
    assert _counts(result["groups"]["syntax"]) == (1, 1, 0, 1, 4, 0, 4)
    assert _counts(result["groups"]["none"]) == (2, 2, 2, 0, 4, 4, 0)
    assert _counts(result["groups"]["nonfinal"]) == (1, 1, 0, 1, 4, 0, 4)
    # Costs by first-question choice: (9,10,8), (7,8,6), (10,11,9).
    # The final 9 overspends on the first question and saves on the second.
    _matched(result, {"0": 1, "1": 4, "2": 4}, within=6, at_least=4, both=1)
    assert result == audit.summarize(dict(reversed(screens.items())), labels)
    assert result == audit.summarize(screens, dict(reversed(labels.items())))
    encoded = json.dumps(result, allow_nan=False)
    for token in ("FL01", "FL02", "-r1.json", "by_run"):
        assert token not in encoded


@pytest.mark.parametrize("cost", [0, 7, 2**54 + 1])
def test_cost_and_verdict_ties_count_distinct_subsets_including_the_actual_queue(cost):
    pair = _cohort([("tools", False, cost), ("none", False, cost), ("none", True, cost)])
    result = audit.summarize(*pair)
    _matched(result, {"0": 1, "1": 2}, within=3, at_least=2, both=2)
    assert result["all"]["total_tokens"] == 3 * cost


@pytest.mark.parametrize("selected", [False, True])
def test_an_empty_or_full_selection_leaves_exactly_one_plan(selected):
    group = "syntax" if selected else "none"
    result = audit.summarize(*_cohort([(group, False, 0), (group, False, 2), (group, True, 4)]))
    assert _counts(result["rest" if selected else "priority"]) == (0,) * 7
    assert _counts(result["priority" if selected else "rest"]) == _counts(result["all"])
    _matched(result, {"2" if selected else "0": 1}, within=1, at_least=1, both=1)


@pytest.mark.parametrize(
    "key,values",
    [
        ("group", ["arbitrary", "none", False, None]),
        ("priority", [False, 1, 1.0, "true", None]),
        ("total_tokens", [-1, 3.0, True, False, None, "3"]),
        ("passed", [0, 1, 0.0, "false", None]),
    ],
)
def test_invalid_or_missing_values_cannot_silently_change_the_selection_or_denominator(pair, key, values):
    screens, labels = pair
    row = (labels if key == "passed" else screens)["FL01-r1.json"]
    for value in values:
        row[key] = value
        with pytest.raises(ValueError):
            audit.summarize(screens, labels)
    del row[key]
    with pytest.raises(ValueError):
        audit.summarize(screens, labels)


@pytest.mark.parametrize("missing", ["labels", "screens", "both"])
def test_each_repeated_investigation_requires_both_exact_keys(pair, missing):
    screens, labels = pair
    if missing != "screens":
        labels.pop("FL01-r2.json")
    if missing != "labels":
        screens.pop("FL01-r2.json")
    with pytest.raises(ValueError):
        audit.summarize(screens, labels)


@pytest.mark.parametrize("name", ["FL01-r4.json", "FL01-r0.json", "FL01-r02.json", "other-r2.json", "FL01-r2"])
def test_matching_invalid_keys_do_not_substitute_for_a_repeat(pair, name):
    for rows in pair:
        rows[name] = rows.pop("FL01-r2.json")
    with pytest.raises(ValueError):
        audit.summarize(*pair)


def test_empty_cohort_is_distinct_from_a_valid_cohort_with_no_priority_entries():
    with pytest.raises(ValueError):
        audit.summarize({}, {})


def test_eight_independent_single_selections_reach_the_full_exact_search_limit():
    repeats = [("tools", False, 0), ("none", True, 0), ("none", True, 0)]
    result = audit.summarize(*_cohort(*([repeats] * 8)))
    # For each k, choose k questions where the failing repeat is selected.
    # Every other question has two different passing alternatives.
    counts = {"0": 256, "1": 1024, "2": 1792, "3": 1792, "4": 1120, "5": 448, "6": 112, "7": 16, "8": 1}
    _matched(result, counts, within=6561, at_least=1, both=1)
    with pytest.raises(ValueError):
        audit.summarize(*_cohort(*([repeats] * 9)))
