"""R384. Select fixed-position RPC summaries before joining any outcomes."""

from collections import Counter
from itertools import combinations

from scripts import rpc_tables as tables

s, op = tables.q, tables.path_summary.operation
h, need = s.h, s.need
DOC = s.DOC / "TRACE_DUO.json"
DIGEST = "41da1950ca5a93a8964a8d4720e9b64cb34d023a67cfb38f7e10179f43c41a11"
METHODS = ("duo", "top", "one", "matched", "paired")


def choose(trace, names):
    need(trace)
    seen = Counter((op(r["operation"]), r["service"]) for r in trace)
    rows = []
    for i, r in enumerate(trace, 1):
        method = op(r["operation"])
        source = r["service"]
        target = tables.mapping(r["operation"], names)
        if not target or target == source or seen[method, source] != 1:
            continue
        left, right = r["before"], r["after"]
        if any(not v or v["requests"] < tables.path_summary.MIN for v in (left, right)):
            continue
        delta = round(1000 * right["p50_ms"]) - round(1000 * left["p50_ms"])
        if delta > 0:
            rows.append(
                {
                    "id": i,
                    "source": source,
                    "target": target,
                    "method": method,
                    "delta_us": delta,
                }
            )
    pairs = [
        (x, y)
        for x, y in combinations(rows, 2)
        if x["method"] == y["method"] and x["source"] != y["source"]
    ]

    def value(pair):
        return sorted(r["delta_us"] for r in pair)

    def single(records):
        return max(records, key=lambda r: r["delta_us"]) if records else None

    chosen = list(max(pairs, key=value)) if pairs else []
    ids = {r["id"] for pair in pairs for r in pair}
    one = single(rows)
    best = single([r for r in rows if r["id"] in ids])
    top = tables.mapping(trace[0]["operation"], names)
    return {
        "selected": chosen,
        "eligible": len(rows),
        "options": len(pairs),
        "top_two": [v["id"] for v in chosen] == [1, 2],
        "one_id": one["id"] if one else None,
        "paired_id": best["id"] if best else None,
        "targets": {
            "duo": chosen[0]["target"] if chosen else None,
            "top": top,
            "one": one["target"] if one else None,
            "matched": one["target"] if chosen else None,
            "paired": best["target"] if best else None,
        },
    }


def collect():
    return {
        "source": s.INPUT,
        "selection": {
            k: choose(p["trace"], p["services"]) for k, p in s.inputs().items()
        },
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect())
    return obj["selection"]
