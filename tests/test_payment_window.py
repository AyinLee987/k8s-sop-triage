"""Integer clock offsets verified by enumerating both independent rounding remainders."""

from itertools import combinations_with_replacement, product

import pytest

from triage import payment_window

MS = 1_000_000
BASE = 1_700_000_000 * 10**9
ZERO = (0, 0, 0, 0)


def possible(row, limit):
    start, invoked, processed, paid = row
    # Every original time is in [0, 10]. Even with a remainder of four,
    # shifting outside this range of offsets cannot place an event inside.
    allowed = set()
    for d in range(-15, 12):
        for u, v in product(range(5), repeat=2):
            i, p = invoked + d + u, processed + d + v
            if start <= i <= p <= paid and (limit is None or paid - i <= limit):
                allowed.add(d)
                break
    return allowed


def check(rows, limit, expected):
    actual = payment_window.offsets(rows, limit=limit)
    if not expected:
        assert actual is None, (rows, limit)
        return
    assert actual == (min(expected), max(expected)), (rows, limit)
    assert all(type(d) is int for d in actual)
    assert set(range(actual[0], actual[1] + 1)) == expected


@pytest.mark.parametrize("limit", [None, 0, 1, 4, 5, 6, 10])
def test_all_small_windows_and_shared_observation_pairs(monkeypatch, limit):
    monkeypatch.setattr(payment_window, "TICK", 5)
    nearby = (0, 1, 5, 6, 10)
    candidates = {}
    for start, paid in combinations_with_replacement(range(11), 2):
        for i, p in combinations_with_replacement((0, 5, 10), 2):
            row = start, i, p, paid
            feasible = possible(row, limit)
            check([row], limit, feasible)
            if start in nearby and paid in nearby:
                candidates[row] = feasible
    # Each row has private remainders but the two rows must agree on d.
    for a, b in combinations_with_replacement(candidates, 2):
        check([a, b], limit, candidates[a] & candidates[b])


def test_max_gap_range_over_all_joint_timings_for_small_pairs(monkeypatch):
    monkeypatch.setattr(payment_window, "TICK", 3)
    windows = combinations_with_replacement((0, 1, 3, 4, 6), 2)
    ticks = combinations_with_replacement((0, 3, 6), 2)
    cases = {}
    for (start, paid), (i, p) in product(windows, ticks):
        gaps = {}
        for d, u, v in product(range(-8, 7), range(3), range(3)):
            x, y = i + d + u, p + d + v
            if start <= x <= y <= paid:
                gaps.setdefault(d, set()).add((paid - x, paid - y))
        cases[start, i, p, paid] = gaps

    for a, b in combinations_with_replacement(cases, 2):
        for skew in (None, 0, 1, 3):
            # Take the larger gap in each realization before finding the extrema.
            maxima = {
                (max(i, j), max(p, q))
                for d in cases[a].keys() & cases[b].keys()
                if skew is None or abs(d) <= skew
                for (i, p), (j, q) in product(cases[a][d], cases[b][d])
            }
            expected = None
            if maxima:
                expected = {k: (min(v), max(v)) for k, v in zip(("invoked", "processed"), zip(*maxima))}
            assert payment_window.max_gap_range([a, b], skew=skew) == expected, (a, b, skew)


@pytest.mark.parametrize("delta", [-3 * MS, 0, 3 * MS])
def test_adjacent_milliseconds_can_be_one_nanosecond_apart(delta):
    # Only u=999999 and v=0 can fit. The payment log can lead or lag.
    row = (BASE + MS - 1, BASE - delta, BASE + MS - delta, BASE + MS)
    assert payment_window.offsets([row]) == (delta, delta)
    assert payment_window.offsets([row], limit=1) == (delta, delta)
    assert payment_window.offsets([row], limit=0) is None


def test_equal_events_and_single_shared_endpoint():
    a = (BASE, BASE, BASE, BASE)
    b = (BASE + MS - 1, BASE, BASE, BASE + MS - 1)
    c = (BASE + MS, BASE, BASE, BASE + MS)
    assert payment_window.offsets([a], limit=0) == (1 - MS, 0)
    assert payment_window.offsets([b, a, b], limit=0) == (0, 0)
    assert payment_window.offsets([a, b, c]) is None


@pytest.mark.parametrize("limit", [-1, False, 0.0, "1"])
def test_invalid_limit(limit):
    with pytest.raises(ValueError):
        payment_window.offsets([ZERO], limit=limit)


@pytest.mark.parametrize(
    "rows",
    [
        None,
        [],
        (ZERO,),
        [list(ZERO)],
        [None],
        [ZERO[:3]],
        [ZERO + (0,)],
        [(1, 0, 0, 0)],
        [(0, MS, 0, MS)],
        [(0, 1, MS, MS)],
        [(0, 0, MS - 1, MS)],
        [(-1, 0, 0, MS)],
        [(0, -MS, 0, MS)],
    ],
)
def test_malformed_windows(rows):
    with pytest.raises(ValueError):
        payment_window.offsets(rows)


@pytest.mark.parametrize("value", [False, 0.0, "0"])
def test_every_time_is_an_integer_even_after_an_infeasible_row(value):
    for index in range(4):
        bad = ZERO[:index] + (value,) + ZERO[index + 1 :]
        with pytest.raises(ValueError):
            payment_window.offsets([(0, 0, MS, 0), bad])
