"""Compare two-slot handoffs against the same frozen R377 operation IDs."""

from fractions import Fraction
from itertools import combinations
from math import comb

from scripts import cart_selection as s
from scripts import cart_switch_view as view

h, need = s.h, s.need
DOC = s.DOC.with_name("CART_SELECTION_RESULT.json")
DIGEST = "9774e115f51b7f63e8dabd6b9725b282de115dfe13297dd29ab4cef80030b8e1"
LINE = 25_000_000
UNIVERSE = set(range(1, 25))


def subsets(values, limit):
    for size in range(min(limit, len(values)) + 1):
        yield from combinations(sorted(values), size)


def evaluate(choices, times):
    missing = UNIVERSE - set(times)
    need(
        set(times) <= UNIVERSE
        and len(times) >= 2
        and all(type(v) is int and v > 0 for v in times.values())
    )
    need(set(choices) == set(s.METHODS))
    top = sorted(times, key=lambda i: (-times[i], i))[:2]
    hits = {i for i, v in times.items() if v >= LINE}
    slots = {}
    for name, seq in {**choices, "indexed": top}.items():
        ids = set(seq)
        need(len(ids) == len(seq) == 2 and ids <= UNIVERSE)
        slots[name] = {
            "ids": seq,
            "hits": sorted(ids & hits),
            "unknown": sorted(ids & missing),
            "misses": sorted(hits - ids),
        }
    whole, mixed = (set(choices[name]) for name in ("whole", "mixed"))
    overlap = [
        len(whole & (set(top[: 2 - len(group)]) | set(group)))
        for group in subsets(missing, 2)
    ]
    # An unresolved operation has the same truth under both policies.
    need(len(missing) <= 4)
    gains = []
    for subset in subsets(missing, len(missing)):
        full = hits | set(subset)
        gains.append(int(bool(mixed & full)) - int(bool(whole & full)))
    return {
        "slots": slots,
        "known": sorted(hits),
        "missing": sorted(missing),
        "overlap": len(whole & set(top)),
        "overlap_bounds": [min(overlap), max(overlap)],
        "delta": [min(gains), max(gains)],
    }


def ratio(q):
    return [q.numerator, q.denominator]


def summary(rows):
    def count(field):
        return sum(len(r[field]) for r in rows)

    def bounds(field):
        return [sum(r[field][i] for r in rows) for i in (0, 1)]

    def covered(name):
        return {r["window"] for r in rows if r["slots"][name]["hits"]}

    def totals(name):
        slots = [r["slots"][name] for r in rows]
        missing = sum(len(c["unknown"]) for c in slots)
        hits = sum(len(c["hits"]) for c in slots)
        return {
            "windows": sorted(covered(name)),
            "hits": hits,
            "readable": 2 * len(rows) - missing,
            "unknown": missing,
            "missed": count("known") - hits,
            "missed_windows": sorted(available - covered(name)),
        }

    available = {r["window"] for r in rows if r["known"]}
    chance = sum(
        (1 - Fraction(comb(24 - len(r["known"]), 2), comb(24, 2))) for r in rows
    )
    return {
        "available": sorted(available),
        "known": count("known"),
        "missing": count("missing"),
        "overlap": sum(r["overlap"] for r in rows),
        "overlap_bounds": bounds("overlap_bounds"),
        "delta": bounds("delta"),
        "new": sorted(covered("mixed") - covered("whole")),
        "lost": sorted(covered("whole") - covered("mixed")),
        "methods": {n: totals(n) for n in (*s.METHODS, "indexed")},
        "random": {
            "windows": ratio(chance),
            "hits": ratio(Fraction(count("known"), 12)),
            "unknown": ratio(Fraction(count("missing"), 12)),
        },
    }


def promote(stats):
    m = stats["methods"]
    return (
        len(stats["new"]) >= 2
        and not stats["lost"]
        and stats["delta"][0] > 0
        and len(m["mixed"]["windows"]) > len(m["post"]["windows"])
    )


def collect():
    selections = s.verified()
    data = view.payload()["rows"]
    need(
        [(r["i"], r["j"]) for r in data]
        == [(i, j) for i in range(1, 9) for j in range(1, 25)]
    )
    triples = [[r["p"], r["g"], r["total"]] for r in data]
    need(h.digest(triples) == h.get(s.DOC)["http"])
    windows = []
    for k, (choice, arm) in enumerate(zip(selections, s.b.grade.ORDER, strict=True)):
        rows = data[k * 24 : (k + 1) * 24]
        need(s.pick(triples[k * 24 : (k + 1) * 24]) == choice)
        times = {r["j"]: r["add"] + r["read"] for r in rows if "reason" not in r}
        windows.append(dict(window=k + 1, arm=arm, **evaluate(choice, times)))
    stats = summary(windows)
    arms = {arm: summary([r for r in windows if r["arm"] == arm]) for arm in ("A", "B")}
    return {
        "selection": s.DIGEST,
        "line_ns": LINE,
        "windows": windows,
        "stats": stats,
        "arms": arms,
        "advance": promote(stats),
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj


if __name__ == "__main__":
    print(h.encode(verified()["stats"]))
