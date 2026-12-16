"""Synthetic three-repeat cohorts. Every run has a distinct token weight."""

import json
from collections import Counter
from copy import deepcopy
from itertools import combinations, permutations

import pytest

from scripts import repeat_sensitivity as s

FIXED = ("size", "runs", "passes", "all_correct", "missed_questions", "tokens")
STOP = ("runs", "passes", "failures", "all_correct", "tokens", "saved_tokens")


def _rows():
    # The two isolated failures occur on different repeats but on the same cluster.
    rows = []
    for name, clusters, outcomes in (
        ("one", "ABC", "PPP"),
        ("two", "BCA", "FPP"),
        ("three", "CBA", "PEP"),
        ("four", "ACB", "FEF"),
    ):
        for rep, (cluster, outcome) in enumerate(zip(clusters, outcomes, strict=True), 1):
            rows.append(
                {
                    "question": "private-question-" + name,
                    "cluster": "private-cluster-" + cluster,
                    "repeat": rep,
                    "passed": outcome == "P",
                    "extra": outcome == "E",
                    "tokens": 1 << len(rows),
                }
            )
    return rows


def _fields(item, keys):
    return tuple(item[k] for k in keys)


@pytest.mark.parametrize("axis", ["cluster", "repeat"])
def test_all_fixed_subsets_and_global_orders_are_counted_with_their_exact_costs(axis):
    rows = _rows()
    before = deepcopy(rows)
    result = s.summarize(rows)
    assert rows == before
    assert result == s.summarize(rows[::-1]) == s.summarize(rows[1::2] + rows[::2])
    assert "private-" not in json.dumps(result)
    assert _fields(result, ("runs", "questions", "all_correct", "total_tokens")) == (12, 4, 1, 4095)
    axes = sorted({r[axis] for r in rows})
    failures = {(r["question"], r[axis]) for r in rows if not r["passed"]}
    fixed = []
    for size in (1, 2, 3):
        for subset in combinations(axes, size):
            selected = [r for r in rows if r[axis] in subset]
            failed = {q for q, value in failures if value in subset}
            passes = sum(r["passed"] for r in selected)
            tokens = sum(r["tokens"] for r in selected)
            fixed.append((size, 4 * size, passes, 4 - len(failed), 3 - len(failed), tokens))
    view = result[axis]
    assert isinstance(view["fixed"], list)
    assert Counter(_fields(item, FIXED) for item in view["fixed"]) == Counter(fixed)
    assert max(item["missed_questions"] for item in view["fixed"] if item["size"] == 2) == (
        2 if axis == "cluster" else 1
    )

    stops = []
    for order in permutations(axes):
        # A run is paid for exactly when no earlier slot for that question failed.
        selected = [
            r
            for r in rows
            if not any((r["question"], slot) in failures for slot in order[: order.index(r[axis])])
        ]
        tokens = sum(r["tokens"] for r in selected)
        stops.append((len(selected), len(selected) - 3, 3, 1, tokens, 4095 - tokens))
    assert isinstance(view["stop_on_failure"], list)
    assert Counter(_fields(item, STOP) for item in view["stop_on_failure"]) == Counter(stops)
    assert _fields(result["repeat"]["ascending"], STOP) == (7, 4, 3, 1, 719, 3376)


@pytest.mark.parametrize("passed", [False, True])
def test_one_question_with_equal_outcomes_and_zero_usage_keeps_every_schedule(passed):
    summary = s.summarize([row | {"passed": passed, "tokens": 0} for row in _rows()[:3]])
    assert summary["questions"] == 1 and summary["all_correct"] == int(passed)
    for axis in ("repeat", "cluster"):
        assert len(summary[axis]["fixed"]) == 7
        expected = (3, 3, 0, 1, 0, 0) if passed else (1, 0, 1, 0, 0, 0)
        assert [_fields(row, STOP) for row in summary[axis]["stop_on_failure"]] == [expected] * 6


def test_rematching_identical_runs_across_clusters_creates_apparent_changes_but_no_net_gain():
    rows = _rows()
    summary = s.summarize(rows)
    aliases = {"A": "z", "B": "x", "C": "y"}
    assert s.summarize([r | {"cluster": aliases[r["cluster"][-1]]} for r in rows]) == summary
    assert summary["cluster_sizes_by_repeat"] == [[1, 2, 1], [1, 2, 1], [2, 0, 2]]
    assert summary["passes"] == 7 and summary["with_extra"] == 2
    for condition, maximum in (("question", 2), ("question_and_cluster", 0)):
        comparison = summary["self_comparison"][condition]
        assert comparison["net"] == comparison["left_only_min"] == comparison["right_only_min"] == 0
        assert comparison["left_only_max"] == comparison["right_only_max"] == maximum


@pytest.mark.parametrize(
    "patch",
    [
        {"question": None},
        {"question": ""},
        {"repeat": True},
        {"repeat": 1.0},
        {"repeat": 0},
        {"repeat": 4},
        {"repeat": 2},
        {"cluster": ""},
        {"cluster": " "},
        {"cluster": 1},
        {"cluster": "private-cluster-B"},
        {"cluster": "different-set"},
        {"passed": 1},
        {"extra": 0},
        {"extra": True},
        {"tokens": -1},
        {"tokens": True},
        {"tokens": 1.0},
        {"tokens": None},
    ],
)
def test_invalid_fields_or_inconsistent_slots_are_not_silently_pooled(patch):
    rows = _rows()
    rows[0].update(patch)
    with pytest.raises(ValueError):
        s.summarize(rows)


@pytest.mark.parametrize("missing", ["question", "repeat", "cluster", "passed", "extra", "tokens"])
def test_missing_fields_are_not_inferred(missing):
    rows = _rows()
    del rows[3][missing]
    with pytest.raises(ValueError):
        s.summarize(rows)


@pytest.mark.parametrize("rows", [None, [], [None], tuple(_rows()), _rows()[:-1], _rows() + _rows()[:1]])
def test_empty_incomplete_or_duplicated_cohorts_are_rejected(rows):
    with pytest.raises(ValueError):
        s.summarize(rows)
