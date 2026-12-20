from dataclasses import replace
from itertools import product

import pytest

from experiments.business import checkout_components as lab


def rows(forward):
    return [lab.expected(n, i, forward) for n in lab.CARTS for i in range(len(lab.plan()))]


def trial(n, i, forward=True):
    return lab.view(lab.expected(n, i, forward))


def test_score_all_ties_and_controls():
    for f in (True, False):
        result = lab.summarize(rows(f), f)
        assert (result["scored"], result["orders"], result["calls"]) == (24, 26, 286)
        assert result["linked_to_paid"] == (208 if f else 130)
        scores = result["methods"]
        assert [scores[k]["exact"] for k in ("longest", "total", "change", "bounded")] == (
            [14, 13, 20, 24] if f else [9, 8, 14, 14]
        )
        assert scores["bounded"]["unknown"] == (0 if f else 10)
        assert scores["bounded"]["wrong"] == 0
        assert lab.compare(trial(3, 0, f), trial(3, 9, f))["bounded"] == ("Charge", "GetProduct")


def test_normal_service_time_and_repeated_waits_are_different():
    a = lab.compare(trial(3, 0), trial(3, 4))
    assert a["longest"] == ("Charge",) and a["bounded"] == ("GetProduct",)
    b = lab.compare(trial(3, 0), trial(3, 5))
    assert b["total"] == ("GetProduct",) and b["bounded"] == ("Charge",)


def test_hidden_conversions_and_an_equal_interceptor_wait_are_indistinguishable():
    for n in lab.CARTS:
        for i, j in ((8, 10), (11, 12)):
            assert trial(n, i, False) == trial(n, j, False)
            assert lab.compare(trial(n, 0, False), trial(n, i, False))["bounded"] is None
            assert lab.compare(trial(n, 0), trial(n, i))["bounded"] == ("Convert",)
            assert lab.compare(trial(n, 0), trial(n, j))["bounded"] == (lab.OUTSIDE,)


def test_entire_line_missing_without_changing_independent_count():
    # Lose the final item lookup and its conversion.
    source = trial(3, 3)
    missing = replace(source, calls=source.calls[:5] + source.calls[7:])
    assert lab.compare(trial(3, 0), missing)["bounded"] is None
    assert lab.loss_grid(rows(True)) == {"exact": 3364, "unknown": 9692}


def test_no_single_consistent_outcome_is_missed_in_the_aggregate_model():
    # With two known deltas and two unknown bins, enumerate all ways
    # the latter could share the entire nonnegative remainder.
    for a, b, gap in product(range(5), repeat=3):
        answers = set()
        for x in range(gap + 1):
            values = [a, b, x, gap - x]
            answers.add(tuple(k for k, v in zip("abcd", values, strict=True) if v == max(values) and v))
        expect = next(iter(answers)) if len(answers) == 1 else None
        assert lab._bound({"a": a, "b": b}, gap, False) == expect
    assert lab._bound({"a": -1}, 1, False) is None
    assert lab._bound({"a": 1}, -1, True) is None


def test_why_the_monotonicity_assumption_is_necessary():
    # Two unobserved components change by +80 and -50. The visible +40
    # exceeds the residual +30, but the invisible +80 actually leads.
    assert lab._bound({"a": 40}, 30, False) == ("a",)
    assert lab._leaders({"a": 40, "b": 80, "c": -50}) == ("b",)


@pytest.mark.parametrize(
    "calls",
    [
        (("Charge", 1, 2), ("GetCart", 2, 3)),
        (("Charge", 1, 2), ("Charge", 2, 3)),
        (("GetCart", 1, 2), ("Charge", 1, 3)),
        (("GetCart", True, 4),),
        (("GetCart", 1, 999),),
        (("ShipOrder", 0, 1),),
    ],
)
def test_reject_incompatible_slices(calls):
    a = trial(1, 0)
    with pytest.raises(ValueError):
        lab.compare(a, replace(a, calls=calls))


def test_no_mixed_references_or_plans():
    with pytest.raises(ValueError):
        lab.compare(trial(1, 0), trial(3, 2))
    for f in (True, False):
        clean = rows(f)
        for i in range(len(clean)):
            r = clean[i]
            for call in r["calls"]:
                call[2] = not call[2]
                with pytest.raises(ValueError):
                    lab.summarize(clean, f)
                call[2] = not call[2]
        clean[3], clean[4] = clean[4], clean[3]
        with pytest.raises(ValueError):
            lab.summarize(clean, f)
