"""Synthetic comparisons only. No report or judge artifacts are read."""

from itertools import product

import pytest

from scripts.fv_handoff_stats import compare


def rows(case, author, **arms):
    return [
        {
            "case": case,
            "author": author,
            "arm": arm,
            "actor_rep": actor,
            "judge_rep": judge,
            "version": version,
            "passed": passed,
            "ignored": True,
        }
        for arm, drafts in arms.items()
        for actor, (version, *grades) in enumerate(drafts, 1)
        for judge, passed in enumerate(grades, 1)
    ]


GOOD = ("pass", True, True)
BAD = ("fail", False, False)
SPLIT = ("split", True, False)
INVALID = ("invalid", None, False)


def test_four_ordered_pairings_and_per_incident_counts():
    data = rows("A", "sol", path=[GOOD, BAD], scope=[BAD, GOOD])
    data += rows("A", "astra", path=[SPLIT, GOOD], scope=[GOOD, GOOD])
    data += rows("B", "sol", path=[INVALID, GOOD], scope=[BAD, BAD])
    results = compare(reversed(data))
    assert results == compare(data)
    assert [(r["actor_rep"], r["judge_rep"]) for r in results] == list(
        product((1, 2), repeat=2)
    )
    assert results[0]["by_case"] == {
        "A": {"n": 2, "win": 1, "loss": 0, "tie": 1, "missing": 0, "low": 0, "high": 1},
        "B": {"n": 1, "win": 0, "loss": 0, "tie": 0, "missing": 1, "low": 0, "high": 1},
    }
    assert [
        (r["win"], r["loss"], r["tie"], r["missing"], r["low"], r["high"])
        for r in results
    ] == [
        (1, 0, 1, 1, 0, 2),
        (1, 1, 1, 0, 0, 2),
        (1, 1, 1, 0, 0, 0),
        (1, 1, 1, 0, 0, 0),
    ]
    assert all(r["n"] == 3 for r in results)


def test_disputed_same_version_cancels_across_authors_and_arms():
    data = rows("A", "sol", base=[INVALID, SPLIT], rule=[BAD, GOOD])
    data += rows("A", "astra", base=[GOOD, BAD], rule=[INVALID, SPLIT])
    stats = compare(data, "base", "rule")
    assert stats[0]["missing"] == 2
    assert [(r["low"], r["high"]) for r in stats] == [(1, 1)] * 2 + [(-1, -1)] * 2


def test_same_version_across_incidents_is_not_shared():
    data = rows("A", "sol", path=[SPLIT] * 2, scope=[GOOD] * 2)
    data += rows("B", "sol", path=[GOOD] * 2, scope=[SPLIT] * 2)
    assert all((r["low"], r["high"]) == (-1, 1) for r in compare(data))
    # Different incidents may also score the same text differently.
    data += rows("C", "sol", path=[("split", True, True)] * 2, scope=[BAD] * 2)
    assert all((r["low"], r["high"]) == (0, 2) for r in compare(data))


def test_shared_unknown_weights_match_joint_assignments():
    data = rows("A", "one", path=[SPLIT] * 2, original=[INVALID] * 2)
    data += rows("A", "two", path=[SPLIT] * 2, original=[BAD] * 2)
    data += rows("A", "three", path=[GOOD] * 2, original=[GOOD] * 2)
    gains = [2 * x - y for x, y in product((0, 1), repeat=2)]
    for r in compare(data, control="original"):
        assert (r["low"], r["high"]) == (min(gains), max(gains))


@pytest.mark.parametrize(
    "change",
    [
        {"judge_rep": True},
        {"actor_rep": 3},
        {"passed": 1},
        {"version": ""},
        {"version": "different"},
        {"arm": "other"},
        {"author": "unpaired"},
    ],
)
def test_invalid_or_inconsistent_rows(change):
    data = rows("A", "sol", path=[GOOD, BAD], scope=[BAD, GOOD])
    data[0].update(change)
    with pytest.raises(ValueError):
        compare(data)


def test_reject_missing_duplicate_or_contradictory_versions():
    data = rows("A", "sol", path=[GOOD, GOOD], scope=[GOOD, GOOD])
    for broken in (
        [],
        [{}],
        data[:-1],
        data[:4],
        data + [data[0]],
        data[:-1] + [data[1]],
    ):
        with pytest.raises(ValueError):
            compare(broken)
    for bad_score in (False, None):
        with pytest.raises(ValueError, match="contradictory"):
            compare([dict(data[0], passed=bad_score), *data[1:]])
