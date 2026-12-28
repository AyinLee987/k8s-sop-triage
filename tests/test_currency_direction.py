from dataclasses import replace

import pytest

from experiments.business import currency_direction as d

CLOCK = d.Clock()
EXACT = d.Clock(error=0, ppm=0)


def flow(up=0, down=0, *, k="AX", start=1_000_000, shift=0, middle=10_000, stream=3):
    return d.Flow(
        ("near", "far"),
        k,
        stream,
        start,
        start + up + middle + down,
        start + up + shift,
        start + up + middle + shift,
    )


@pytest.fixture(scope="module")
def stats():
    return d.summary(d.lab.load())


@pytest.mark.parametrize("edge", d.lab.X)
def test_original_directions_by_policy(stats, edge):
    main = stats["main"][edge]["scores"]
    assert [main[p]["correct"] for p in d.POLICIES] == [0, 0, 24, 24, 18, 2, 24]
    assert all(
        r["slow"] == 24
        and r["n"] == 66
        and r["wrong"] == r["extra"] == r["unknown_other"] == 0
        for r in main.values()
    )
    independent = stats["independent"][edge]["scores"]
    assert (
        independent["ready"]["correct"] == 0
        and independent["previous"]["correct"] == 18
    )
    assert stats["long_ttl"][edge]["scores"]["calibration"]["correct"] == 24
    assert stats["wide_error"][edge]["scores"]["all"]["correct"] == 0


@pytest.mark.parametrize("shift", [0, 115_319_000, -812_212])
@pytest.mark.parametrize(
    ("up", "down", "truth"),
    [
        (160_000, 0, "request"),
        (0, 160_000, "response"),
        (160_000, 160_000, "both"),
        (0, 0, "neither"),
    ],
)
def test_anchor_and_common_delay(shift, up, down, truth):
    a = flow(up, down, shift=shift)
    quick = flow(1000, 3000, k="AY", shift=shift)
    same = flow(up, down, k="BX", shift=shift)
    assert d.direction(d.estimate(a, [quick], CLOCK)) == truth
    assert d.direction(d.estimate(a, [same], CLOCK)) == (
        "neither" if truth == "neither" else "unknown"
    )
    assert d.direction(d.estimate(a, [], CLOCK, fixed=shift)) == truth


def test_wrong_clock_or_reused_identity_refused():
    a = flow(160_000)
    b = flow(k="AY")
    assert d.estimate(a, [replace(b, domain=("near", "other"))], CLOCK) is None
    assert d.estimate(a, [a], CLOCK) is None
    assert d.estimate(a, [replace(b, f_send=b.f_send + 999_000)], CLOCK) is None
    assert d.estimate(a, [flow(k="AY", shift=700_000)], CLOCK) is None


def test_expiry_and_speed_bound_can_only_lose_certainty():
    a = flow(160_000)
    b = flow(k="AY", start=0)
    bounds = d.estimate(a, [b], CLOCK)
    assert d.direction(bounds) == "request"
    for clock in [replace(CLOCK, ttl=500_000), replace(CLOCK, ppm=100_000)]:
        broad = d.estimate(a, [b], clock)
        assert d.direction(broad) == d.UNKNOWN
        assert all(
            x <= lo <= hi <= y for (x, y), (lo, hi) in zip(broad, bounds, strict=True)
        )


def test_silent_clock_jump_can_reverse_the_conclusion_despite_feasible_bounds():
    # An undeclared change cancels one side's delay and adds it to the other.
    a = flow(160_000, shift=-160_000)
    b = flow(k="AY", start=0)
    assert d.direction(d.estimate(a, [b], CLOCK)) == "response"
    assert d.direction(d.estimate(a, [], CLOCK, fixed=-160_000)) == "request"


def test_future_reference_not_used_until_complete():
    a = flow(160_000)
    slow = flow(160_000, k="BX")
    future = flow(k="AY", middle=310_000)
    prev = flow(160_000, start=200_000, stream=1)
    t, w = d.policies(
        {"AX": a, "BX": slow, "AY": future}, {"AX": prev}, {"AX": prev}, "AX", CLOCK, 0
    )
    assert t["ready"] == d.UNKNOWN and t["all"] == "request"
    assert w == 140_000
    with pytest.raises(ValueError):
        d.policies({"AX": a}, {"AX": a}, {"AX": prev}, "AX", CLOCK, 0)


def test_input_guards():
    with pytest.raises(ValueError):
        d.Clock(ppm=-1)
    with pytest.raises(ValueError):
        flow(stream=2)
    with pytest.raises(ValueError):
        replace(flow(), n_recv=-1)
    assert d.direction(((0, 40000), (100000, 100000))) == "response"
    assert d.direction(((0, 40001), (100000, 100000))) == "unknown"


def test_another_connection_is_not_a_valid_previous_observation():
    a = flow(160_000)
    b = flow(160_000, start=200_000, k="BX", stream=1)
    with pytest.raises(ValueError):
        d.policies({"AX": a}, {"AX": b}, {"AX": b}, "AX", CLOCK, 0)


def test_near_tie_under_clock_uncertainty_is_not_a_ready_peer():
    a = flow(160_000)
    peer = flow(k="AY", middle=169_000)
    prev = flow(160_000, start=200_000, stream=1)
    t, _ = d.policies({"AX": a, "AY": peer}, {"AX": prev}, {"AX": prev}, "AX", CLOCK, 0)
    assert t["all"] == "request" and t["ready"] == d.UNKNOWN
