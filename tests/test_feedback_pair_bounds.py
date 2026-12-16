"""Check paired outcomes against every legal reassignment of tiny synthetic samples."""

from collections import Counter
from itertools import permutations, product

import pytest

from triage.feedback_pairs import transitions


def _enumerate(rows):
    # Fix the left order. Try every global permutation of the right side and
    # discard those crossing either a question or a condition boundary.
    positions = range(len(rows))

    def cells(order):
        return Counter((rows[i][2], rows[j][3]) for i, j in enumerate(order))

    original = cells(positions)
    alternatives = [
        cells(order)
        for order in permutations(positions)
        if all(rows[i][:2] == rows[j][:2] for i, j in enumerate(order))
    ]
    changes = []
    for question in {row[0] for row in rows}:
        answers = [row for row in rows if row[0] == question]
        changes.append(sum(row[3] for row in answers) - sum(row[2] for row in answers))
    return {
        "both": original[True, True],
        "left_only": original[True, False],
        "right_only": original[False, True],
        "neither": original[False, False],
        "net": sum(changes),
        "left_only_min": min(c[True, False] for c in alternatives),
        "left_only_max": max(c[True, False] for c in alternatives),
        "right_only_min": min(c[False, True] for c in alternatives),
        "right_only_max": max(c[False, True] for c in alternatives),
        "questions_up": sum(n > 0 for n in changes),
        "questions_down": sum(n < 0 for n in changes),
        "questions_tied": changes.count(0),
    }


@pytest.mark.parametrize(
    "layout",
    [
        [("Q1", "a")],
        [("Q1", "a")] * 4,
        [("Q1", "a"), ("Q1", "b")] * 2,
        [("Q1", "a"), ("Q2", "a")] * 2,
        [("Q1", "a"), ("Q2", "b"), ("Q1", "b"), ("Q2", "a")],
    ],
)
def test_every_binary_outcome_and_legal_permutation(layout):
    outcomes = list(product((False, True), repeat=2))
    for pairs in product(outcomes, repeat=len(layout)):
        rows = [(*scope, *pair) for scope, pair in zip(layout, pairs, strict=True)]
        expected = _enumerate(rows)
        actual = transitions(rows)
        assert {key: actual[key] for key in expected} == expected, rows


def test_condition_limits_permutations_but_question_totals_span_conditions():
    # All rows use the same cluster. Only Q2 has two interchangeable repeats.
    # Q1's gain and loss cancel when counting questions, never when matching rows.
    rows = [
        ("Q1", "cluster-a/quiet", True, False),
        ("Q2", "cluster-a/quiet", False, True),
        ("Q3", "cluster-a/noisy", True, False),
        ("Q1", "cluster-a/noisy", False, True),
        ("Q2", "cluster-a/noisy", False, True),
        ("Q3", "cluster-a/quiet", True, True),
        ("Q2", "cluster-a/quiet", True, False),
    ]
    expected = _enumerate(rows)
    assert expected["questions_up"] == expected["questions_down"] == expected["questions_tied"] == 1
    assert expected["left_only_min"] == expected["right_only_min"] == 2
    assert expected["left_only_max"] == expected["right_only_max"] == 3
    for order in (rows, rows[::-1]):
        actual = transitions(order)
        assert {key: actual[key] for key in expected} == expected


def test_no_pairs_are_not_a_tie():
    with pytest.raises(ValueError):
        transitions([])


@pytest.mark.parametrize("side", [2, 3])
@pytest.mark.parametrize("integer", [0, 1, 2, -1])
def test_integer_outcomes_are_not_booleans(side, integer):
    row = ["Q1", "a", False, True]
    row[side] = integer
    with pytest.raises(ValueError):
        transitions([("Q1", "a", True, False), tuple(row)])
