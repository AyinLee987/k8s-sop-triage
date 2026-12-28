import json

import pytest

from scripts import add_request_review as review


def test_landing_between_orders_is_not_during_checkout():
    ticks = [0, 10, 11, 80, 90, 91]
    labels = [0, 1, 2, 0, 1, 2]
    assert review.locate(ticks, labels, [11, 29, 51, 79]) == (4, 0)
    assert review.locate(ticks, labels, [-1, 0, 10, 80, 90, 91]) == (4, 4)


def test_uncertain_pairing_does_not_assign_completion():
    assert review.locate([0, 5, 10, 15], [0, 0, 1, 1], [7]) == (1, None)


@pytest.mark.parametrize(
    ("ticks", "labels"),
    [
        ([], []),
        ([5, 10], [1, 0]),
        ([0, 0], [0, 1]),
        ([0, 1], [2, 2]),
        ([0, 1], [0, 1, 2]),
        ([0, 1], [0, 0]),
        ([False, 4], [0, 1]),
    ],
)
def test_bad_page(ticks, labels):
    with pytest.raises(ValueError):
        review.locate(ticks, labels, [2])


def test_measures_and_scopes_are_separate():
    rows = json.loads(review.LEDGER.read_text(encoding="utf-8"))
    assert sum(bool(r["slow"] + r["fast"]) for r in rows) == 22
    assert [sum(r[k] for r in rows) for k in ("fast", "slow", "matched")] == [
        120,
        148,
        19,
    ]
    results = review.summarize(rows)
    assert results["catalog"]["checks"] == 11 and results["catalog"]["matches"] == 6
    assert results["two"]["checks"] == 22 and results["two"]["matches"] == 9
    assert results["two"]["redis"] == 2 and results["two"]["frontend"] == 3
    assert results["gated"]["runs"] == ["FL04-r3"]
    (anchor,) = (r for r in rows if r["gate"])
    assert (anchor["gate"]["near"], anchor["gate"]["inside"]) == (9, 0)


@pytest.mark.parametrize(
    ("key", "val"),
    [
        ("source_turn", 9),
        ("field", 4),
        ("inside", 10),
        ("near", 10),
        ("inside", False),
        ("pairs", 1),
        ("group", []),
        ("review", []),
    ],
)
def test_reject_drift(key, val):
    rows = json.loads(review.LEDGER.read_text(encoding="utf-8"))
    (anchor,) = (r for r in rows if r["gate"])
    anchor["gate"][key] = val
    with pytest.raises(ValueError):
        review.summarize(rows)


def test_unmatched_must_be_separate_from_no_activity():
    rows = json.loads(review.LEDGER.read_text(encoding="utf-8"))
    (anchor,) = (r for r in rows if r["gate"])
    anchor["image_turn"] = None
    with pytest.raises(ValueError):
        review.summarize(rows)
    anchor["matched"] = 0
    anchor["gate"].update(near=0, inside=0)
    results = review.summarize(rows)
    assert not results["gated"]["runs"]
    assert results["two"]["checks"] == 22
