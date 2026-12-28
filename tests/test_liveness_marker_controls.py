"""Three synchronized synthetic scrapes, with only the named observation changed."""

from dataclasses import replace

import pytest

from scripts.liveness_markers import Page, run
from scripts.liveness_windows import fixture

ORDINARY = "1700000000"
AUX = "1700000002"
WALL_MS = 1_700_000_300_000
ARMS = ("A", "B", "C")
ROUTES = ("cart", "redis")


def samples(*, slow_reference=False):
    reference = ([200] if slow_reference else [2]) + [2] * 5
    cart = fixture([200] * 4 + [2] * 2, reference=reference)
    redis = fixture([2] * 12, lane="redis", reference=[2] * 12)
    pages = []
    for index, (c, r) in enumerate(zip(cart, redis, strict=True)):
        at = index * 60_000
        pages.append(
            Page(
                cart=replace(c, at=at, epoch=ORDINARY),
                redis=replace(r, at=at, epoch=ORDINARY),
                wall_ms=WALL_MS + at,
                ordinary=ORDINARY,
                aux=AUX,
                aux_status="ok",
                issues=(),
            )
        )
    return tuple(pages)


def shift_ordinary(page):
    marker = "1699999997"
    return replace(
        page,
        cart=replace(page.cart, epoch=marker),
        redis=replace(page.redis, epoch=marker),
        ordinary=marker,
        issues=("since.started",),
    )


def check_stops(pages, expected):
    for arm in ARMS:
        for route in ROUTES:
            view = run(pages, arm, route)
            stop = expected.get(arm)
            assert view.stopped == stop, (arm, route, view)
            assert view.comparable is (stop is None)
            if stop is not None:
                assert view.reason
            windows = (
                [(6, 0, 0.012), (6, 4, 0.804)]
                if route == "cart"
                else [(12, 0, 0.024), (12, 0, 0.024)]
            )
            if stop is not None:
                windows = windows[: max(0, stop - 2)]
            assert len(view.windows) == len(windows)
            for actual, (n, slow, seconds) in zip(view.windows, windows, strict=True):
                assert actual[:2] == (n, slow)
                assert actual[2] == pytest.approx(seconds)


def test_stable_markers_need_not_be_equal_to_each_other():
    check_stops(samples(), {})


def test_ordinary_drift_survives_downstream_frame_identity_checks_in_b_and_c():
    a, b, c = samples()
    check_stops((a, shift_ordinary(b), shift_ordinary(c)), {"A": 2})


def test_reverse_drift_stops_b_at_last_page_and_preserves_first_window():
    a, b, c = samples()
    check_stops((a, b, replace(c, aux="1700000003")), {"B": 3})


def test_recovering_both_markers_does_not_reconnect_a_gap():
    a, b, c = samples()
    changed = replace(shift_ordinary(b), aux="1700000003")
    check_stops((a, changed, c), {"A": 2, "B": 2})


@pytest.mark.parametrize("status", ["absent", "duplicate", "invalid"])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_aux_failures_are_local_to_arm_b(index, status):
    pages = list(samples())
    pages[index] = replace(pages[index], aux=None, aux_status=status)
    check_stops(tuple(pages), {"B": index + 1})


@pytest.mark.parametrize(
    "issue", ["within.started", "before.redis.ready", "since.node.boot"]
)
def test_common_guard_survives_ordinary_filtering(issue):
    a, b, c = samples()
    bad = replace(shift_ordinary(b), issues=("since.started", issue))
    check_stops((a, bad, c), dict.fromkeys(ARMS, 2))


def test_target_replaced_on_last_scrape():
    a, b, c = samples()
    changed = replace(c, cart=replace(c.cart, uid="cart-2"), issues=("since.cart.uid",))
    check_stops((a, b, changed), dict.fromkeys(ARMS, 3))


@pytest.mark.parametrize("which", ["backwards", "stale", "wall", "skew"])
def test_reject_nonmonotone_or_diverging_clocks(which):
    a, b, c = samples()
    if which in {"backwards", "stale"}:
        at = b.cart.at - int(which == "backwards")
        c = replace(c, cart=replace(c.cart, at=at), redis=replace(c.redis, at=at))
    elif which == "wall":
        c = replace(c, wall_ms=b.wall_ms - 1)
    else:
        c = replace(c, wall_ms=c.wall_ms + 1001)
    check_stops((a, b, c), dict.fromkeys(ARMS, 3))


def test_exactly_one_second_of_clock_skew_is_allowed():
    a, b, c = samples()
    check_stops((a, b, replace(c, wall_ms=c.wall_ms + 1000)), {})


@pytest.mark.parametrize("defect", ["reset", "no_delta", "lost_failed", "lost_unknown"])
def test_broken_counters_only_stop_the_affected_route(defect):
    a, b, c = samples()
    if defect in {"reset", "no_delta"}:
        old = a if defect == "reset" else b
        c = replace(c, cart=replace(old.cart, at=c.cart.at))
    else:
        # An exported zero is distinguishable from a series never seen.
        result = defect.removeprefix("lost_")
        a = replace(a, cart=replace(a.cart, **{result: 0}))
        b = replace(b, cart=replace(b.cart, **{result: 0}))
    for arm in ARMS:
        affected = run((a, b, c), arm, "cart")
        assert affected.stopped == 3 and affected.reason
        assert not affected.comparable
        assert len(affected.windows) == 1
        assert affected.windows[0][:2] == (6, 0)
        unaffected = run((a, b, c), arm, "redis")
        assert unaffected.stopped is None and unaffected.comparable
        assert len(unaffected.windows) == 2


def test_slow_reference_remains_measurable_but_not_comparable():
    pages = samples(slow_reference=True)
    for arm in ARMS:
        cart = run(pages, arm, "cart")
        assert cart.stopped is None
        assert [w[:2] for w in cart.windows] == [(6, 1), (6, 4)]
        assert not cart.comparable
        assert run(pages, arm, "redis").comparable


def test_unobserved_restart_that_catches_up_is_indistinguishable():
    # Both witnesses start with a positive counter. Between the first two
    # scrapes a replacement worker can reset it and finish one extra probe.
    first, second, third = samples()

    def snapshot(frame, n, at):
        return replace(
            frame,
            at=at,
            count=n,
            success=n,
            inf=n,
            le=n,
            total=n * 0.002,
        )

    def history(restart):
        lanes = []
        for frame, n in [(first.cart, 6), (first.redis, 12)]:
            start = snapshot(frame, 1, first.cart.at)
            base, completed = (0, n) if restart else (start.count, n - 1)
            mid = snapshot(frame, base + completed, second.cart.at)
            end = snapshot(frame, mid.count + n, third.cart.at)
            lanes.append((start, mid, end))
        return tuple(
            replace(p, cart=c, redis=r)
            for p, c, r in zip((first, second, third), *lanes, strict=True)
        )

    uninterrupted, reset = history(False), history(True)
    assert uninterrupted == reset
    for arm in ARMS:
        for route in ROUTES:
            result = run(reset, arm, route)
            assert result.stopped is None and result.comparable
            n = 6 if route == "cart" else 12
            assert [w[:2] for w in result.windows] == [(n - 1, 0), (n, 0)]
