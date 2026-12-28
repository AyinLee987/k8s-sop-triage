"""Synthetic timing and masking checks with no saved receipts."""

from itertools import product

import pytest

from scripts.nested_timing_views import views

MS = 1_000_000
SHORT = (False, False, False)
UNKNOWN = (None, None, None)
KEYS = {"total", "server", "client", "both", "proxy"}


def test_no_wait():
    assert views(0, 0, 0) == dict.fromkeys(KEYS, SHORT)


@pytest.mark.parametrize(
    "delay, expected",
    [
        (30 * MS, False),
        (30 * MS + 1, None),
        (60 * MS - 1, None),
        (60 * MS, True),
    ],
)
def test_apply_thresholds_after_subtracting_exact_nanoseconds(delay, expected):
    seen = views(3 * delay, 2 * delay, delay)
    assert seen["total"] == UNKNOWN
    assert seen["both"] == (expected,) * 3
    assert seen["server"] == (None, None, expected)
    assert seen["client"] == (expected, None, None)
    assert seen["proxy"] == (True, False, expected)


@pytest.mark.parametrize(
    "duration, aggregate", [(30 * MS, False), (30 * MS + 1, None), (60 * MS, True)]
)
def test_sum_of_short_parts_can_be_unknown_or_long(duration, aggregate):
    seen = views(duration, duration, 30 * MS)
    inferred = False if duration == 30 * MS else None
    assert seen["total"] == (inferred,) * 3
    assert seen["server"] == (inferred, inferred, False)
    assert seen["client"] == SHORT
    assert seen["both"] == SHORT
    assert seen["proxy"] == (aggregate, False, False)


def test_uncertain_residual_does_not_erase_the_visible_catalog_time():
    assert views(100 * MS, 75 * MS, 60 * MS) == {
        "total": UNKNOWN,
        "server": (None, None, False),
        "client": (True, None, None),
        "both": (True, False, False),
        "proxy": (True, False, False),
    }


@pytest.mark.parametrize(
    "catalog, local, outer", list(product([False, True], repeat=3))
)
def test_views_do_not_decode_strength_or_number_of_waits(catalog, local, outer):
    a = None if catalog or local else False
    b = None if local or outer else False
    expected = {
        "total": UNKNOWN if any((catalog, local, outer)) else SHORT,
        "server": (a, a, outer),
        "client": (catalog, b, b),
        "both": (catalog, local, outer),
        "proxy": (catalog or local, False, outer),
    }
    for strengths in ((80, 80, 80), (240, 120, 60), (65, 520, 161)):
        c, s, t = [
            delay * MS if active else 5 * MS
            for delay, active in zip(strengths, (catalog, local, outer), strict=True)
        ]
        assert views(c + s + t, c + s, c) == expected


def test_masked_views_ignore_unseen_boundary_even_when_nesting_fails():
    total = 240 * MS
    for hidden in (0, 80 * MS, 160 * MS, total, total + 1, -1, None):
        server_only = views(total, 120 * MS, hidden)
        client_only = views(total, hidden, 120 * MS)
        assert server_only["total"] == client_only["total"] == UNKNOWN
        assert server_only["server"] == (None, None, True)
        assert server_only["proxy"] == (True, False, True)
        assert client_only["client"] == (True, None, None)
    assert views(total, 80 * MS, 160 * MS)["both"] == UNKNOWN


@pytest.mark.parametrize("invalid", [None, False, True, 0.0, "0", -1])
def test_invalid_reading_only_invalidates_views_that_use_it(invalid):
    assert views(invalid, 0, 0) == dict.fromkeys(KEYS, UNKNOWN)
    for bad in (invalid, 30 * MS + 1):
        assert views(30 * MS, bad, 0) == {
            "total": SHORT,
            "server": UNKNOWN,
            "client": SHORT,
            "both": UNKNOWN,
            "proxy": UNKNOWN,
        }
        assert views(30 * MS, 30 * MS, bad) == {
            "total": SHORT,
            "server": SHORT,
            "client": UNKNOWN,
            "both": UNKNOWN,
            "proxy": SHORT,
        }
