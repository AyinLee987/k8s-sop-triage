"""Audit the stock frontend's own request clocks vs loopback service timers."""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from statistics import median

from experiments.business import cart_priority_worker as worker
from scripts import paired_cart_priority as hist

LEDGER = Path(__file__).resolve().parents[1] / "docs" / "CART_PRIORITY_TRIAL.json"
SERVICES = {
    "D": "directory",
    "M": "basket",
    "C": "basket",
    "L": "basket",
    "E": "directory",
    "H": None,
}


def require(ok):
    if not ok:
        raise ValueError("incomplete loopback measurement")


def schedule(order):
    require(order in ("forward", "reverse"))
    return [
        (group, i)
        for group in ("HDCLME" if order == "forward" else "EMLCDH")
        for i in range(4)
    ]


def expected(group):
    n = 0 if group == "E" else 5
    steps = [
        ("GetProduct", 0),
        ("GetSupportedCurrencies", None),
        ("GetCart", None),
        ("Convert", None),
        ("ListRecommendations", n),
    ]
    steps.extend(("GetProduct", i + 1) for i in range(n))
    steps.append(("GetAds", None))
    return [["P", name, tag] for name, tag in steps] + [
        ["A", "GetProduct", 0],
        ["A", "AddItem", None],
    ]


def import_batch(raw):
    order = raw["order"]
    visits = [json.loads(line) for line in raw["reader"]]
    require(len(visits) == 25 and visits[-1]["completed"] == order)
    version = visits.pop()["grpc"]
    by_session = defaultdict(list)
    requests = set()
    for line in raw["server"]:
        if not line.startswith("{"):
            continue
        row = json.loads(line)
        if row.get("http.req.path") == "/_healthz" or "http.req.id" not in row:
            continue
        require(
            row.get("message") != "request error"
            and row.get("severity") not in ("error", "fatal", "warning")
        )
        if row["message"] not in ("request started", "request complete"):
            continue
        by_session[row["session"]].append(row)
    require(len(by_session) == len(visits))
    rows = []
    for (group, index), v in zip(schedule(order), visits, strict=True):
        require(v["group"] == group and v["index"] == index)
        require([c[:3] for c in v["calls"]] == expected(group))
        times = []
        messages = by_session.pop(v["visit"])
        require(len(messages) == 4)
        for offset, method, path, status in (
            (0, "GET", "/product/" + worker.ITEM, 200),
            (2, "POST", "/cart", 302),
        ):
            start, end = messages[offset : offset + 2]
            key = start["http.req.id"]
            require(key and key == end["http.req.id"] and key not in requests)
            requests.add(key)
            require(
                start["message"] == "request started"
                and end["message"] == "request complete"
            )
            require(
                all(
                    r["http.req.method"] == method and r["http.req.path"] == path
                    for r in (start, end)
                )
            )
            require(end["http.resp.status"] == status)
            times.append(end["http.resp.took_ms"])
        rows.append([group, index, *times, [c[3] for c in v["calls"]]])
    return {"order": order, "images": raw["images"], "grpc": version, "rows": rows}


def choose(p, a, get_us, add_us):
    stages = []
    if get_us >= 180_000:
        stages.append("directory")
    if add_us >= 180_000:
        stages.append("basket")
    return {
        "absolute": ("directory" if p >= 1000 else "basket") if a >= 180 else None,
        "ratio": hist.pick([3, p * 2], [3, a * 2]),
        "segments": stages[0] if len(stages) == 1 else None,
    }


def audit(batch):
    require(batch["grpc"] == "1.59.2")
    by_group = defaultdict(list)
    for (group, i), row in zip(schedule(batch["order"]), batch["rows"], strict=True):
        name, n, p, a, times = row
        require(
            name == group
            and type(n) is int
            and n == i
            and len(times) == len(expected(group))
        )
        require(all(type(t) is int and t >= 0 for t in (p, a, *times)))
        if n:
            by_group[group].append((p, a, *times[-2:]))
    result = {}
    for name, data in by_group.items():
        medians = list(map(median, zip(*data, strict=True)))
        result[name] = {"medians": medians, "votes": choose(*medians)}
    return result


def compare(batches):
    require([b["order"] for b in batches] == ["forward", "reverse"])
    images = batches[0]["images"]
    require(images == batches[1]["images"] and set(images) == {"reader", "server"})
    for key, service in (("reader", "recommendationservice"), ("server", "frontend")):
        require(
            re.fullmatch(
                r"us-central1-docker\.pkg\.dev/google-samples/microservices-demo/"
                + service
                + "@sha256:[a-f0-9]{64}",
                images[key],
            )
        )
    summaries = [audit(b) for b in batches]
    diff = []
    for summary in summaries:
        for x, y in (("D", "M"), ("C", "E")):
            left = summary[x]["medians"]
            right = summary[y]["medians"]
            diff.append([abs(a - b) for a, b in zip(left[:2], right[:2], strict=True)])
    totals = {}
    for method in ("absolute", "ratio", "segments"):
        active = [
            (item["votes"][method], SERVICES[name])
            for s in summaries
            for name, item in s.items()
            if name != "H"
        ]
        totals[method] = {
            "aligned": sum(v == target for v, target in active),
            "opposite": sum(v is not None and v != target for v, target in active),
            "abstain": sum(v is None for v, _ in active),
            "false_alarm": sum(s["H"]["votes"][method] is not None for s in summaries),
        }
    return {
        "batches": summaries,
        "gaps": diff,
        "near": sum(max(gap) <= 50 for gap in diff),
        "totals": totals,
    }


def previous():
    rows = json.loads(hist.LEDGER.read_text(encoding="utf-8"))
    prior = hist.evaluate(rows)["decisions"]
    result = {}
    for r in rows:
        if not r["slow"]:
            continue
        p, a = r["P"], r["A"]
        absolute = None
        if min(p[0], a[0]) >= 2 and a[1] >= 360:
            absolute = "directory" if p[1] >= 2000 else "basket"
        result[r["run"]] = [absolute, prior[r["run"]]["independent"]]
    return result


def load(root):
    private = [
        json.loads((root / path / "raw.json").read_text(encoding="utf-8"))
        for path in ("forward2", "reverse")
    ]
    require(private[0]["pod"] != private[1]["pod"])
    return [import_batch(p) for p in private]


def emit(batches):
    compare(batches)
    return json.dumps(batches, separators=(",", ":"), sort_keys=True) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    opt = p.add_mutually_exclusive_group()
    opt.add_argument("--emit", type=Path)
    opt.add_argument("--source", type=Path)
    args = p.parse_args()
    if args.emit:
        print(emit(load(args.emit)), end="")
        return
    body = LEDGER.read_text(encoding="utf-8")
    if args.source and emit(load(args.source)) != body:
        raise SystemExit("private sample mismatch")
    print(
        json.dumps(
            {"previous": previous(), **compare(json.loads(body))}, sort_keys=True
        )
    )


if __name__ == "__main__":
    main()
