"""Reconstruct strict majority bounds, never extrapolating selected spans to unseen calls."""

from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache
from math import comb

from scripts import catalog_boundary as source

MS = source.MS
SLOW = 180 * MS
LONG = 80 * MS
BUCKETS = ((0, 40 * MS), (40 * MS + 1, LONG - 1), (LONG, SLOW - 1), (SLOW, None))
FIELDS = ("server", "remainder")


def require(ok):
    if not ok:
        raise ValueError("inconsistent coverage or durations")


def bucket(value):
    require(type(value) is int and value >= 0)
    return next(i for i, (_, end) in enumerate(BUCKETS) if end is None or value <= end)


def held(method):
    """One offline set per method. Never expose batch names to the bounds calculation."""
    require(method in source.METHODS[1:])
    ledger = source.read(source.LEDGER)
    source.evaluate(ledger)
    times = []
    for group in ledger["groups"]:
        counts = source.verify(group, group["mode"])
        for row in group["rows"]:
            if row["group"] and row["method"] == method:
                duration = source.paired(row, counts)
                require(duration is not None)
                times.append((row["elapsed"], duration))
    require(len(times) == 36)
    return tuple(times)


def interval(client, lower, upper):
    """Bounds on each of two indicators separately, conditional on this assignment."""
    low = max(0, lower)
    high = min(client, upper) if upper is not None else client
    if high < low:
        return None
    if client < SLOW:
        return (0, 0, 0, 0)
    return (
        int(low >= LONG),
        int(high >= LONG),
        int(client - high >= LONG),
        int(client - low >= LONG),
    )


def add(left, right):
    return tuple(x + y for x, y in zip(left, right, strict=True))


def bounds(clients, seen, *, all_above=False, hist=None):
    """Use every observation once. Missing spans consume the remaining method-wide buckets."""
    require(type(all_above) is bool and type(seen) is dict)
    require(0 < len(clients) <= 36 and all(type(c) is int and c >= 0 for c in clients))
    require(all(type(i) is int and 0 <= i < len(clients) for i in seen))
    if hist is None:
        caps = [len(clients)]
        ranges = ((0, None),)
    else:
        require(
            len(hist) == 4
            and all(type(x) is int and x >= 0 for x in hist)
            and sum(hist) == len(clients)
        )
        caps = list(hist)
        ranges = BUCKETS
    present = (0, 0, 0, 0)
    missing = []
    for i, c in enumerate(clients):
        if i not in seen:
            missing.append(c)
            continue
        value = seen[i]
        require(type(value) is int and 0 <= value <= c)
        k = 0 if hist is None else bucket(value)
        caps[k] -= 1
        require(caps[k] >= 0)
        present = add(present, interval(c, value, value))
    missing.sort()
    choices = []
    for c in missing:
        cells = []
        for low, upper in ranges:
            high = c if upper is None else min(c, upper)
            if all_above:
                high = min(high, SLOW - 1)
            cells.append(interval(c, low, high))
        choices.append(cells)

    @lru_cache(None)
    def assign(left):
        remaining = sum(left)
        if remaining == 0:
            return (0, 0, 0, 0)
        options = []
        for k, cell in enumerate(choices[len(choices) - remaining]):
            if not left[k] or cell is None:
                continue
            sub = assign(left[:k] + (left[k] - 1,) + left[k + 1 :])
            if sub is not None:
                options.append(add(sub, cell))
        if not options:
            return None
        # The endpoints for the two questions need not occur in the same pairing.
        return tuple(
            (max if i % 2 else min)(col)
            for i, col in enumerate(zip(*options, strict=True))
        )

    extra = assign(tuple(caps))
    assign.cache_clear()
    require(extra is not None)
    values = add(present, extra)
    return values[:2], values[2:]


def conclusion(lo, hi, n):
    require(0 <= lo <= hi <= n and n > 0)
    if 2 * lo > n:
        return "yes"
    if 2 * hi <= n:
        return "no"
    return "unknown"


def uniform(n, yes, size):
    """Exact distribution for projections onto either indicator, without independent draws."""
    require(0 < size <= n and 0 <= yes <= n)
    outcomes = []
    truth = conclusion(yes, yes, n)
    vote = Counter()
    cautious = Counter()
    for kept in range(max(0, size + yes - n), min(size, yes) + 1):
        ways = comb(yes, kept) * comb(n - yes, size - kept)
        upper = kept + n - size
        label = conclusion(kept, upper, n)
        vote[conclusion(kept, kept, size)] += ways
        cautious[label] += ways
        outcomes.append([kept, upper, ways])
    require(vote.total() == cautious.total() == comb(n, size))
    require(cautious[truth] + cautious["unknown"] == cautious.total())
    return {
        "subsets": vote.total(),
        "vote_wrong": vote.total() - vote[truth],
        "bounds_unknown": cautious["unknown"],
        "lo_hi_ways": outcomes,
    }


def study(rows):
    clients = tuple(c for c, _ in rows)
    n = sum(c >= SLOW for c in clients)
    require(n > 0)
    all_slow = {i: s for i, (c, s) in enumerate(rows) if c >= SLOW}
    visible = {i: s for i, (_, s) in enumerate(rows) if s >= SLOW}
    require(visible and visible.items() <= all_slow.items())
    freq = Counter(bucket(s) for _, s in rows)
    hist = tuple(freq[k] for k in range(4))
    reports = {
        "all_slow": bounds(clients, all_slow),
        "selected": bounds(clients, visible),
        "all_above": bounds(clients, visible, all_above=True),
        "hist_only": bounds(clients, {}, hist=hist),
        "selected_hist": bounds(clients, visible, hist=hist),
    }
    result = {"slow": n, "visible": len(visible), "hist": hist}
    for idx, field in enumerate(FIELDS):

        def positive(i, s, axis=idx):
            return (s if axis == 0 else clients[i] - s) >= LONG

        count = sum(positive(i, s) for i, s in all_slow.items())
        picked = sum(positive(i, s) for i, s in visible.items())
        require(reports["all_slow"][idx] == (count, count))
        require(all(x[idx][0] <= count <= x[idx][1] for x in reports.values()))
        result[field] = {
            "positive": count,
            "selected_positive": picked,
            "direct_vote": conclusion(picked, picked, len(visible)),
            "limits": {
                k: [*v[idx], conclusion(*v[idx], n)] for k, v in reports.items()
            },
            "uniform": uniform(n, count, len(visible)),
        }
    return result


if __name__ == "__main__":
    print(json.dumps({m: study(held(m)) for m in source.METHODS[1:]}, sort_keys=True))
