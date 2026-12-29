"""R179. Bound counts of calls with >50 ms outside a nested handler.

Only observations from the same duration definition are comparable. A caller may
supply a non-null miss budget only when external evidence guarantees that all
but at most that many client attempts each have a distinct corresponding server
observation. Server-only calls may be arbitrary. Counters alone do not prove it.
"""

from __future__ import annotations

from itertools import product

from scripts import crossed_rpc_replay as source
from scripts import crossed_rpc_timings as rpc
from scripts import harness_session as h

GAP = 50
BASE = (100, 250)
EXTRA = (GAP, *BASE)


def require(ok):
    if not ok:
        raise ValueError("invalid RPC histogram or coverage assumption")


def validate(total, above):
    require(type(total) is int and total >= 0 and type(above) is dict)
    require(all(type(k) is int and k > 0 for k in above))
    prev = total
    for k in sorted(above):
        value = above[k]
        require(type(value) is int and 0 <= value <= prev)
        prev = value


def interval(n, client, m, server, *, missing=None):
    """Input counters are strictly above millisecond boundaries, never rates."""
    validate(n, client)
    validate(m, server)
    require(
        n > 0
        and tuple(sorted(client)) in (BASE, EXTRA)
        and client.keys() == server.keys()
    )
    low, high = 0, client.get(GAP, n)
    if missing is None:
        return low, high
    require(type(missing) is int and 0 <= missing <= n and m + missing >= n)
    for u, v in product(client, server):
        if u - v >= GAP:
            # Every matched call in C>u but not S>v spends >GAP outside.
            low = max(low, client[u] - server[v] - missing)
        if u - v <= GAP:
            # A matched call with C<=u and S>v cannot spend >GAP outside.
            high = min(high, client[u] + m - server[v] + missing)
    require(low <= high)
    return low, high


def decision(span, n):
    lo, hi = span
    if 2 * lo > n:
        return "yes"
    return "no" if 2 * hi <= n else "unknown"


def above(values, levels):
    return {k: sum(t > k * rpc.MS for t in values) for k in levels}


def evaluate(record, eligible):
    index = record["index"]
    scene = rpc.scene(index)
    target = scene["target"]
    # Only one replica remains. Rows with batch zero are warmups.
    rows = [r for r in record["rows"] if r[1] and r[0][1] == target[1]]
    exact = [r for r in rows if r[0] == target]
    clients = [r[4] for r in exact]
    n = len(clients)
    require(n == 192 and len(rows) == 2 * n and all(r[4] >= r[5] for r in rows))
    observations = {}
    for name, source_rows, budget in (
        ("both_callers", rows, 0),
        ("allow_missing", rows, (n + 9) // 10),
        ("unknown", rows, None),
        ("one_caller", exact, 0),
    ):
        service = [r[5] for r in source_rows]
        spans = []
        for levels in (BASE, EXTRA):
            client_hist = above(clients, levels)
            server_hist = above(service, levels)
            spans.append(
                interval(n, client_hist, len(service), server_hist, missing=budget)
            )
        observations[name] = spans
    truth = sum(r[4] - r[5] > GAP * rpc.MS for r in exact)
    for (l0, h0), (l1, h1) in observations.values():
        require(l0 <= l1 <= truth <= h1 <= h0)
    return {
        "index": index,
        "kind": scene["kind"],
        "eligible": eligible,
        "n": n,
        "truth": truth,
        "spans": observations,
    }


def replay():
    raw = h.get(source.FILE)
    checks = source.summarize(raw)["cases"]
    return [
        evaluate(item, status["eligible"])
        for item, status in zip(raw, checks, strict=True)
    ]


def summarize(rows):
    totals = {}
    for name in rows[0]["spans"]:
        counts = []
        for arm in (0, 1):
            result = {"yes": 0, "no": 0, "unknown": 0, "in_range_decided": 0}
            for row in rows:
                state = decision(row["spans"][name][arm], row["n"])
                result[state] += 1
                expected = "yes" if 2 * row["truth"] > row["n"] else "no"
                require(state in (expected, "unknown"))
                if row["eligible"] and state != "unknown":
                    result["in_range_decided"] += 1
            counts.append(result)
        totals[name] = counts
    return totals


if __name__ == "__main__":
    rows = replay()
    print(h.encode({"totals": summarize(rows), "cases": rows}))
