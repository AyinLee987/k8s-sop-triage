"""Conservative fit of distinct request durations to user-visible latency ranks."""

import itertools
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from math import inf, isfinite, nextafter

from triage import symptom_scope as scope

_PERCENTILES = re.compile(
    r"中位数 ([0-9]{1,16}) 毫秒，90 分位 ([0-9]{1,16}) 毫秒，99 分位 ([0-9]{1,16}) 毫秒[；。]"
)
_KEYS = ("p50_ms", "p90_ms", "p99_ms")


def _positions(n):
    # Match the observer's float multiplication and zero-based pick exactly.
    return [min(n - 1, int(n * q)) for q in (0.5, 0.9, 0.99)]


def _rounded(value):
    # Python round() includes both half-unit ties for an even result and
    # neither for an odd one. Endpoints are representable for value < 2**52.
    lo, hi = value - 0.5, value + 0.5
    if value % 2:
        lo, hi = nextafter(lo, inf), nextafter(hi, -inf)
    return max(0, lo), hi


def _bands(n, anchors):
    """Compress sorted positions with the same admissible duration interval."""
    cuts = sorted({0, n, *(j for i, _, _ in anchors for j in (i, i + 1))})
    result = []
    for start, stop in itertools.pairwise(cuts):
        lo = max((a for i, a, _ in anchors if i <= start), default=0)
        hi = min((b for i, _, b in anchors if i >= start), default=inf)
        if lo > hi:
            return []
        size = stop - start
        if result and result[-1][1:] == (lo, hi):
            size += result.pop()[0]
        result.append((size, lo, hi))
    return result


def _centers(bands, n, k, rank):
    """The j-th checkout can only be at global position j through j+n-k (zero based)."""
    offset = 0
    for size, lo, hi in bands:
        first, last = max(offset, rank), min(offset + size - 1, rank + n - k)
        if first <= last:
            yield first, last, lo, hi
        offset += size


def _average(bands, n, k, m):
    """An even sample needs two distinct global slots whose mean can be m."""
    middle = k // 2
    upper = list(_centers(bands, n, k, middle))
    low, high = nextafter(2 * m, -inf), nextafter(2 * m, inf)
    pairs = []
    for i, _, a, b in _centers(bands, n, k, middle - 1):
        for _, j, c, d in upper:
            if i < j and (a + c) / 2 <= m <= (b + d) / 2:
                # Widen the sum and the inverse subtraction outwards, including
                # ties. Taking the envelope across feasible pairs is conservative.
                pairs.append(
                    (
                        max(a, nextafter(low - d, -inf)),
                        min(m, b, nextafter(high - c, inf)),
                        max(m, c, nextafter(low - b, -inf)),
                        min(d, nextafter(high - a, inf)),
                    )
                )
    if not pairs:
        return []
    left, right, first, last = zip(*pairs)
    return _bands(k, [(middle - 1, min(left), max(right)), (middle, min(first), max(last))])


def _plans(ranks):
    n, s, k = (ranks[key] for key in ("requests", "slow", "orders"))
    values = [ranks[key] for key in _KEYS]
    if any(type(v) is not int or not 0 <= v < 2**52 for v in (n, s, k, *values)) or not n or max(s, k) > n:
        return None
    anchors = [(i, *_rounded(v)) for i, v in zip(_positions(n), values)]
    if n > s:
        anchors.append((n - s - 1, 0, nextafter(180.0, -inf)))
    if s:
        anchors.append((n - s, 180, inf))
    global_bands = _bands(n, anchors)
    if not global_bands:
        return None
    m = ranks["checkout_p50_ms"]
    if m is None:
        return global_bands, [_bands(k, [])]
    if not k or type(m) not in (int, float) or not 0 <= m < 2**52:
        return None
    middle = k // 2
    upper = list(_centers(global_bands, n, k, middle))
    options = []
    # Historical checkout p50 was a rounded upper median. For an odd
    # sample that interval also contains today's exact center if integral.
    if ranks["legacy_possible"] and int(m) == m:
        lo, hi = _rounded(int(m))
        if any(a <= hi and b >= lo for _, _, a, b in upper):
            options.append(_bands(k, [(middle, lo, hi)]))
    if k % 2:
        if not options and any(a <= m <= b for _, _, a, b in upper):
            options.append(_bands(k, [(middle, m, m)]))
    elif average := _average(global_bands, n, k, m):
        options.append(average)
    return (global_bands, options) if options else None


def read(record):
    """Accept the single original user summary only. Never consult hidden counters."""
    return _summary(record)[1]


def checked_counts(record):
    """Require compatible visible latency ranks before using counts in a diagnostic suggestion."""
    return _summary(record)[0]


