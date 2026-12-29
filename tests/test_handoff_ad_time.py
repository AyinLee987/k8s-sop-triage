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


@pytest.mark.parametrize(
    "ns,n,earlier,found",
    [
        ("boutique", 1, True, True),
        ("other", 1, True, False),
        ("boutique", 2, True, False),
        ("boutique", 1, False, False),
    ],
)
def test_implicit_container_requires_earlier_unique_server(
    monkeypatch, ns, n, earlier, found
):
    name = "recommendationservice-test"
    raw = m.h.encode(
        {
            "kind": "Pod",
            "metadata": {"name": name, "namespace": ns},
            "spec": {"containers": [{"name": "server"}] * n},
        }
    )

    def event(cmd, data):
        return {
            "args": {"command": cmd},
            "data": data,
            "sha": m.live.r.live.checksum(data),
        }

    events = [event("pods", raw), event("logs " + name, "data")]
    monkeypatch.setattr(
        m.live.r, "read_numbered", lambda _: events if earlier else events[::-1]
    )
    assert ("rec" in m.source(m.DOC.parent)) == found


def test_interleaved_stack_lines_do_not_count_users():
    at = "2026-12-30T00:00:00Z"
    start = m.front.timestamp_ns(at)
    rows = ["Traceback (most recent call last):"] * 2 + [
        "product_catalog_stub.ListProducts(thing)",
        "status = StatusCode.UNAVAILABLE",
    ]
    raw = "\n".join(at + " " + s for s in rows)
    assert m.catalog_errors(raw, start + 1) == {
        "tracebacks": 2,
        "list_products": 1,
        "unavailable": 1,
        "first_ns": -1,
        "last_ns": -1,
    }
    with pytest.raises(ValueError):
        m.catalog_errors(raw, start)


def test_second_case_does_not_prove_an_ad_cause():
    result = m.check_timeout()
    assert result["same_views"] == 3 and result["excluded_fast"] == 1
    assert (
        result["strict"]["controls"] == 0
        and result["strict"]["targets"][0]["adjusted"] is None
    )
    for kind in ("wide", "time_only"):
        assert result[kind]["controls"] == 151
        (target,) = result[kind]["targets"]
        assert not target["adjusted"]["below_excess"]
        assert not any(x["below_excess"] for x in target["sensitivity"].values())
    assert result["wide"]["targets"][0]["adjusted"]["ceiling_ns"] == 300131420
