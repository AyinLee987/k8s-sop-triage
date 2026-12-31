"""R377. Match the registered HTTP roots and direct gRPC client calls, fail closed."""

import json
from collections import Counter, defaultdict

from experiments.business import cart_switch as trial
from scripts import cart_limit_replay as old
from scripts import cart_switch_score as grade

h, need = old.h, old.require
valid = trial.valid
DOC = old.FILE.with_name("CART_SWITCH.json")
DIGEST = "b2fe733190de01578a640a2bc1c63a8130d7e5328930142d34426d7a36f492cb"
RPC = {
    "GetProduct": "ProductCatalogService",
    "AddItem": "CartService",
    "GetCart": "CartService",
    "ListRecommendations": "RecommendationService",
    "GetSupportedCurrencies": "CurrencyService",
    "GetQuote": "ShippingService",
    "Convert": "CurrencyService",
    "GetAds": "AdService",
}


def index_spans(ledger, spans):
    trial.verify(ledger)
    keys = {tid for pair in ledger for tid, _ in pair}
    by = defaultdict(list)
    for span in spans:
        need(span["trace"] in keys)
        by[span["trace"]].append(span)
    return by


def visit(key, method, records):
    tid, up = key
    need(valid(tid, 32) and valid(up) and method in trial.METHODS)
    need(len({up, *(r["id"] for r in records)}) == 1 + len(records))
    for r in records:
        need(
            r["service"] == "frontend"
            and r["trace"] == tid
            and valid(r["id"])
            and r["lost"] == 0
        )
        need(type(r["start"]) is type(r["end"]) is int and 0 < r["start"] < r["end"])
        need(r["kind"] in (2, 3) and r["status"] == 0)
    mains = [r for r in records if r["kind"] == 2]
    need(len(mains) == 1)
    main = mains[0]
    need(main["parent"] == up and main["name"] == "frontend")
    need(
        main["attrs"]
        == {
            "http.method": method,
            "http.target": "/cart",
            "http.status_code": 302 if method == "POST" else 200,
        }
    )
    children = sorted([r for r in records if r["kind"] == 3], key=lambda s: s["start"])
    right = main["start"]
    waits = defaultdict(list)
    for span in children:
        need(
            span["parent"] == main["id"]
            and right <= span["start"]
            and span["end"] <= main["end"]
        )
        right = span["end"]
        op = span["attrs"].get("rpc.method")
        need(op in RPC)
        service = "hipstershop." + RPC[op]
        need(span["name"] == service + "/" + op)
        need(
            span["attrs"]
            == {
                "rpc.method": op,
                "rpc.service": service,
                "rpc.grpc.status_code": 0,
                "rpc.system": "grpc",
            }
        )
        waits[op].append(span["end"] - span["start"])
    order = [s["attrs"]["rpc.method"] for s in children]
    if method == "POST":
        need(order == ["GetProduct", "AddItem"])
        return {"add": waits["AddItem"][0]}
    need(order[:3] == ["GetSupportedCurrencies", "GetCart", "ListRecommendations"])
    need(
        len(waits["GetCart"]) == len(waits["ListRecommendations"]) == 1
        and not waits["AddItem"]
    )
    need(len(waits["GetQuote"]) == 1 and len(waits["GetProduct"]) >= 2)
    return {"read": waits["GetCart"][0], "recommend": waits["ListRecommendations"][0]}


def operation(row, keys, spans):
    need(
        row["post"] == 302
        and row["get"] == 200
        and row["error"] is None
        and row["recommendations"] is row["item"] is True
    )
    timings = {k: row[k + "_ns"] for k in grade.OUTER}
    need(all(type(v) is int and 0 < v < 30 * 10**9 for v in timings.values()))
    need(timings["post"] + timings["get"] == timings["elapsed"])
    for key, method in zip(keys, trial.METHODS, strict=True):
        timings.update(visit(key, method, spans.get(key[0], [])))
    return timings


def counters(raw, arm):
    start, first, _ = raw
    series = []
    for point in raw:
        health = point["health"].copy()
        epoch = health.pop("epoch")
        need(epoch == start["health"]["epoch"])
        series.append(
            {
                **point,
                "health": health,
                "start": point["start"] - start["start"],
                "stop": point["stop"] - start["start"],
            }
        )
        old.check_reading(series[-1], "30m" if arm == "A" else "300m")
    warm = old.difference(*series[:2])
    load = old.difference(*series[1:])
    need(first["start"] - start["stop"] >= 10 * 10**9)
    return {"warm": warm, "load": load}


