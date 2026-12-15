"""Lower bound on distinct observed requests outside a rendered monitor population."""

GROUPS = ("order_ok", "order_5xx", "other_ok", "other_5xx")
FIELDS = (
    "requests",
    "slow",
    "orders",
    "failed",
    "http_5xx",
    "card_refusals",
    "slow_outside_checkout_min",
    "slow_checkout_not_failed_min",
)


def _pair(value):
    return isinstance(value, tuple) and len(value) == 2 and all(type(n) is int and n >= 0 for n in value)


def _route(total, groups):
    """Return the peak number matched and the slow quotas attaining it.

    For a quota x, send up to x slow and total-x fast requests to the
    eligible status groups. The four cuts of this two-source flow give
    total, sum(min(room, slow+fast)), x + sum(min(room, fast)), and
    total-x + sum(min(room, slow)). The first never binds more tightly.
    Thus the optimum falls by one per step away from the peak interval.
    """
    peak, left, right = 0, 0, total
    for room, (slow, fast) in groups:
        usable = min(room, slow + fast)
        peak += usable
        left += usable - min(room, fast)
        right -= usable - min(room, slow)
    return peak, left, right


def bound(stats, counts, *, checkout_slow=None) -> int:
    """Minimum visible requests that cannot fit, allowing arbitrary unseen requests.

    Each group contains (slow, fast) counts after deduplication. Only checkout
    2xx and 5xx are observed here. Other routes split into non-5xx and 5xx.
    Pass the interval from symptom_scope.monitor_bounds for the exact checkout
    constraint. The public stats alone may give a weaker bound. Zero does
    not establish that the populations coincide.
    """
    if not isinstance(stats, dict) or not isinstance(counts, dict) or counts.keys() != set(GROUPS):
        return 0
    values = [stats.get(field) for field in FIELDS]
    if not all(type(n) is int and n >= 0 for n in values) or not all(map(_pair, counts.values())):
        return 0
    n, slow, orders, failed, errors, cards, outside_min, ok_min = values
    if not (0 < n and slow <= n and cards <= failed <= orders <= n):
        return 0
    other = n - orders
    # y is the number of checkout 5xx. Cards require such a slot. Other
    # failed checkouts can be unobserved 3xx or 4xx and cannot match a 2xx.
    # Confirmed GET 4xx can only occupy non-checkout, non-5xx slots.
    refused = stats.get("page_4xx", 0)
    if type(refused) is not int or not 0 <= refused <= other:
        return 0
    start, stop = max(cards, errors - (other - refused)), min(errors, failed)
    low = max(0, slow - other, failed + ok_min if ok_min else 0)
    high = slow - outside_min
    if start > stop or low > high or high > orders or max(0, low - failed) != ok_min:
        return 0
    if checkout_slow is not None:
        if not _pair(checkout_slow):
            return 0
        first, last = checkout_slow
        if not (low <= first <= last == high and max(0, first - failed) == ok_min):
            return 0
        low = first
    if "slow_without_http_5xx_min" in stats:
        # The discarded median can leave several possible lower endpoints
        # when no slow checkout is guaranteed to have succeeded.
        reported = stats["slow_without_http_5xx_min"]
        largest_low = low if checkout_slow is not None or ok_min else min(high, failed)
        floor = max(0, slow - errors, outside_min - (errors - start))
        if type(reported) is not int or not max(floor, low - stop) <= reported <= max(
            floor, largest_low - stop
        ):
            return 0
        if reported > floor:
            low = stop + reported  # Only the checkout term could have supplied this minimum.

    def fit(y):
        a, left, right = _route(orders, ((orders - failed, counts["order_ok"]), (y, counts["order_5xx"])))
        b, lo, hi = _route(other, ((other - errors + y, counts["other_ok"]), (errors - y, counts["other_5xx"])))
        # The other route's interval maps to [slow-hi, slow-lo]. The larger
        # left endpoint minimizes the sum of distances, even for disjoint
        # intervals. Clamp it to the feasible checkout range.
        x = min(high, max(low, left, slow - hi))
        return a + b - max(0, left - x, x - right) - max(0, lo - (slow - x), slow - x - hi)

    # Each cut is concave in (x,y), as are their minimum and the sum over
    # routes. Maximizing over a fixed interval of x preserves concavity.
    # Integral y gives integral endpoints and an integral optimum above, so
    # the same property holds on the integer samples. Find a peak in O(log n).
    while start < stop:
        mid = (start + stop) // 2
        if fit(mid) < fit(mid + 1):
            start = mid + 1
        else:
            stop = mid
    return sum(s + f for s, f in counts.values()) - fit(start)
