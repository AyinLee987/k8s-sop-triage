"""Check the breakpoint sweep against literal enumeration with one batch-wide clock."""

from dataclasses import replace

import pytest
from test_recommendation_pairs import BATCH, C, D, G, H, R, S

from experiments.business import recommendation_precision as precision


def shifted(cap, delta):
    def shift(s):
        return replace(
            s,
            start_us=s.start_us + delta,
            end_us=s.end_us + delta,
            marker_us=None if s.marker_us is None else s.marker_us + delta,
        )

    return replace(
        cap,
        handlers=tuple(map(shift, cap.handlers)),
        clients=tuple(map(shift, cap.clients)),
        truth=tuple(
            replace(r, catalog_enter=r.catalog_enter + delta, catalog_leave=r.catalog_leave + delta)
            for r in cap.truth
        ),
    )


@pytest.mark.parametrize("q", [1, 2, 3, 7, 13, 17, 101])
def test_integer_sweep_equals_enumerating_every_common_offset(q):
    # The second parent starts a single microsecond after the first client.
    edge = replace(BATCH, handlers=(H, replace(G, start_us=C.start_us + 1)))
    batch = (edge, shifted(edge, 1), shifted(edge, 7))
    fast = precision._sweep(batch, q)
    slow = [precision._batch(batch, q, i) for i in range(q)]
    assert sum(n for _, n in precision._phases(batch, q)) == q
    for field, counts in fast["counts"].items():
        values = [row[field] for row in slow]
        assert counts == {
            "min": min(values),
            "max": max(values),
            "offset_sum": sum(values),
            "mean": round(sum(values) / q, 4),
        }
    # Exactly one relative phase per period leaves this strict ordering visible.
    assert fast["counts"]["unique_assigned"]["offset_sum"] == 6
    if q > 7:
        assert fast["counts"]["unique_assigned"]["max"] == 2
    assert fast == precision._sweep(tuple(shifted(c, 809) for c in reversed(batch)), q)


def test_logged_and_received_endpoints_all_move_on_the_same_clock():
    tick = 15625
    for delta in (0, 1, 2345, tick - 1):
        projected = precision._quantize(BATCH, tick, delta)
        assert list(precision._times(projected)) == [
            t - (t % tick) for t in (t + delta for t in precision._times(BATCH))
        ]
        assert projected.handlers[0].span == H.span and projected.truth[0].client == C.span
        assert projected.clients[0].parent == C.parent
        assert precision._options(BATCH) <= precision._options(projected)


def test_coarse_clock_loses_uniqueness_without_changing_linked_zones():
    fine, ms, coarse = precision.compare([BATCH])
    assert [v["tick_us"] for v in (fine, ms, coarse)] == [1, 1000, 15625]
    assert fine["counts"]["unique_assigned"]["min"] == ms["counts"]["unique_assigned"]["min"] == 2
    assert coarse["counts"]["unique_assigned"]["min"] == 0
    assert coarse["counts"]["unique_assigned"]["max"] == 2
    assert coarse["counts"]["linked_zone_changed"]["max"] == 0


def test_keep_ties_and_changes_in_wait_classification_separate():
    # This pair is always time-ambiguous. The durations are near a gray-band edge.
    first = replace(C, end_us=C.start_us + 39999)
    second = replace(D, end_us=first.end_us)
    cap = replace(
        BATCH,
        handlers=(H, replace(G, start_us=0)),
        clients=(first, second),
        truth=(replace(R, catalog_leave=33000), S),
    )
    fine, ms, _ = precision.compare([cap])
    assert fine["counts"]["latest_tie"]["min"] == ms["counts"]["latest_tie"]["min"] == 2
    assert fine["counts"]["linked_gray"]["max"] == 0
    assert ms["counts"]["linked_gray"]["max"] == 1
    assert ms["counts"]["linked_zone_changed"]["min"] == 0
    assert ms["counts"]["linked_zone_changed"]["max"] == 1


@pytest.mark.parametrize(
    "damaged",
    [
        replace(BATCH, truth=(replace(R, catalog_enter=C.start_us - 1), S)),
        replace(BATCH, truth=(replace(R, catalog_enter=True), S)),
        replace(BATCH, clients=(replace(C, parent=None), D)),
        replace(
            BATCH,
            handlers=(H, replace(G, start_us=0)),
            clients=(replace(C, parent="g"), replace(D, parent="h")),
        ),
        replace(BATCH, clients=(replace(C, trace="other"), D)),
    ],
)
def test_rounding_cannot_rescue_original_damaged_or_crossed_receipts(damaged):
    with pytest.raises(ValueError):
        precision.compare([damaged])


def test_empty_batch_cannot_be_scored():
    with pytest.raises(ValueError):
        precision.compare([])
