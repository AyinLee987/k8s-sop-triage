"""Synthetic clock and identity controls for the FV08 ad-time upper bound."""

from itertools import product

import pytest

from scripts import handoff_ad_time as m


def test_ids_are_excluded_not_requested():
    page = m.Page("p", 0, 190 * m.MS, 191 * m.MS, 191)
    rec = [(50 * m.MS, ("p",)), (188 * m.MS, ("q",))]
    assert m.bound(page, rec, [(0, 0)], exclude=False)["possible"] == 2
    b = m.bound(page, rec, [(0, 0)])
    assert b == {"possible": 1, "ceiling_ns": 2 * m.MS, "below_excess": True}
    assert m.bound(page, rec, [(-9 * m.MS, 0)])["below_excess"] is False
    assert m.bound(page, rec[:1], [(0, 0)]) is None
    assert m.bound(page, rec, []) is None


def test_unidentifiable_and_no_constant_offset():
    a = m.Page("p", 0, 10, 11, 0)
    b = m.Page("q", 30, 40, 41, 0)
    assert m.calibration([a, b], [(20, ())]) == []
    assert m.calibration([], [(20, ())]) is None
    with pytest.raises(ValueError):
        m.calibration([m.Page("p", 0, 1, 2, 185)], [])


def test_all_integer_offsets_match_brute_force():
    controls = [m.Page("a", -4, 1, 1, 0), m.Page("b", -2, 0, 2, 0)]
    target = m.Page("c", -5, 3, 4, 191)
    for us in product([(), ("a",), ("b",), ("c",)], repeat=3):
        rec = list(zip([-5, 0, 4], us, strict=True))

        def ok(p, d, t, ids):
            return p.product not in ids and p.enter <= t + d <= p.ad

        feasible = [
            d
            for d in range(-14, 15)
            if all(any(ok(p, d, t, ids) for t, ids in rec) for p in controls)
        ]
        shifts = m.calibration(controls, rec)
        assert feasible == [d for a, b in shifts for d in range(a, b + 1)]
        gaps = [
            target.ad - t - d
            for t, ids in rec
            for d in feasible
            if ok(target, d, t, ids)
        ]
        out = m.bound(target, rec, shifts)
        if gaps:
            assert out["ceiling_ns"] == max(gaps)
        else:
            assert out is None


def test_an_early_rec_line_that_could_belong_to_a_different_page_is_not_pruned_by_proximity():
    target = m.Page("p", 0, 189 * m.MS, 190 * m.MS, 190)
    obs = [(m.MS, ("q",)), (188 * m.MS, ("r",))]
    out = m.analyze([target], obs)
    assert out["shift_ranges_ns"] is None and out["targets"][0]["adjusted"] is None
    assert out["targets"][0]["sensitivity"]["0"]["ceiling_ns"] == 188 * m.MS


def test_public_sensitivity_keeps_the_negative_result():
    from scripts import handoff_ad_plot as plot

    out = m.check()
    assert plot.chart(out) == plot.FILE.read_text(encoding="utf8")
    assert out["product_with_ad_error"] == out["controls"] + len(out["targets"]) == 224
    (target,) = out["targets"]
    assert target["temporal"]["possible"] == 2
    assert target["adjusted"]["possible"] == 1
    assert target["adjusted"]["ceiling_ns"] == 5253846
    assert target["sensitivity"]["5"]["below_excess"]
    assert not target["sensitivity"]["10"]["below_excess"]