def _summary(record):
    stats, ranks = _inputs(record)
    return (stats, ranks) if ranks and _plans(ranks) else (None, None)


def _inputs(record):
    if not isinstance(record, dict) or not (stats := scope.monitor(record)):
        return None, None
    line = next(
        line[len(scope.MARKER) :] for line in scope._user_lines(record) if line.startswith(scope.MARKER)
    )
    match = _PERCENTILES.search(line)
    if not match:
        return None, None
    template = scope.match_summary(line)
    median = template.group(6)
    ranks = {name: stats[name] for name in ("requests", "orders", "slow")}
    ranks.update(zip(_KEYS, map(int, match.groups())))
    ranks["checkout_p50_ms"] = float(median) if median else None
    # The old observer counted only checkout 5xx as failed.
    if template.re in (scope.HTTP_SUMMARY, scope.CLOCK_SUMMARY):
        ranks["current_template"] = True
    ranks["legacy_possible"] = template.re is scope.SUMMARY and stats["failed"] <= stats["http_5xx"]
    return stats, ranks


def conflict(record):
    """Give one checkable contradiction, never equate unavailable data with an impossible observation."""
    _, ranks = _inputs(record)
    if not ranks or any(ranks[k] >= 2**52 for k in _KEYS) or _plans(ranks):
        return None
    n = ranks["requests"]
    positions = _positions(n)
    pairs = list(itertools.pairwise(zip(_KEYS, positions, strict=True)))
    for (left, i), (right, j) in pairs:
        if i == j and ranks[left] != ranks[right]:
            return {"reason": "same_position", "fields": [left, right]}
    for (left, _), (right, _) in pairs:
        if ranks[left] > ranks[right]:
            return {"reason": "out_of_order", "fields": [left, right]}
    for key, index in zip(_KEYS, positions, strict=True):
        lo, hi = _rounded(ranks[key])
        fast = index < n - ranks["slow"]
        if (fast and lo >= 180) or (not fast and hi < 180):
            return {"reason": "slow_count", "fields": ["slow", key]}
    if ranks["checkout_p50_ms"] is not None:
        return {"reason": "checkout_center", "fields": ["checkout_p50_ms", "orders", "slow", *_KEYS]}
    return None


def _deficit(bands, ordered):
    """One sorted population in isolation. Match the earliest compatible position."""
    it = iter(bands)
    capacity = lo = hi = 0
    matched = 0
    for value in ordered:
        while not capacity or value > hi:
            capacity, lo, hi = next(it, (0, 0, inf))
            if not capacity:
                return len(ordered) - matched
        if value >= lo:
            matched += 1
            capacity -= 1
    return len(ordered) - matched


def _visible_center(ranks, times):
    """Can some subset of the observed checkouts supply the entire even sample?"""
    k, m = ranks["orders"], ranks["checkout_p50_ms"]
    if not k or k % 2 or m is None or len(times) < k:
        return True
    left, right = k // 2 - 1, len(times) - k // 2
    if ranks["legacy_possible"] and any(round(v) == m for v in times[left + 1 : right + 1]):
        return True
    # Enough observations must remain on each side of the central pair.
    while left < right:
        mean = (times[left] + times[right]) / 2
        if mean == m:
            return True
        if mean < m:
            left += 1
        else:
            right -= 1
    return False


