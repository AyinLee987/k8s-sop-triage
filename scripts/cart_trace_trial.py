"""Replay paired gRPC client clocks from opt-in stock frontend traces."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from scripts import cart_priority_trial
from scripts.cart_clock_bounds import judge

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "CART_TRACE_TRIAL.json"
SERVICES = ("hipstershop.ProductCatalogService", "hipstershop.CartService")
METHODS = ("GetProduct", "AddItem")
LAG = 180_000_000
MASKS = {
    "http": (False, False),
    "get": (True, False),
    "add": (False, True),
    "both": (True, True),
}


def require(condition):
    if not condition:
        raise ValueError("inconsistent trace")


def schedule(order):
    require(order in ("forward", "reverse"))
    return [("H", 0)] + [
        (k, i)
        for k in ("TGHBA" if order == "forward" else "ABHGT")
        for i in range(1, 4)
    ]


def valid(key, n=16):
    return (
        isinstance(key, str)
        and re.fullmatch(f"[0-9a-f]{{{n}}}", key) is not None
        and key != "0" * n
    )


def verify_visit(visit, spans, front):
    """Require the caller, HTTP scope and both stub receipts to agree."""
    tid = visit["trace"]
    root = visit["parent"]
    require(
        valid(tid, 32)
        and valid(root)
        and visit["code"] == 302
        and visit["redirect"] is True
    )
    require(
        len(front) == 2
        and [f["message"] for f in front] == ["request started", "request complete"]
    )
    require(
        all(
            f["http.req.path"] == "/cart"
            and f["http.req.method"] == "POST"
            and f["session"] == visit["visit"]
            and f["http.req.id"] == front[0]["http.req.id"]
            for f in front
        )
    )
    require(front[-1]["http.resp.status"] == 302)
    require(len(spans) == 3 and len({root, *(s["id"] for s in spans)}) == 4)
    for s in spans:
        require(
            s["service"] == "frontend"
            and s["trace"] == tid
            and valid(s["id"])
            and s["lost"] == 0
            and s["status"] == 0
            and 0 < s["start"] < s["end"]
        )
    by_name = {s["name"]: s for s in spans}
    http = by_name["frontend"]
    require(
        http["kind"] == 2
        and http["parent"] == root
        and http["attrs"]
        == {"http.method": "POST", "http.target": "/cart", "http.status_code": 302}
    )
    children = []
    handler = []
    previous = http["start"]
    for service, method, record in zip(
        SERVICES, METHODS, visit["observed"], strict=True
    ):
        c = by_name[service + "/" + method]
        require(
            c["kind"] == 3
            and c["parent"] == http["id"]
            and c["attrs"]
            == {
                "rpc.method": method,
                "rpc.service": service,
                "rpc.system": "grpc",
                "rpc.grpc.status_code": 0,
            }
        )
        require(previous <= c["start"] and c["end"] <= http["end"])
        previous = c["end"]
        require(record[0] == method and record[1] == [f"00-{tid}-{c['id']}-01"])
        handler.append(record[2])
        children.append(c)
    return [
        front[-1]["http.resp.took_ms"],
        http["end"] - http["start"],
        *[c["end"] - c["start"] for c in children],
        children[0]["start"] - http["start"],
        visit["paused"],
        *handler,
    ]


def import_batch(raw):
    order = raw["order"]
    reader = [json.loads(x) for x in raw["reader"]]
    end = reader.pop()
    require(end["completed"] == order and end["grpc"] == "1.59.2")
    visits = [v for v in reader if "visit" in v]
    require(
        len({v["trace"] for v in visits}) == len({v["visit"] for v in visits}) == 16
    )
    spans = defaultdict(list)
    for r in reader:
        if "span" in r:
            s = r["span"]
            require(1 <= s["batch"] <= end["batches"])
            spans[s["trace"]].append(s)
    require(set(spans) <= {v["trace"] for v in visits})
    front = defaultdict(list)
    ids = set()
    for line in raw["server"]:
        if not line.startswith("{"):
            continue
        row = json.loads(line)
        if row.get("http.req.path") == "/_healthz" or "http.req.id" not in row:
            continue
        if row["message"] == "request started":
            require(row["http.req.id"] not in ids)
            ids.add(row["http.req.id"])
        if row["message"] in ("request started", "request complete", "request error"):
            front[row["session"]].append(row)
    result = []
    errors = Counter()
    for (k, i), v in zip(schedule(order), visits, strict=True):
        require((k, i) == (v["condition"], v["index"]))
        observed = spans[v["trace"]]
        if len(observed) != 3:
            errors["missing" if len(observed) < 3 else "extra"] += 1
            clocks = None
        elif len({s["id"] for s in observed}) != 3:
            errors["duplicate"] += 1
            clocks = None
        elif len(v["observed"]) > 2:
            errors["extra_calls"] += 1
            clocks = None
        else:
            try:
                clocks = verify_visit(v, observed, front[v["visit"]])
            except (ValueError, TypeError, KeyError, IndexError):
                errors["mismatch"] += 1
                clocks = None
        result.append([k, i, clocks])
    return {
        "order": order,
        "images": raw["images"],
        "sink": end,
        "rows": result,
        "issues": dict(errors),
    }


def project(total, durations, mask, bounds):
    return judge(
        total,
        *[
            v if available else None
            for v, available in zip(durations, mask, strict=True)
        ],
        bounds=bounds,
    )


def audit(batches):
    require([b["order"] for b in batches] == ["forward", "reverse"])
    images = json.loads(cart_priority_trial.LEDGER.read_text(encoding="utf-8"))[0][
        "images"
    ]
    totals = Counter()
    scores = defaultdict(Counter)
    by_group = defaultdict(list)
    for b in batches:
        sink = b["sink"]
        require(
            b["images"] == images
            and sink["completed"] == b["order"]
            and sink["grpc"] == "1.59.2"
        )
        for key in ("batches", "exports", "foreign"):
            require(type(sink[key]) is int and sink[key] >= 0)
            totals[key] += sink[key]
        require(sum(r[2] is None for r in b["rows"]) == sum(b["issues"].values()))
        for (condition, i), row in zip(schedule(b["order"]), b["rows"], strict=True):
            k, n, times = row
            require(n == i and k == condition)
            if i:
                totals["planned"] += 1
            if times is None:
                totals["unusable" if i else "warm_miss"] += 1
                continue
            ms, total, g, a, before, pause, stub_g, stub_a = times
            require(all(type(t) is int and t >= 0 for t in times))
            require(min(total, g, a, stub_g, stub_a) > 0 and before + g + a <= total)
            require(ms * 1_000_000 <= total)
            if not i:
                continue
            totals["complete"] += 1
            if k == "T":
                totals["upload"] += 1
                totals["inside"] += min(pause, before) >= 350_000_000
            target = (g >= LAG, a >= LAG)
            totals["timing_disagreement"] += sum(
                x != y
                for x, y in zip(target, (stub_g >= LAG, stub_a >= LAG), strict=True)
            )
            totals["fixture_disagreement"] += target != (k in "GB", k in "AB")
            by_group[k].append([total, g, a, before])
            for bound in (False, True):
                for label, mask in MASKS.items():
                    verdict = project(total, (g, a), mask, bound)
                    stats = scores[("bound_" if bound else "seen_") + label]
                    stats["both"] += int(None not in verdict)
                    stats["unknown_calls"] += verdict.count(None)
                    stats["wrong_calls"] += sum(
                        x is not None and x != y
                        for x, y in zip(verdict, target, strict=True)
                    )
    return {
        "totals": totals,
        "scores": scores,
        "ranges": {
            k: [[min(col), max(col)] for col in zip(*vals, strict=True)]
            for k, vals in by_group.items()
        },
    }


def load(root):
    raw = [
        json.loads((root / o / "raw.json").read_text(encoding="utf-8"))
        for o in ("forward", "reverse")
    ]
    require(raw[0]["pod"] != raw[1]["pod"])
    return [import_batch(x) for x in raw]


def emit(batches):
    audit(batches)
    return json.dumps(batches, separators=(",", ":"), sort_keys=True) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    opts = p.add_mutually_exclusive_group()
    opts.add_argument("--emit", type=Path)
    opts.add_argument("--source", type=Path)
    args = p.parse_args()
    if args.emit:
        print(emit(load(args.emit)), end="")
        return
    body = LEDGER.read_text(encoding="utf-8")
    if args.source and emit(load(args.source)) != body:
        raise SystemExit("private sample mismatch")
    print(json.dumps(audit(json.loads(body)), sort_keys=True))


if __name__ == "__main__":
    main()
