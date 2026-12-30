"""The route must be invariant to downstream scores, truth labels and identity."""

from random import Random

import pytest

from scripts import return_review as q


def test_mixing_archives():
    rows = [
        dict(row, name=k) for group in q.check().values() for k, row in group.items()
    ]
    rng = Random(2026123269)
    for i, r in enumerate(rows):
        r.update(success=i % 3 == 1, label=i % 2 == 1)
    before = q.route(rows)
    for field in (
        "name",
        "success",
        "label",
        "fallback",
        "hold",
        "restore",
        "withdraw",
    ):
        values = [row[field] for row in rows]
        rng.shuffle(values)
        for row, value in zip(rows, values, strict=True):
            row[field] = value
    assert q.route(rows) == before and len(rows) == 132


def test_both_directions_and_empty():
    assert q.queue([2], [3]) == {
        "restore": [2],
        "withdraw": [3],
        "hold": ["all_changes", "restore", "withdraw"],
    }
    assert q.queue([3], [3])["hold"] == []
    assert q.queue([2, 3], [])["hold"] == ["all_changes", "restore"]
    assert q.queue([], [2])["hold"] == ["all_changes", "withdraw"]


@pytest.mark.parametrize("invalid", [None, [False], [1], [2, 2], [3, 2]])
def test_invalid(invalid):
    with pytest.raises(ValueError):
        q.queue(invalid, [])
