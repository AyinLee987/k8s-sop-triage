"""Independent finite-world check of the two queries on a shared order."""

from collections import defaultdict
from itertools import product

from scripts.checkout_query_order import pairs

LOGS = range(-3, 11)
ERRORS = range(4)
LIMITS = range(1, 8)


def _states(triples, limit):
    flags = []
    for column in zip(*triples, strict=True):
        if min(column) >= limit:
            flags.append("+")
        elif max(column) < limit:
            flags.append("-")
        else:
            flags.append("?")
    return "".join(flags)


def _pairs(worlds, limit):
    cart = defaultdict(list)
    mail = defaultdict(list)
    observed = set()
    for c, e, r in worlds:
        cart[c].append((c, e, r))
        mail[e + r].append((c, e, r))
        observed.add((c, e + r))
    left = {k: _states(rows, limit) for k, rows in cart.items()}
    right = {k: _states(rows, limit) for k, rows in mail.items()}
    # Keep only replies that can occur together on a single order.
    return {(left[c], right[m]) for c, m in observed}


def test_all_order_allocations():
    cap = max(LOGS) + max(ERRORS)
    exact = defaultdict(set)
    for b, c, e, r, d in product(range(cap + 1), repeat=5):
        paid = b + c + e + r + d
        if paid <= cap:
            exact[paid, r + d].add((c, e, r))

    for p, t, eps in product(LOGS, LOGS, ERRORS):
        worlds = set()
        offsets = range(-eps, eps + 1)
        for dp, dt in product(offsets, repeat=2):
            worlds.update(exact.get((p + dp, t + dt), ()))
        for limit in LIMITS:
            expected = _pairs(worlds, limit)
            assert pairs(p, t, eps, limit) == expected, (p, t, eps, limit)


def test_two_missing_logs():
    # With no timestamps, B and D can be zero. C is independent of M.
    # M >= limit permits both (E,R)=(M,0) and (0,M), so M=limit
    # represents every large M. The same cutoff suffices for C.
    for limit in LIMITS:
        domain = range(limit + 1)
        worlds = ((c, e, r) for c, e, r in product(domain, repeat=3) if e + r <= limit)
        expected = _pairs(worlds, limit)
        for eps in ERRORS:
            assert pairs(None, None, eps, limit) == expected, (eps, limit)
