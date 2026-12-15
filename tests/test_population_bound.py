"""Compare the optimizer with actual multisets of synthetic requests."""

from collections import defaultdict
from itertools import combinations_with_replacement, product

import pytest

from triage import population_bound as pop
from triage.symptom_scope import MARKER, monitor_bounds


def _populations(n):
    # Groups 0,1,2,3 are the four observed categories. Group 4 is a failed
    # checkout without a 5xx: visible in the monitor but never in our sample.
    types = [(0, False), (1, False), (1, True), (2, False), (3, False), (4, False)]
    result = defaultdict(set)
    for population in combinations_with_replacement(product(types, (True, False)), n):
        slots = [0] * 10
        cards = 0
        for (group, refused), slow in population:
            slots[2 * group + int(not slow)] += 1
            cards += refused
        orders = sum(slots[:4] + slots[8:])
        failed = sum(slots[2:4] + slots[8:])
        errors = sum(slots[2:4] + slots[6:8])
        x = slots[0] + slots[2] + slots[8]
        result[sum(slots[::2]), orders, failed, errors, cards].add((x, tuple(slots[:8])))
    return result


def _samples():
    for size in range(3):
        for observed in combinations_with_replacement(range(8), size):
            flat = tuple(observed.count(i) for i in range(8))
            yield (
                flat,
                {"order_ok": flat[:2], "order_5xx": flat[2:4], "other_ok": flat[4:6], "other_5xx": flat[6:]},
            )


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_exact_fit_against_all_small_populations_and_checkout_intervals(n):
    samples = list(_samples())
    for (s, k, f, h, c), possibilities in _populations(n).items():
        xs = sorted({x for x, _ in possibilities})
        for low, high in combinations_with_replacement(xs, 2):
            eligible = [v for x, v in possibilities if low <= x <= high]
            stats = {
                "requests": n,
                "slow": s,
                "orders": k,
                "failed": f,
                "http_5xx": h,
                "card_refusals": c,
                "slow_outside_checkout_min": min(v[4] + v[6] for v in eligible),
                "slow_without_http_5xx_min": min(s - v[2] - v[6] for v in eligible),
                "slow_checkout_not_failed_min": min(v[0] for v in eligible),
            }
            for observed, counts in samples:
                # Fit by taking the multiset intersection with each possible
                # complete population, without using any flow or cut formula.
                expected = min(sum(max(0, a - b) for a, b in zip(observed, full)) for full in eligible)
                assert pop.bound(stats, counts, checkout_slow=(low, high)) == expected
                assert 0 <= pop.bound(stats, counts) <= expected


def test_median_constraint_can_be_lost_in_public_minima():
    text = (
        "最近 60 秒前端处理了 4 个请求：1 个超过 180 毫秒（占 25.0%；这个系统正常时没有请求超过 180 毫秒），"
        "中位数 10 毫秒，90 分位 210 毫秒，99 分位 210 毫秒；返回 500 的请求 1 个；"
        "下单请求耗时中位数 210 毫秒（正常时约 10 到 20 毫秒）；下单 2 次，失败 1 次"
        "（其中 1 次是支付服务拒收卡种，返回 400：只接受 VISA 或 MasterCard）。"
    )
    stats, interval = monitor_bounds({"messages": [{"role": "user", "content": MARKER + text}]})
    counts = {"order_ok": (0, 1), "order_5xx": (0, 1), "other_ok": (0, 0), "other_5xx": (0, 0)}
    assert interval == (1, 1)
    assert pop.bound(stats, counts, checkout_slow=interval) == 1
    assert pop.bound(stats, counts) == 0


def test_a_failed_non_5xx_checkout_is_never_a_slot_for_an_observed_2xx():
    # Three slow orders include a refused card, another non-2xx and a success.
    stats = {
        "requests": 3,
        "slow": 3,
        "orders": 3,
        "failed": 2,
        "http_5xx": 1,
        "card_refusals": 1,
        "slow_outside_checkout_min": 0,
        "slow_without_http_5xx_min": 2,
        "slow_checkout_not_failed_min": 1,
    }
    counts = {"order_ok": (2, 0), "order_5xx": (1, 0), "other_ok": (0, 0), "other_5xx": (0, 0)}
    assert pop.bound(stats, counts) == pop.bound(stats, counts, checkout_slow=(3, 3)) == 1


def test_interior_peak_with_large_counts_needs_few_evaluations(monkeypatch):
    calls = 0
    route = pop._route

    def counted(*args):
        nonlocal calls
        calls += 1
        assert calls <= 150
        return route(*args)

    monkeypatch.setattr(pop, "_route", counted)
    unit = 100_000_000
    stats = {
        "requests": 10 * unit,
        "slow": 5 * unit,
        "orders": 5 * unit,
        "failed": 5 * unit,
        "http_5xx": 5 * unit,
        "card_refusals": 0,
        "slow_outside_checkout_min": 0,
        "slow_without_http_5xx_min": 0,
        "slow_checkout_not_failed_min": 0,
    }
    counts = {
        "order_ok": (0, 0),
        "order_5xx": (2 * unit, 0),
        "other_ok": (0, 2 * unit),
        "other_5xx": (3 * unit + 7, 0),
    }
    assert pop.bound(stats, counts) == 7


def test_bad_or_contradictory_inputs_do_not_prove_a_mismatch():
    stats = {
        "requests": 1,
        "slow": 0,
        "orders": 0,
        "failed": 0,
        "http_5xx": 0,
        "card_refusals": 0,
        "slow_outside_checkout_min": 0,
        "slow_without_http_5xx_min": 0,
        "slow_checkout_not_failed_min": 0,
    }
    counts = {"order_ok": (1, 0), "order_5xx": (0, 0), "other_ok": (0, 0), "other_5xx": (0, 0)}
    assert pop.bound(stats, counts) == 1
    assert pop.bound(None, counts) == 0
    assert pop.bound(stats, {}) == 0
    assert pop.bound(stats, dict(counts, order_ok=(True, 0))) == 0
    assert pop.bound(dict(stats, card_refusals=1), counts) == 0
    assert pop.bound(dict(stats, slow_without_http_5xx_min=1), counts) == 0
    assert pop.bound(stats, counts, checkout_slow=(1, 0)) == 0
