"""Hindsight bound for same-page request pairs. Never use it to choose an excerpt."""

from __future__ import annotations

from heapq import heappush, heapreplace

from triage.retained_requests import Request


def _require(ok):
    if not ok:
        raise ValueError("invalid retained pair inputs")


def _group(lines, requests):
    """Merge equivalent copies on each page, disallowing any shared witness."""
    groups, owners = {}, {}
    for row in requests:
        _require(isinstance(row, Request))
        p, number = row.page, row.number
        _require(type(p) is int and 0 <= p < len(lines) and type(number) is int and number >= 0)
        roles = groups.setdefault((p, number), (set(), set()))
        for role, copies in enumerate((row.done, row.error)):
            _require(type(copies) is tuple)
            for i in copies:
                _require(type(i) is int and 0 <= i < len(lines[p]))
                owner = number, role
                _require(owners.setdefault((p, i), owner) == owner)
                roles[role].add(i)
    return groups


def _prefix(values, count, over):
    """Sum of the cheapest count values at each cut, including the empty prefix."""
    heap = []
    total = 0
    yield over if count else 0
    for cost in values:
        if len(heap) < count:
            heappush(heap, -cost)
            total += cost
        elif count and cost < -heap[0]:
            total += cost + heapreplace(heap, -cost)
        yield total if len(heap) == count else over


def _maximum(choices, slots, budget):
    """Each request can cost one or two rows. Space depends only on request count."""
    rows = sorted(((one, min(one, two)) for one, two in choices), key=lambda x: x[0] - x[1])
    low, high = 0, min(slots, len(rows))
    while low < high:
        k = (low + high + 1) // 2
        # Force enough single-row witnesses that all other requests may use either
        # option. Exchange any forced choice after a flexible one: the earlier
        # single-row premium is no larger. Thus some optimal split is a prefix cut.
        forced = max(0, 2 * k - slots)
        left = _prefix((one for one, _ in rows), forced, budget + 1)
        right = list(_prefix((best for _, best in reversed(rows)), k - forced, budget + 1))
        if any(a + b <= budget for a, b in zip(left, reversed(right), strict=True)):
            low = k
        else:
            high = k - 1
    return low


def limit(bodies, requests, n, *, cap, pool, scope) -> int:
    """Max additional distinct pairs attainable in 2*n cited rows and cap bytes.

    Pass bodies and requests together from retained_requests.inspect. The last n
    rows of each page are free. A seed is visible or in the pool. Each pair must
    include two seeds for 'pool', at least one for 'bridge', and any number for 'all'.
    """
    _require(type(n) is int and n > 0 and type(cap) is int and cap >= 0)
    _require(type(scope) is str and scope in ("pool", "bridge", "all"))
    _require(type(bodies) in (tuple, list) and type(requests) in (tuple, list))
    _require(type(pool) in (set, frozenset) and all(type(body) is str for body in bodies))
    lines = [body.splitlines() for body in bodies]
    _require(all(page and all(line.strip() for line in page) for page in lines))
    for pos in pool:
        _require(type(pos) is tuple and len(pos) == 2 and all(type(x) is int for x in pos))
        p, i = pos
        _require(0 <= p < len(lines) and 0 <= i < len(lines[p]) - n)

    # Prepay one LF per purchased line and refund the missing final LF once.
    budget = cap + 1
    over = budget + 1

    def costs(p, copies):
        any_copy = supported = over
        for i in copies:
            if i >= len(lines[p]) - n:
                return 0, 0
            cost = 1 + len(f"[p{p + 1} l{i + 1}] {lines[p][i]}".encode())
            any_copy = min(any_copy, cost)
            if (p, i) in pool:
                supported = min(supported, cost)
        return any_copy, supported

    visible = set()
    choices = {}
    for (p, number), (done, error) in _group(lines, requests).items():
        if not done or not error:
            continue
        d, dp = costs(p, done)
        e, ep = costs(p, error)
        if d == e == 0:
            visible.add(number)
            continue
        if scope == "pool":
            cost = dp + ep
        elif scope == "bridge":
            cost = min(dp + e, d + ep)
        else:
            cost = d + e
        if cost <= budget:
            # A free witness dominates every paid copy of that role on this page.
            options = choices.setdefault(number, [over, over])
            index = int(d > 0 and e > 0)
            options[index] = min(options[index], cost)
    return _maximum((v for key, v in choices.items() if key not in visible), 2 * n, budget)
