"""Synthetic-only checks for the R229 integer duration baseline."""

import pytest

from scripts.checkout_duration_scan import scan

TICKET = {"orders": 5, "slow": 2, "checkout_p50_ms": 90}


def test_only_scan_checkout_lines_preserving_one_based_positions():
    text = "首页 91,99,102ms\n\n| POST /cart/checkout | 9 次/125s；0,90,108,180,181ms |\n91,99ms"
    assert scan(text, TICKET) == [
        {"line": 3, "n": 5, "above": 3, "slow": 2, "flag": True}
    ]


@pytest.mark.parametrize(
    "values",
    [
        "0，90，179，180 毫秒",
        "0ms,90ms,179ms,180ms",
        "耗时（毫秒）：0、90、179、180",
        "耗时(ms) = [0, 90, 179, 180]",
        "0, 90, 179, 180MS",
    ],
)
def test_inclusive_slow_threshold_and_exclusive_median(values):
    assert scan(f"下单 {values}", TICKET) == [
        {"line": 1, "n": 4, "above": 2, "slow": 1, "flag": False}
    ]


def test_no_median_does_not_disable_the_slow_count_check():
    rows = scan(
        "PlaceOrder 180,199,200ms；结账 190,228ms", dict(TICKET, checkout_p50_ms=None)
    )
    assert rows == [
        {"line": 1, "n": 3, "above": None, "slow": 3, "flag": True},
        {"line": 1, "n": 2, "above": None, "slow": 2, "flag": False},
    ]


def test_odd_and_even_median_capacity():
    assert scan("checkout 91,92,93ms", TICKET)[0]["flag"]
    assert not scan("checkout 91,92,93ms", dict(TICKET, orders=6))[0]["flag"]


@pytest.mark.parametrize(
    "values",
    [
        "",
        "45ms",
        "1,2,3",
        "1-2,3,4ms",
        "1 – 2,3,4ms",
        "1,2,3-4ms",
        "03:15:49,100,180ms",
        "1%,25,88ms",
        "89,90,99%",
        "0.8,34,59ms",
        "-3,48,52ms",
        "1s,22,93ms",
        "1ms,22,93ms",
        "1,22,93s",
        "9" * 5000 + ",1,2ms",
    ],
)
def test_skip_malformed_values_and_do_not_reinterpret_a_suffix(values):
    assert scan("下单 " + values, TICKET) == []


def test_classification_is_not_aware_of_scope():
    assert scan("下单 100,101,102ms，来自另一次采样", TICKET)[0]["flag"]
