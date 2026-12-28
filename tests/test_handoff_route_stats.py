"""Synthetic routing comparisons with multiple authors and ambiguous references."""

import pytest

from scripts.handoff_route_stats import compare


def item(number, reference, split, standard, *, case="A", author="one"):
    return [
        {
            "case": case,
            "author": author,
            "item": number,
            "arm": arm,
            "rep": rep,
            "reference": reference,
            "decision": decision,
            "unused": 42,
        }
        for arm, pair in (("split", split), ("standard", standard))
        for rep, decision in enumerate(pair, start=1)
    ]


K = ("keep", "keep")
W = ("wait", "wait")
H = ("history", "history")
U = ("human", "human")


def test_counts_are_by_whole_draft_and_repetitions_stay_separate():
    rows = item(2, "keep", K, W)
    rows += item(4, "history", ("history", None), H)
    rows += item(2, "human", (None, "human"), U, author="two")
    rows += item(2, None, W, K, case="B")
    rows += item(3, "keep", K, K, case="B")
    first, second = compare(reversed(rows))
    assert [first, second] == compare(rows)
    assert first == {
        "rep": 1,
        "n": 3,
        "uncertain": 1,
        "win": 1,
        "loss": 1,
        "tie": 0,
        "low": -1,
        "high": 1,
        "by_case": {
            "A": {
                "n": 2,
                "uncertain": 0,
                "win": 1,
                "loss": 1,
                "tie": 0,
                "low": 0,
                "high": 0,
            },
            "B": {
                "n": 1,
                "uncertain": 1,
                "win": 0,
                "loss": 0,
                "tie": 0,
                "low": -1,
                "high": 1,
            },
        },
    }
    assert second["rep"] == 2
    assert second["tie"] == 2  # Both fail on one draft. Both pass on the other.
    assert second["win"] == second["loss"] == 0
    assert second["by_case"]["B"] == first["by_case"]["B"]


@pytest.mark.parametrize(
    ("t", "c", "bounds"),
    [
        (K, K, (0, 0)),  # Same unknown reference must give the same grade.
        (W, H, (-1, 1)),
        ((None, None), U, (-1, 0)),
        (U, (None, None), (0, 1)),
        ((None, None), (None, None), (0, 0)),
    ],
)
def test_shared_unknown_and_invalid_decisions(t, c, bounds):
    for result in compare(item(8, None, t, c)):
        assert (result["low"], result["high"]) == bounds
        assert result["n"] == result["uncertain"] == 1
        assert result["win"] == result["loss"] == result["tie"] == 0


def test_three_items_cannot_collect_partial_credit():
    rows = item(2, "keep", H, K) + item(3, None, W, U) + item(4, None, K, H)
    for r in compare(rows):
        assert (r["low"], r["high"]) == (-1, 0)
    for r in compare(rows, "standard", "split"):
        assert (r["low"], r["high"]) == (0, 1)


def test_compare_other_pair_with_extra_arms():
    rows = item(5, "wait", K, W)
    rows += [dict(row, arm="wait", decision="wait") for row in rows[:2]]
    rows += [dict(row, arm="human", decision="human") for row in rows[:2]]
    for r in compare(rows, treatment="wait", control="human"):
        assert r["low"] == r["high"] == r["win"] == 1


def test_pairing_checks_original_item_ids_and_both_repetitions():
    rows = item(2, "keep", K, W)
    mismatched = [dict(r, item=4) if r["rep"] == 2 else r for r in rows]
    wrong_author = [dict(r, author="two") if r["arm"] == "split" else r for r in rows]
    for broken in ([], rows[:3], rows + rows[:1], mismatched, wrong_author, [{}]):
        with pytest.raises(ValueError):
            compare(broken)
    with pytest.raises(ValueError):
        compare([r for n in range(1, 5) for r in item(n, None, K, W)])


@pytest.mark.parametrize(
    "patch",
    [
        {"reference": "keep"},
        {"reference": "other"},
        {"decision": False},
        {"rep": True},
        {"rep": 3},
        {"item": False},
        {"item": 0},
        {"case": ""},
        {"author": None},
    ],
)
def test_reject_bad_cells_and_changing_uncertainty(patch):
    rows = item(2, None, K, W)
    rows[-1].update(patch)
    with pytest.raises(ValueError):
        compare(rows)
