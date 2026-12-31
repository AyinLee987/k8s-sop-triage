"""Resolve locked activity and decisions against the original RE3-OB key."""

from collections import Counter

from scripts import rpc_result as rpc
from scripts import template_shift as t
from scripts import template_shift_score as scorer

h, need = t.h, t.need
DOC = t.DOC.with_name("TEMPLATE_SHIFT_RESULT.json")
DIGEST = "8f7be26c43cf72b9c017ba19eed1938cdb2556556c666f95eb53cfdf0d9b6e88"


def census(tables):
    rows = [v for table in tables.values() for v in table.values()]
    active = [r for r in rows if "diff" in r]
    counts = Counter(
        "zero"
        if min(row["counts"]) == 0
        else "small"
        if min(row["counts"]) < 10
        else "usable"
        for row in rows
    )
    return {
        "services": {k: counts[k] for k in ("zero", "small", "usable")},
        "source": sum(x["n"] for x in t.logs.verified().values()),
        "in_window": sum(sum(x["counts"]) for x in rows),
        "unknown": [sum(x["unknown"][i] for x in active) for i in range(7)],
        "volume": [sum(x["counts"][i] for x in active) for i in range(8)],
        "vanished": sum(x["vanished"] for x in active),
    }


def collect():
    obj = t.verified()
    rpc.verified()
    packet = h.get(rpc.DOC)
    need(h.digest(packet) == rpc.DIGEST)
    joined, refs, plan = rpc.stitch(packet["last"])
    dispatch = {
        k: {
            m: case[m + "L"]["service"] if case[m + "L"]["dispatch"] == "send" else None
            for m in ("T", "M")
        }
        for k, case in joined.items()
    }
    labels = {k: v["service"] for k, v in refs.items()}
    operation = {k: v["operation"] for k, v in plan["rules"].items()}
    results = scorer.score(obj["picks"], labels, dispatch, operation)
    return {
        "sources": [t.DIGEST, rpc.DIGEST, rpc.references.DIGEST],
        "counts": census(obj["tables"]),
        "dispatch": dispatch,
        "labels": labels,
        "operation": operation,
        "results": results,
    }


def verified():
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d == collect())
    return d


if __name__ == "__main__":
    d = verified()
    print(h.encode(d["counts"]))
    print(h.encode(d["results"]["checks"]))
