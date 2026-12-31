"""R435. Rank the same positive version candidates at one fixed cut per case."""

from fractions import Fraction

from scripts import omitted_cpu_result as snapshot
from scripts import quota_field_result as holmes

t, h, need = holmes.t, holmes.h, holmes.need
DOC = t.DOC.with_name("QUOTA_MATCHED.json")
DIGEST = "07eedec4ab72636697b68911971c1550f2fff7fa5f80d8f8d084f5cc40b1abcf"


def decision(items, ranked):
    if not items:
        return [None, "empty"]
    if not ranked:
        return [next(iter(items)), "ok"] if len(items) == 1 else [None, "multiple"]
    if any(v["ratio"] is None for v in items.values()):
        return [None, "conflict"]
    if len({v["span"] for v in items.values()}) != 1:
        return [None, "duration"]
    ratios = {k: Fraction(v["ratio"]) for k, v in items.items()}
    best = max(ratios.values())
    winners = [k for k, v in ratios.items() if v == best]
    return [winners[0], "ok"] if len(winners) == 1 else [None, "tie"]


def choices(entries, turn, later=False):
    out = {"cut": turn, "later_A": later, "pool": entries}
    for a in "AB":
        pool = {k: v for k, v in entries.items() if a == "B" or v["drop"]}
        for r in (False, True):
            out[a + ("r" if r else "u")] = decision(pool, r)
    return out


def old_reading(readings, turn, name, version):
    hits = [
        (pos[2], n, d, w)
        for pos, k, v, n, d, w in readings
        if k == name and v == version and pos[2] <= turn and n and d
    ]
    last = max(x[0] for x in hits)
    relevant = {(Fraction(n, d), w) for batch, n, d, w in hits if batch == last}
    if len(relevant) != 1:
        return {"batch": last, "ratio": None, "span": None}
    [(v, w)] = relevant
    return {"batch": last, "ratio": str(v), "span": w}


def early(cases, inputs):
    results = {}
    for k, row in cases.items():
        a, b = (row["strict"][arm] for arm in "AB")
        turn = b["visible"]
        items = {}
        if turn is not None:
            records = inputs[k]
            for name, origin in b["first"].items():
                fields = [r for r in records["rs"] if r[1] == name and r[0][2] <= turn]
                state, item = t.versions(fields, "A")
                need(state in ("adjacent", "no_drop"))
                if item:
                    need(item["version"] == origin["version"])
                reading = old_reading(
                    records["readings"], turn, name, origin["version"]
                )
                items[name] = dict(reading, drop=bool(item))
        later = a["visible"] is not None and a["visible"] != turn
        need(not later or a["visible"] > turn)
        results[k] = choices(items, turn, later)
        if not later:
            need(results[k]["Au"][0] == a["selected"])
        need(results[k]["Bu"][0] == b["selected"])
    return results


def recent(pack, metrics):
    result = {}
    for k, rows in pack["cases"].items():
        options = {}
        windows = {v["service"]: v["endpoints_ms"] for v in metrics[k]["rows"]}
        for name, r in rows.items():
            if r["D"] is not None and r["T"]:
                options[name] = {
                    "drop": r["D"],
                    "span": "ticket",
                    "window": windows[name],
                    "ratio": str(Fraction(r["hits"], r["periods"])),
                }
        chosen = choices(options, pack["when"][k]["ready_request"])
        chosen["mixed_window"] = len({tuple(v["window"]) for v in options.values()}) > 1
        result[k] = chosen
    return result


def collect():
    x = holmes.t.verified()["cases"]
    y = snapshot.t.verified()
    return {
        "inputs": [holmes.t.DIGEST, snapshot.t.DIGEST],
        "history": early(x, t.source.verified()),
        "snapshot": recent(y, snapshot.t.counters.verified()),
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data