def observation(folder, ledger, index, spans):
    data = h.get(folder / f"stage-{index}.json")
    expected = grade.ORDER[index - 1] if index else "A"
    need((data["arm"], data["index"]) == (expected, index))
    rows = sorted(data["rows"], key=lambda r: r["seq"])
    client = [
        json.loads(v)
        for v in (folder / f"raw-{index}.txt").read_text(encoding="utf8").splitlines()
    ]
    need(data["rows"] == client)
    n = trial.COUNT if index else 1
    need([r["seq"] for r in rows] == list(range(1, n + 1)))
    traffic = 0
    if index:
        raw = h.get(folder / f"aggregate-{index}.json")
        for lines, sample in zip(raw, data["background"], strict=True):
            need(
                old.timing.counters(lines) == sample["totals"]
                and sample["seen"] < trial.COUNT
            )
        traffic = old.timing.inside(*data["background"])
    readings = counters(data["readings"], expected)
    faults = Counter()
    if any(v["drops"] or not v["packets"] for v in readings.values()):
        faults["queue"] += 1
    timings = []
    offset = 1 + (index - 1) * n if index else 0
    for j, row in enumerate(rows):
        if not (type(row["late_ns"]) is int and 0 <= row["late_ns"] <= old.LATE):
            faults["late"] += 1
        try:
            timings.append(operation(row, ledger[offset + j], spans))
        except (ValueError, KeyError, TypeError):
            faults["invalid"] += 1
    return {
        "arm": expected,
        "attempts": n,
        "rows": timings,
        "problems": dict(faults),
        "max_late_ns": max(r["late_ns"] for r in rows),
        "background": traffic,
        "counts": readings,
        "receipt": h.digest(data),
    }


def preflight(folder):
    """A complete, separate operation before the first measured window."""
    ledger = h.get(folder / "ledger.json")
    batch = h.get(folder / "received-0.json")
    records = index_spans(ledger, batch)
    need(records.keys() == {tid for tid, _ in ledger[0]})
    check = observation(folder, ledger, 0, records)
    need(not check["problems"] and len(check["rows"]) == 1)
    return h.digest(batch)


def project(folder):
    stamp = preflight(folder)
    need((folder / "allow").read_text() == stamp)
    checks = h.get(folder / "controls.json")
    baseline, confirm = [checks[x] for x in ("before", "confirm")]
    need(baseline["products"] > 0 and confirm["slow"] >= 15)
    proof = (folder / "progress").read_text(encoding="utf8").splitlines()
    phases = [line.partition(" ")[2] for line in proof]
    need(
        phases[-4:]
        == ["finished", "delay False", "namespace removed", "source verified"]
    )
    need(phases.count("delay True") == 1 and phases.count("delay False") == 1)
    need(
        [a for a in phases if a.startswith("rolled ")]
        == ["rolled " + n for n in trial.copy.ORDER]
    )
    ledger = h.get(folder / "ledger.json")
    all_spans = h.get(folder / "received-final.json")
    spans = index_spans(ledger, all_spans)
    counts = []
    for i in range(9):
        part = h.get(folder / f"received-{i}.json")
        need(part == all_spans[: len(part)])
        counts.append(len(part))
    need(counts == sorted(counts))
    windows = [observation(folder, ledger, i, spans) for i in range(1, 9)]
    # Exclude the preflight from all treatment comparisons.
    need(observation(folder, ledger, 0, spans)["problems"] == {})
    return {
        "proof": h.digest([phases, checks, ledger]),
        "orders": len(ledger) - 1,
        "traces": len(spans),
        "received": counts,
        "final_spans": len(all_spans),
        "trace_seal": h.digest(all_spans),
        "preflight": stamp,
        "baseline": [baseline["total"], baseline["slow"], baseline["failed"]],
        "confirmed": [confirm["total"], confirm["slow"], confirm["failed"]],
        "windows": windows,
    }


def score(obj):
    rows = []
    for item in obj["windows"]:
        traffic = item["background"]
        complete = (
            item["attempts"] == len(item["rows"]) == trial.COUNT
            and not item["problems"]
            and 0 <= item["max_late_ns"] <= old.LATE
            and all(
                not point["drops"] and point["packets"]
                for point in item["counts"].values()
            )
        )
        rows.append(
            {
                "arm": item["arm"],
                "rows": item["rows"],
                "valid": bool(complete),
                "rate": traffic["count"] * 10**9 / traffic["span_ns"],
            }
        )
    result = grade.score(rows)
    if result["eligible"]:
        need(
            obj["traces"] == 2 * (1 + obj["orders"])
            and obj["orders"] == 8 * trial.COUNT
        )
    return result


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST)
    return score(obj)


if __name__ == "__main__":
    print(h.encode(verified()))
