"""Check page 4xx capacity against complete, synthetic request multisets."""

from collections import defaultdict
from itertools import combinations_with_replacement, product

import pytest

from triage import population, remediate, traffic_scope
from triage.population_bound import bound
from triage.symptom_scope import MARKER, monitor_bounds

GROUPS = ("order_ok", "order_5xx", "other_ok", "other_5xx")


def summary(n, slow, orders, failed, errors, cards, pages, center, *, home=0):
    times = [10] * (n - slow) + [210] * slow
    fields = {
        "summary_revision": traffic_scope.SUMMARY_REVISION,
        "seconds": 75,
        "seconds_basis": traffic_scope.POLL_WAIT,
        "requests": n,
        "slow_180ms": slow,
        "share_slow": round(slow / n, 3),
        **{f"p{q}_ms": times[int(n * (q / 100))] for q in (50, 90, 99)},
        "http_500": errors,
        "checkout_attempts": orders,
        "checkout_failed": failed,
        "card_rejected": cards,
        "checkout_p50_ms": center,
        "home_get_4xx": home,
        "cart_get_4xx": pages - home,
    }
    text = remediate.describe(fields, checkout=True)
    return monitor_bounds({"messages": [{"role": "user", "content": MARKER + text}]})


def populations(n):
    # Only 500 means a refused card here. 503 represents every other server error.
    kinds = [(True, s) for s in (200, 422, 500, 503)] + [(False, s) for s in (200, 404, 503)]
    results = defaultdict(set)
    for rows in combinations_with_replacement(product(kinds, (10, 210)), n):
        pages = sum(status == 404 for (_, status), _ in rows)
        if not pages:
            continue
        slots = [0] * 8
        slow = errors = failed = cards = 0
        orders = []
        for (order, status), ms in rows:
            slow += ms >= 180
            errors += status >= 500
            cards += status == 500
            if order:
                orders.append(ms)
                failed += status != 200
                if status == 422:
                    continue  # Only checkout 2xx and 5xx enter visible matching.
            # Page 404 consumes one non-5xx slot but can itself be observed there.
            slots[4 * int(not order) + 2 * int(status >= 500) + int(ms < 180)] += 1
        x = orders.count(210)
        key = slow, len(orders), failed, errors, cards, pages
        results[(*key, None)].add((x, tuple(slots)))
        # With odd K the median chooses which side of 180 has a majority.
        # For even K test the 10 ms median, which requires a strict fast majority.
        if len(orders) % 2 or 2 * x < len(orders):
            center = sorted(orders)[len(orders) // 2]
            results[(*key, center)].add((x, tuple(slots)))
    return results


def samples():
    for size in (1, 2):
        for seen in combinations_with_replacement(range(8), size):
            flat = tuple(seen.count(i) for i in range(8))
            yield seen, {group: flat[2 * i : 2 * i + 2] for i, group in enumerate(GROUPS)}


@pytest.mark.parametrize("n", range(1, 5))
def test_all_small_populations_with_a_page_4xx(n):
    observations = list(samples())
    for key, options in populations(n).items():
        slow, _, _, _, _, pages, _ = key
        stats, interval = summary(n, *key, home=pages // 2)
        assert stats["page_4xx"] == pages
        xs = [x for x, _ in options]
        assert interval == (min(xs), max(xs))
        assert stats["slow_outside_checkout_min"] == min(slow - x for x in xs)
        assert stats["slow_without_http_5xx_min"] == min(slow - v[2] - v[6] for _, v in options)
        assert stats["slow_checkout_not_failed_min"] == min(v[0] for _, v in options)
        for seen, counts in observations:
            # Count occurrences exceeding the capacity of their exact bucket.
            expected = min(
                sum(seen[:i].count(slot) >= v[slot] for i, slot in enumerate(seen)) for _, v in options
            )
            assert bound(stats, counts, checkout_slow=interval) == expected, (key, seen)
            assert 0 <= bound(stats, counts) <= expected


def test_one_slow_page_refusal_forces_the_only_5xx_to_be_a_fast_failed_order():
    counts = dict.fromkeys(GROUPS, (0, 0))
    counts["other_5xx"] = (1, 0)
    for pages in (0, 1):
        stats, interval = summary(2, 1, 1, 1, 1, 0, pages, 10, home=pages)
        assert stats["slow_without_http_5xx_min"] == pages
        assert bound(stats, counts, checkout_slow=interval) == pages
    assert population._excess(counts, stats, interval) == [
        {"kind": "other_5xx", "count": 1, "capacity": 0, "excess": 1}
    ]
    # A successful order and one page 4xx leave no room for any 5xx.
    assert summary(2, 1, 1, 0, 1, 0, 1, 10) is None
    for bad in (True, -1, 2, "1"):
        assert bound(stats | {"page_4xx": bad}, counts, checkout_slow=interval) == 0
