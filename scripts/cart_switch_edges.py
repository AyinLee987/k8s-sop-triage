"""Ordinal parent edges for public audit. No session, host or absolute application clocks."""

import json
from collections import Counter

from scripts import cart_switch_replay as r

h, need = r.h, r.need
DOC = r.DOC.with_name("CART_SWITCH_PATHS.json")
DIGEST = "f5c3190b76a6c4b4401d9de576af3458044b0725af64d6c79bbe632817ab4351"


def trace(key, method, records):
    """Only project a validated operation. Use per-request local aliases."""
    r.visit(key, method, records)
    (main,) = [s for s in records if s["kind"] == 2]
    aliases = {key[1]: 0}
    for i, s in enumerate(records, 1):
        aliases[s["id"]] = i
    base = main["start"]
    return [
        [
            aliases[s["parent"]],
            s["attrs"].get("rpc.method", method),
            s["start"] - base,
            s["end"] - base,
        ]
        for s in records
    ]


def collect(folder):
    ledger = h.get(folder / "ledger.json")
    raw = h.get(folder / "received-final.json")
    spans = r.index_spans(ledger, raw)
    rows = []
    for i in range(1, 9):
        items = json.loads((folder / f"stage-{i}.json").read_text(encoding="utf8"))[
            "rows"
        ]
        for data in sorted(items, key=lambda item: item["seq"]):
            seq = data["seq"]
            pair = ledger[(i - 1) * r.trial.COUNT + seq]
            record = {"window": i, "seq": seq, "late_ns": data["late_ns"]}
            try:
                values = r.operation(data, pair, spans)
            except (ValueError, KeyError, TypeError):
                record["invalid"] = True
            else:
                record["http_ns"] = [values["post"], values["get"]]
                for (tid, parent), method in zip(pair, r.trial.METHODS, strict=True):
                    record[method] = trace((tid, parent), method, spans[tid])
            rows.append(record)
    return {"source": r.DIGEST, "received": h.digest(raw), "rows": rows}


def inspect(edges, method):
    """Each row is a one-based span. The external parent is zero."""
    parents = [
        (j, a, b)
        for j, (parent, op, a, b) in enumerate(edges, 1)
        if op == method and parent == 0
    ]
    need(len(parents) == 1)
    root, begin, end = parents[0]
    need(begin == 0 and type(end) is int and end > 0)
    calls = sorted(
        [(a, b, op, p) for i, (p, op, a, b) in enumerate(edges, 1) if i != root]
    )
    cursor = 0
    counts = Counter()
    waits = Counter()
    for a, b, op, p in calls:
        need(
            p == root
            and op in r.RPC
            and type(a) is type(b) is int
            and cursor <= a < b <= end
        )
        counts[op] += 1
        waits[op] += b - a
        cursor = b
    if method == "POST":
        need([x[2] for x in calls] == ["GetProduct", "AddItem"])
        return {"add": waits["AddItem"]}
    need(
        method == "GET"
        and [x[2] for x in calls[:3]]
        == ["GetSupportedCurrencies", "GetCart", "ListRecommendations"]
    )
    need(
        counts["GetCart"] == counts["ListRecommendations"] == counts["GetQuote"] == 1
        and counts["GetProduct"] >= 2
        and not counts["AddItem"]
    )
    return {"read": waits["GetCart"], "recommend": waits["ListRecommendations"]}


def check(obj, measurements):
    need(obj["received"] == measurements["trace_seal"])
    n = r.trial.COUNT
    rows = obj["rows"]
    need(len(rows) == n * 8)
    for pos, window in enumerate(measurements["windows"]):
        matched = []
        faults = Counter()
        for j, row in enumerate(rows[pos * n : (pos + 1) * n], 1):
            need((row["window"], row["seq"]) == (pos + 1, j))
            if not 0 <= row["late_ns"] <= r.old.LATE:
                faults["late"] += 1
            if row.get("invalid"):
                faults["invalid"] += 1
                continue
            a, b = row["http_ns"]
            matched.append(
                {
                    "post": a,
                    "get": b,
                    "elapsed": a + b,
                    **inspect(row["POST"], "POST"),
                    **inspect(row["GET"], "GET"),
                }
            )
        need(matched == window["rows"])
        need(
            all(faults[k] == window["problems"].get(k, 0) for k in ("invalid", "late"))
        )
    return rows


def verified():
    obj = h.get(DOC)
    r.verified()
    need(h.digest(obj) == DIGEST and obj["source"] == r.DIGEST)
    return check(obj, h.get(r.DOC))
