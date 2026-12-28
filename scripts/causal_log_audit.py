"""Audit serial request logs in causal order. All times and signed errors are in ns."""

from itertools import pairwise

SECOND = 1_000_000_000
ALERT = 50_000_000
ROWS = 300 * 4
FIRST = 99 * 4
# Client sends, server receives, server replies, client receives.
OWNER = (0, 1, 1, 0)


def _natural(x):
    return type(x) is int and x >= 0


def _keys(obj, keys):
    if not isinstance(obj, dict) or obj.keys() != keys:
        raise ValueError("unexpected fields")


def _order(rows, column):
    def affected(edges):
        # A reversed edge at a request boundary affects both calls.
        return {k // 4 + 1 for i in edges for k in (i, i + 1)}

    deltas = [b[column] - a[column] for a, b in pairwise(rows)]
    back = [i for i, d in enumerate(deltas) if d < 0]
    ties = [i for i, d in enumerate(deltas) if d == 0]
    return {
        "pairs": len(deltas),
        "reversed": len(back),
        "equal": len(ties),
        "reversed_requests": len(affected(back)),
        "equal_requests": len(affected(ties)),
        "affected_requests": len(affected(back + ties)),
        "first_reversal_at": back[0] if back else None,
        "largest_reversal_ns": max(0, -min(deltas)),
    }


def _durations(pairs, column):
    observed = [b[column] - a[column] for a, b in pairs]
    errors = [dt - (b[1] - a[1]) for dt, (a, b) in zip(observed, pairs, strict=True)]
    return {
        "n": len(errors),
        "negative": sum(dt < 0 for dt in observed),
        "shorter_50ms": sum(e <= -ALERT for e in errors),
        "longer_50ms": sum(e >= ALERT for e in errors),
        "min_error_ns": min(errors),
        "max_error_ns": max(errors),
    }


def _process(rows, owner):
    seq = [r for i, r in enumerate(rows) if OWNER[i % 4] == owner]
    adjacent = list(pairwise(seq))
    if any(b[1] < a[1] for a, b in adjacent):
        raise ValueError("process monotonic clock regressed")
    calls = adjacent[::2]
    if owner == 1 and any(b[1] - a[1] < 200_000_000 for a, b in calls):
        raise ValueError("short server wait")
    return {
        "adjacent_wall": _durations(adjacent, 0),
        "call_wall": _durations(calls, 0),
        "call_prefix": _durations(calls, 2),
    }


def _query(q, at, rows):
    _keys(q, {"at", "effective_ns", "got"})
    params, got = q["effective_ns"], q["got"]
    if (
        not _natural(q["at"])
        or q["at"] != at
        or not isinstance(params, list)
        or len(params) != 2
        or not all(map(_natural, params))
        or not isinstance(got, list)
        or not all(_natural(i) and i < ROWS for i in got)
        or got != sorted(set(got))
    ):
        raise ValueError("invalid query")
    actual = set(got)
    prefix = rows[at][2]

    def compare(limits, *, causal=False):
        # Count ties and same-second records against the respective time threshold.
        # For causal order, use the raw prefix only to describe the discrepancy.
        expected, same, equal = set(), set(), set()
        for i, (_, _, stamp) in enumerate(rows):
            limit = limits[OWNER[i % 4]]
            if i >= at if causal else stamp >= limit:
                expected.add(i)
            if stamp // SECOND == limit // SECOND:
                same.add(i)
            if stamp == limit:
                equal.add(i)
        miss, extra = expected - actual, actual - expected
        return {
            "expected": len(expected),
            "at_expected": at in expected,
            "miss": len(miss),
            "extra": len(extra),
            "same_second": len(same),
            "equal": len(equal),
            "miss_same_second": len(miss & same),
            "extra_same_second": len(extra & same),
            "miss_equal": len(miss & equal),
            "extra_equal": len(extra & equal),
        }

    return {
        "at": at,
        "request": at // 4 + 1,
        "prefix_ns": prefix,
        "effective_ns": params.copy(),
        "got": len(actual),
        "got_at": at in actual,
        "causal": compare([prefix, prefix], causal=True),
        "prefix": compare([prefix, prefix]),
        "effective": compare(params),
    }


def assess(data):
    """Check a complete capture. No sorting, interpolation or cross-process monotonic deltas."""
    _keys(data, {"rows", "queries"})
    rows, queries = data["rows"], data["queries"]
    if (
        not isinstance(rows, list)
        or len(rows) != ROWS
        or not all(
            isinstance(r, list) and len(r) == 3 and all(map(_natural, r)) for r in rows
        )
    ):
        raise ValueError("expected 1200 complete events")
    order = {"wall": _order(rows, 0), "prefix": _order(rows, 2)}
    boundaries = [FIRST]
    reversal = order["prefix"]["first_reversal_at"]
    if reversal is not None:
        boundaries.append(reversal)
    if not isinstance(queries, list) or len(queries) != len(boundaries):
        raise ValueError("wrong query count")
    return {
        "order": order,
        "process": {"client": _process(rows, 0), "server": _process(rows, 1)},
        "queries": [
            _query(q, at, rows) for q, at in zip(queries, boundaries, strict=True)
        ],
    }


if __name__ == "__main__":
    import json
    from pathlib import Path

    source = Path(__file__).resolve().parents[1] / "docs" / "CAUSAL_LOG.json"
    print(json.dumps(assess(json.loads(source.read_text("utf8"))), indent=2))
