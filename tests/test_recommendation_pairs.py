"""The scoring oracle cannot supply a missing parent or break a timestamp tie."""

from dataclasses import replace
from itertools import permutations

import pytest

from experiments.business import recommendation_loopback as wire
from experiments.business import recommendation_pairs as pairs
from experiments.business.recommendation_intervals import CHILD, PARENT, Span

H = Span("worker", "t", "h", None, PARENT, 0, 250_003, 250_000)
G = replace(H, span="g", start_us=5_000)
C = Span("worker", "t", "c", "h", CHILD, 1000, 240_000)
D = Span("worker", "t", "d", "g", CHILD, 5200, 5450)
R = pairs.Receipt("h", "c", (True, False), 1400, 239500)
S = pairs.Receipt("g", "d", (False, True), 5300, 5400)
BATCH = pairs.Capture((H, G), (C, D), (R, S))


def test_latest_reuses_one_call_and_mislocalizes_while_global_assignment_is_unique():
    # D starts before H, so only G can own it, but C finishes later and fits both.
    batch = pairs.Capture(
        (replace(H, start_us=5500), G), (replace(C, start_us=6000), D), (replace(R, catalog_enter=6500), S)
    )
    result = pairs.summarize([batch])
    assert result["unique_pairs"] == result["overlapping_pairs"] == 1
    row = result["all"]["latest"]
    assert row["correct_both"] == row["wrong_pair"] == row["wrong_zone"] == row["duplicate_pairs"] == 1
    for name in ("unique", "parent"):
        assert result["all"][name]["correct_both"] == 2
    assert result["after_log_us"] == [3, 3]
    for a in permutations(batch.handlers):
        for b in permutations(batch.clients):
            assert pairs.summarize([pairs.Capture(a, b, batch.truth[::-1])]) == result


def test_ambiguous_timing_and_distinct_receipts():
    batch = replace(BATCH, handlers=(H, replace(G, start_us=0)))
    result = pairs.summarize([batch])
    assert result["ambiguous_pairs"] == 1
    assert result["ambiguous_only"] == result["all"]
    assert result["all"]["unique"]["unassigned"] == 2
    assert result["all"]["parent"]["correct_both"] == 2
    # Scramble only the reconstructed parent fields. Both timing
    # methods must be invariant. The independent receipt catches both swaps.
    switched = replace(batch, clients=(replace(C, parent="g"), replace(D, parent="h")))
    new = pairs.summarize([switched])
    assert new["all"]["parent"]["wrong_pair"] == 2
    for method in ("unique", "latest"):
        assert new["all"][method] == result["all"][method]


def test_no_breaking_ties_or_copying_unavailable_correlation():
    q = replace(G, start_us=0)
    a = replace(C, parent=None)
    b = replace(D, end_us=a.end_us, parent=None)
    data = pairs.summarize([pairs.Capture((H, q), (a, b), (R, S))])
    for method in data["all"].values():
        assert method["unassigned"] == 2
        assert method["duplicate_pairs"] == method["correct_zone"] == 0


def test_an_accidentally_right_zone_does_not_count_as_verified():
    b = replace(D, end_us=239000)
    r = pairs.summarize(
        [pairs.Capture((H, replace(G, start_us=0)), (C, b), (R, replace(S, injected=(True, False))))]
    )
    latest = r["all"]["latest"]
    assert latest["correct_zone"] == 2 and latest["correct_both"] == latest["wrong_pair"] == 1


@pytest.mark.parametrize("us,band", [(0, False), (39999, False), (40000, None), (79999, None), (80000, True)])
def test_gray_band(us, band):
    assert pairs._long(us) is band


def test_keep_gray_observations():
    row = pairs.summarize([replace(BATCH, clients=(C, replace(D, end_us=75200)))])
    for method in ("parent", "unique"):
        assert row["all"][method]["gray"] == 1
        assert row["all"][method]["correct_both"] == 1


@pytest.mark.parametrize(
    "damaged",
    [
        replace(BATCH, handlers=(H, H)),
        replace(BATCH, clients=(D,)),
        replace(BATCH, clients=(D, D)),
        replace(BATCH, clients=(replace(C, success=False), D)),
        replace(BATCH, handlers=(H, replace(G, method=CHILD))),
        replace(BATCH, clients=(replace(C, process="remote"), D)),
        replace(BATCH, clients=(replace(C, start_us=-1), D)),
        replace(BATCH, clients=(replace(C, end_us=True), D)),
        replace(BATCH, handlers=(replace(H, marker_us=H.end_us + 1), G)),
        replace(BATCH, truth=(R, R)),
        replace(BATCH, truth=(R,)),
        replace(BATCH, truth=(R, replace(S, client="c"))),
        replace(BATCH, truth=(R, replace(S, catalog_leave=5999))),
        replace(BATCH, truth=(R, replace(S, catalog_enter=5000))),
        replace(BATCH, truth=(R, replace(S, injected=(True, 1)))),
        replace(BATCH, clients=(C, replace(D, start_us=250_050, end_us=250_100))),
    ],
)
def test_invalid_measurements_cannot_improve_the_denominator(damaged):
    with pytest.raises(ValueError):
        pairs.summarize([BATCH, damaged])


def test_schedule_and_partial_capture():
    plan = wire._schedule()
    assert len(plan) == 12 and set(plan) == set(permutations(wire._WAITS_MS, 2))
    pair = wire._Pair(plan[0])
    with pytest.raises(ValueError, match="missing"):
        pair.capture()
    t, u = pair.tickets
    pair.entered = [(t, H.span), (u, G.span)]
    pair.handlers = list(BATCH.handlers)
    pair.clients = list(BATCH.clients)
    pair.received = [(t, C.span, 1200, 220000), (t, D.span, 5300, 5400)]
    with pytest.raises(ValueError, match="tickets"):
        pair.capture()