def _witness(ranks, times, orders):
    """Largest independently verifiable one-sided excess. Never sum overlapping tails."""
    candidates = []

    def compare(group, percentile, total, rounded, threshold, below, above):
        for side, capacity, observed in (
            ("below", below, bisect_left(rounded, threshold)),
            ("above", above, len(rounded) - bisect_right(rounded, threshold)),
        ):
            if observed > capacity:
                candidates.append(
                    {
                        "group": group,
                        "percentile": percentile,
                        "total": total,
                        "rounded_ms": threshold,
                        "side": side,
                        "capacity": capacity,
                        "observed": observed,
                        "excess": observed - capacity,
                    }
                )

    n, k = ranks["requests"], ranks["orders"]
    rounded = list(map(round, times))
    for p, key, index in zip((50, 90, 99), _KEYS, _positions(n)):
        compare("all", p, n, rounded, ranks[key], index, n - index - 1)
    if ranks["checkout_p50_ms"] is not None:
        # On even samples the arithmetic mean allows an extra observation
        # above the displayed value compared with the old upper median.
        compare("checkout", 50, k, list(map(round, orders)), round(ranks["checkout_p50_ms"]), k // 2, k // 2)
    return max(candidates, key=lambda w: (w["excess"], -w["capacity"]), default=None)


def _fit(bands, checkouts, other, observations):
    """Fill every global and route position. Only unseen fillers cost one.

    Equal eligibility sets share one capacity edge. Thus graph size depends
    on the anchor count, never on the request total or number of durations.
    """
    local = [*checkouts, (other, 0, inf)]
    source, sink = "s", "t"
    graph = defaultdict(list)

    def edge(u, v, room, cost=0):
        fwd, rev = [v, room, cost, None], [u, 0, -cost, None]
        fwd[3], rev[3] = rev, fwd
        graph[u].append(fwd)
        graph[v].append(rev)

    for j, (size, _, _) in enumerate(local):
        edge(("local", j), sink, size)
    for i, (size, lo, hi) in enumerate(bands):
        edge(source, i, size)
        for j, (_, a, b) in enumerate(local):
            if a <= hi and b >= lo:
                edge(i, ("local", j), size, 1)

    groups = Counter()
    for checkout, duration in observations:
        left = tuple(i for i, (_, a, b) in enumerate(bands) if a <= duration <= b)
        right = (
            tuple(i for i, (_, a, b) in enumerate(checkouts) if a <= duration <= b)
            if checkout
            else (len(checkouts),)
        )
        if left and right:
            groups[left, right] += 1
    for index, ((left, right), room) in enumerate(groups.items()):
        for i in left:
            edge(i, ("in", index), room)
        edge(("in", index), ("out", index), room)
        for j in right:
            edge(("out", index), ("local", j), room)

    # Successive shortest residual paths, preferring fewer edges on a tie.
    # Send the full bottleneck at once, including very large unobserved gaps.
    n = remaining = sum(size for size, _, _ in bands)
    cost = 0
    while remaining:
        dist, previous = {source: (0, 0)}, {}
        queue = deque([source])
        while queue:
            u = queue.popleft()
            price, length = dist[u]
            for arc in graph[u]:
                v, room, unit, _ = arc
                candidate = price + unit, length + 1
                if room and (v not in dist or candidate < dist[v]):
                    dist[v], previous[v] = candidate, (u, arc)
                    queue.append(v)
        if sink not in dist:
            return None
        path, v = [], sink
        while v != source:
            v, arc = previous[v]
            path.append(arc)
        amount = min(arc[1] for arc in path)
        for arc in path:
            arc[1] -= amount
            arc[3][1] += amount
        remaining -= amount
        cost += dist[sink][0] * amount
    return n - cost


def bound(ranks, observations):
    """Independent lower bound. Input requests must already be distinct and in scope."""
    try:
        if not ranks or not (plans := _plans(ranks)):
            return None
        rows = []
        for checkout, ms in observations:
            if type(checkout) is not bool or type(ms) not in (int, float):
                return None
            duration = float(ms)
            if not isfinite(duration) or not 0 <= duration < 2**63:
                return None
            rows.append((checkout, duration))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    bands, options = plans
    times = sorted(t for _, t in rows)
    orders = sorted(t for checkout, t in rows if checkout)
    other = ranks["requests"] - ranks["orders"]
    fits = [_fit(bands, plan, other, rows) for plan in options]
    if not any(fit is not None for fit in fits):
        return None
    order_min = min(_deficit(plan, orders) for plan in options)
    if not _visible_center(ranks, orders):
        order_min = max(order_min, len(orders) - ranks["orders"] + 1)
    other_min = max(0, len(rows) - len(orders) - other)
    return {
        **{k: ranks[k] for k in ("requests", "orders", *_KEYS, "checkout_p50_ms")},
        "seen": len(rows),
        "unmatched_min": max(order_min + other_min, len(rows) - max(fit for fit in fits if fit is not None)),
        "all_min": _deficit(bands, times),
        "checkout_min": order_min,
        "other_min": other_min,
        "witness": _witness(ranks, times, orders),
    }


def markdown(view):
    if not view or not view["unmatched_min"]:
        return ""
    w = view["witness"]
    if w:
        if w["group"] == "all":
            index = _positions(w["total"])[(50, 90, 99).index(w["percentile"])]
            prefix = f"全部 {w['total']} 次请求的 {w['percentile']} 分位取第 {index + 1} 项"
        else:
            prefix = f"按 {w['total']} 次下单的中位耗时计算"
        side = "小于" if w["side"] == "below" else "大于"
        reason = (
            f"{prefix}，耗时取整后{side} {w['rounded_ms']} 毫秒的最多 {w['capacity']} 次，"
            f"日志可见 {w['observed']} 次，至少超出 {w['excess']} 次。"
        )
    else:
        p = "、".join(str(view[k]) for k in _KEYS)
        reason = f"监控摘要的中位数、90 分位和 99 分位分别为 {p} 毫秒。"
    return (
        reason
        + f"综合各项约束，{view['seen']} 条去重请求中至少 {view['unmatched_min']} 条无法同时符合这份摘要。"
    )
