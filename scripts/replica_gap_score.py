"""Evaluate pre-registered follow-up opportunities, never fill in unknown counts."""

from collections import Counter

from scripts import quota_roster_score as prior
from scripts import replica_gap as gap

h, require = gap.h, gap.require
DOC = gap.DOC.with_name("REPLICA_GAP_SCORE.json")
DIGEST = "85d0bfcddce8c0b6bdf7438ef7f7a9f59e00fb8a4cba62632310463a6960acd2"


def frequencies(xs):
    return dict(sorted(Counter(xs).items()))


def summary(meta, cases, truth):
    requests = {(k, q["pos"][0]): q for k, group in meta.items() for q in group}
    first = {
        (k, name): row for k, c in cases.items() for name, row in c["history"].items()
    }
    edited = {
        (k, name): one["first"]["add_column"]
        for (k, name), one in first.items()
        if one["first"]["add_column"] is not None
    }
    keys = sorted({(k, j) for (k, _), j in edited.items()})
    pending = {(k, s) for (k, s), x in first.items() if x["first"]["counts"] < 2}
    missing = {(k, s) for k, s in pending if first[k, s]["complete"] is None}

    def coverage(names):
        return {
            "services": len(names),
            "traces": len({k for k, _ in names}),
            "labels": frequencies(prior.result(name, truth[k]) for k, name in names),
        }

    return {
        "queries": len(requests),
        "rows": sum(q["rows"] for q in requests.values()),
        "filter_only": sum(q["filter_only"] for q in requests.values()),
        "unparsed": sum(q["unparsed"] for q in requests.values()),
        "returned_without_value": sum(
            q["rows"] - q["counts"] for q in requests.values() if q["columns"]
        ),
        "projections": frequencies(x["first"]["projection"] for x in first.values()),
        "seen": coverage(first),
        "partial": sum(x["first"]["counts"] == 1 for x in first.values()),
        "pending": coverage(pending),
        "filled": coverage(pending - missing),
        "missing": coverage(missing),
        "same_query": {
            "ids": [[k, j] for k, j in keys],
            "traces": len({k for k, _ in keys}),
            "rows": sum(requests[key]["rows"] for key in keys),
            "prior": sum(
                first[k, s]["first"]["counts_visible"] is not None
                and first[k, s]["first"]["counts_visible"] < first[k, s]["at"]
                for k, s in edited
            ),
            "pending_queries": len(
                {(k, j) for (k, s), j in edited.items() if (k, s) in pending}
            ),
            "pending_rows": sum(
                requests[key]["rows"]
                for key in {(k, j) for (k, s), j in edited.items() if (k, s) in pending}
            ),
            "first": coverage(edited),
            "pending": coverage(edited.keys() & pending),
            "missing": coverage(edited.keys() & missing),
        },
    }


def evaluate(cases, truth, original, data, mode):
    rows = {}
    ties = []
    for k, d in cases.items():
        pick = d["choices"][mode]
        if pick is None:
            continue
        name = pick["selected"]
        if not name:
            ties.append(k)
            continue
        at = pick["at"]
        slot = d["history"][name]
        evidence = pick["candidates"][name]
        end = slot["complete"]
        require(end is None or end > at)
        baseline = original[k]["choices"]["paired"]
        rows[k] = {
            "service": name,
            "result": prior.result(name, truth[k]),
            "at": at,
            "remaining": data[k]["turns"] - at,
            "ids": slot["first"]["calls"],
            "inline": slot["first"]["add_column"],
            "by_time_only": evidence["order"] == "created",
            "old_seen": evidence["old_seen"],
            "baseline": baseline["selected"] if baseline else None,
            "later": end - at if end is not None else None,
        }
    return {
        "requests": len(rows),
        "ties": sorted(ties),
        "rows": rows,
        "outcomes": frequencies(r["result"] for r in rows.values()),
        "inline": sum(r["inline"] is not None for r in rows.values()),
        "overlap": sum(r["service"] == r["baseline"] for r in rows.values()),
        "other_baseline": sum(
            r["baseline"] not in (None, r["service"]) for r in rows.values()
        ),
        "naturally_completed": sum(r["later"] is not None for r in rows.values()),
        "missed": sorted(k for k, r in rows.items() if r["result"] == "missed_item"),
        "new_missed": sorted(
            k
            for k, r in rows.items()
            if r["result"] == "missed_item"
            and r["service"] != r["baseline"]
            and r["remaining"] > 0
        ),
    }


def replay():
    plan = gap.verified()
    data = gap.src.verified()
    truth = prior.old.verified()["truth"]
    original = gap.signal.verified()
    cases = plan["cases"]
    require(cases.keys() == truth.keys() == original.keys() == data.keys())
    return {
        "sources": [gap.DIGEST, prior.old.DIGEST, gap.signal.DIGEST],
        "summary": summary(plan["requests"], cases, truth),
        "baseline": frequencies(
            prior.result((r["choices"]["paired"] or {}).get("selected"), truth[k])
            for k, r in original.items()
        ),
        "methods": {m: evaluate(cases, truth, original, data, m) for m in gap.MODES},
    }


def verified():
    obj = h.get(DOC)
    require(h.digest(obj) == DIGEST and obj == replay())
    return obj


if __name__ == "__main__":
    out = verified()
    print(h.encode(out["summary"]))
    for m, a in out["methods"].items():
        print(m, h.encode({k: v for k, v in a.items() if k != "rows"}))
