"""The comparison is paired by handoff, not by individual probe."""

import csv

import pytest

from scripts import cart_probe_review as review


def rows():
    with review.FILE.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_views():
    stats = review.totals(rows())
    for case, first, second in (("FL02-r2", 4, 6), ("FL03-r1", 5, 5)):
        assert stats[case, "first"]["potential"] == first
        assert stats[case, "second"]["potential"] == second
        pair = stats[case, "either"]
        assert pair["potential"] == pair["total"] == 6
        assert pair["unconditional"] == first
        assert pair["rule"] == pair["ready"] == pair["complete"] == 0


@pytest.mark.parametrize(
    "bad", ["G", "G0200", "Z0000", "-1001", "-0010", "11111", "N00001"]
)
def test_reject_score(bad):
    with pytest.raises(ValueError):
        review.parse(bad)


def test_requires_shared_boundary_and_unconditional():
    m = review.judge("G1011", "U1011")
    assert m["both_any"] and not m["potential"] and not m["deliver"]
    n = review.judge("D1111", "D1011")
    assert n["potential"] and not n["unconditional"] and not n["deliver"]
    assert review.judge("N1011", "N1011")["deliver"]


@pytest.mark.parametrize("key", ["blind", "case", "slot", "id", "hash", "b"])
def test_reject_edited_receipt_or_scores(key):
    data = rows()
    data[4][key] = "?"
    with pytest.raises(ValueError):
        review.totals(data)


def test_dropped_or_swapped_votes():
    data = rows()
    for bad in (data[:-1], data + data[:1], data[::-1]):
        with pytest.raises(ValueError):
            review.totals(bad)
