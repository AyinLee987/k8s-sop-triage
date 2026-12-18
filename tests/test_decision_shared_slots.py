"""Independent brute-force check for shared slot counts and tie weighting."""

from itertools import combinations
from statistics import mean

import pytest

from scripts import decision_shared_slots as shared
from tests.test_decision_review_slots import _row


def _inputs(q):
    rows = {
        f"T{i}-r{j}.json": _row(1 + i + j, (2 * i + j) % 4, *("tool_preview",) * (j != 1))
        for i in range(q)
        for j in (1, 2, 3)
    }
    return rows


@pytest.mark.parametrize("q", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("mode", ["all", "none", "mixed"])
def test_all_shared_choices_match_enumeration(q, mode):
    rows = _inputs(q)
    labels = {n: {"passed": mode == "none" or (mode == "mixed" and i % 4 < 2)} for i, n in enumerate(rows)}
    result = shared.summarize(rows, shared.freeze(rows), labels)
    assert result == shared.summarize(rows, shared.freeze(dict(reversed(list(rows.items())))), labels)
    affected = {n.partition("-")[0] for n in rows if not labels[n]["passed"]}
    for key, p in result["profiles"].items():
        # Independent oracle. Compare the sorted list of priorities achieved
        # by every subset to the best list, without a threshold split.
        scores = {n: shared.slots._score(row)[key] for n, row in rows.items()}
        best = sorted(scores.values(), reverse=True)[:q]
        paths = [
            group for group in combinations(rows, q) if sorted((scores[n] for n in group), reverse=True) == best
        ]
        assert p["plans"] == len(paths)
        hits = [[n for n in group if not labels[n]["passed"]] for group in paths]
        scope = [len({n.partition("-")[0] for n in g}) for g in hits]
        seen = [len({n.partition("-")[0] for n in g}) for g in paths]
        assert p["all_failed_questions"] == scope.count(len(affected))
        for field, values in [
            ("failed", list(map(len, hits))),
            ("failed_questions", scope),
            ("reviewed_questions", seen),
        ]:
            assert p[field] == {"min": min(values), "max": max(values), "mean": round(mean(values), 3)}
        assert p["mean_turns"] == round(mean(sum(rows[n]["turns"] for n in group) for group in paths), 2)


def test_full_budget_equal_priority():
    screens = _inputs(8)
    labels = {n: {"passed": False} for n in screens}
    p = shared.summarize(screens, shared.freeze(screens), labels)["profiles"]["uniform"]
    assert p["plans"] == 735471 and p["all_failed_questions"] == 3**8
    assert p["failed"]["min"] == 8 and p["failed_questions"]["min"] == 3


@pytest.mark.parametrize("case", ["overlap", "missing", "oversize", "unknown", "grade", "duplicate"])
def test_reject_invalid_replays(case):
    screens = _inputs(2)
    labels = {n: {"passed": True} for n in screens}
    groups, plans = shared.freeze(screens)
    if case == "overlap":
        plans["uniform"] = ({next(iter(screens))}, set(screens))
    if case == "missing":
        plans["uniform"] = (set(), set())
    if case == "oversize":
        plans["uniform"] = (set(screens), set())
    if case == "unknown":
        plans["uniform"] = ({"not-a-run"}, set(screens))
    if case == "grade":
        labels.popitem()
    if case == "duplicate":
        groups = (groups[0],) * 2
    with pytest.raises(ValueError):
        shared.summarize(screens, (groups, plans), labels)
