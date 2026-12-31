"""R449. Best possible new probe starts, not actual probe detections."""

from itertools import combinations_with_replacement, pairwise

from scripts import cart_coexist as old
from scripts import cart_limit_counts as fields

h, need, archive = old.h, old.need, old.archive
DOC = old.DOC.with_name("CART_PROBE_STARTS.json")
DIGEST = "602df3e9302469fedcff6317c14c16f69c405dd384e6188eca3039beff285422"
MS = 1_000_000
PERIOD = 10000 * MS


def opportunities(spans, period=PERIOD):
    """Return one representative for each set of reachable calls per tick."""
    edges = sorted({0, period, *[u % period for a, b in spans for u in (a, b)]})
    cells = []
    for lo, hi in pairwise(edges):
        events = {}
        for idx, (a, b) in enumerate(spans):
            # A periodic series can already be in progress before the first GET.
            need(a < b)
            for n in range(
                (a - lo + period - 1) // period, (b - lo + period - 1) // period
            ):
                events.setdefault(n, []).append(idx)
        cells.append((lo, hi - lo, list(events.values())))
    return cells


def capacity(events):
    """One distinct business call for each launch in a maximum bipartite matching."""
    assigned = {}

    def add(event, seen):
        for call in events[event]:
            if call in seen:
                continue
            seen.add(call)
            if call not in assigned or add(assigned[call], seen):
                assigned[call] = event
                return True
        return False

    return sum(add(i, set()) for i in range(len(events)))


def counts(spans, period=PERIOD):
    cells = opportunities(spans, period)
    need(sum(v for _, v, _ in cells) == period)
    best = max(capacity(e) for _, _, e in cells)
    expectation = sum(width * capacity(e) for _, width, e in cells)
    synced = max(capacity(e + e) for _, _, e in cells)
    two = max(
        capacity(e + f)
        for (_, _, e), (_, _, f) in combinations_with_replacement(cells, 2)
    )
    need(best <= synced <= two <= min(len(spans), 2 * best))
    return {
        "size": len(spans),
        "best": best,
        "sync": synced,
        "two": two,
        "mean_numerator": expectation,
    }


def gather():
    doc = old.verified()
    need(fields.CPU == "cartservice" and fields.TARGET == "recommendationservice")
    paths = old.edges.verified()
    observations = h.get(archive.DOC)["observations"]
    by = {str(i): [] for i in range(1, 9)}
    for r, p, q in zip(doc["rows"], paths, observations, strict=True):
        need((p["window"], p["seq"]) == (r["window"], r["seq"]))
        post, outer, total, _ = q
        need(
            post + outer == total
            and 0 <= p["late_ns"] <= 100 * MS
            and outer == r["outer_ns"]
        )
        start = (r["seq"] - 1) * archive.r.trial.PERIOD + p["late_ns"] + post
        left, right = start, start + outer
        fact = old.judge(r, 25)
        if fact is not None and not fact["hit"]:
            continue
        usable = fact is not None and outer >= r["parent_ns"]
        if usable:
            left += r["read"][0]
            right -= r["parent_ns"] - r["read"][1]
        need(0 <= start <= left < right <= start + outer)
        by[str(r["window"])].append(
            {
                "seq": r["seq"],
                "outer": [start, start + outer],
                "read": [left, right],
                "confirmed": fact is not None,
                "fallback": not usable,
            }
        )
    return by


def collect():
    groups = gather()
    metrics = {}
    for name, full, jitter, expanded in (
        ("main", False, 0, False),
        ("move", False, 100, False),
        ("entire", True, 0, False),
        ("uncertain", False, 0, True),
        ("all_get", True, 0, True),
    ):
        per = {}
        for k, rows in groups.items():
            spans = [
                (a - jitter * MS, b + jitter * MS)
                for r in rows
                if expanded or r["confirmed"]
                for a, b in [r["outer" if full else "read"]]
            ]
            per[k] = counts(spans)
        total = {i: sum(x[i] for x in per.values()) for i in per["1"]}
        need(total["size"] == (33 if expanded else 29))
        metrics[name] = {"windows": per, "total": total}
    limited = all(metrics[name]["total"]["best"] < 15 for name in ("main", "entire"))
    return {
        "source": old.DIGEST,
        "count_owner": fields.TARGET,
        "period": PERIOD,
        "groups": groups,
        "metrics": metrics,
        "limited": limited,
    }


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc == collect())
    return doc


if __name__ == "__main__":
    for k, v in verified()["metrics"].items():
        print(k, h.encode(v["total"]))
