"""R378. Hold the full population of HTTP operations fixed and bound missing RPCs."""

from collections import Counter
from statistics import median

from scripts import cart_switch_edges as edges

r = edges.r
h, need, grade = r.h, r.need, r.grade
DOC = edges.DOC.with_name("CART_SWITCH_HTTP.json")
DIGEST = "653985e09f280281f898c3ac0154d5dd5a85340a2d124e639a5d278862d1bf45"


def client(row):
    need(row["post"] == 302 and row["get"] == 200 and row["error"] is None)
    need(row["item"] is True and row["recommendations"] is True)
    values = [row[k + "_ns"] for k in grade.OUTER]
    need(all(type(x) is int and 0 < x < 30 * 10**9 for x in values))
    need(values[0] + values[1] == values[2])
    return values


def collect(folder):
    paths = edges.verified()
    measurements = h.get(r.DOC)
    ledger = h.get(folder / "ledger.json")
    source = h.get(folder / "received-final.json")
    need(h.digest(source) == measurements["trace_seal"])
    spans = r.index_spans(ledger, source)
    result = []
    for index, w in enumerate(measurements["windows"], 1):
        raw = h.get(folder / f"stage-{index}.json")
        need(h.digest(raw) == w["receipt"])
        rows = sorted(raw["rows"], key=lambda item: item["seq"])
        need([v["seq"] for v in rows] == list(range(1, 25)))
        for seq, row in enumerate(rows, 1):
            i = (index - 1) * 24 + seq
            item = paths[i - 1]
            need(
                (item["window"], item["seq"], item["late_ns"])
                == (index, seq, row["late_ns"])
            )
            timing = client(row)
            if not item.get("invalid"):
                need(timing[:2] == item["http_ns"])
            # Preserve only the relative clock conflict, not an identifier or wall time.
            conflicts = []
            for (key, up), verb in zip(ledger[i], r.trial.METHODS, strict=True):
                records = spans[key]
                parents = [s for s in records if s["kind"] == 2 and s["parent"] == up]
                if len(parents) != 1:
                    continue
                main = parents[0]
                for s in records:
                    if (
                        s["kind"] == 3
                        and s["parent"] == main["id"]
                        and (s["start"] < main["start"] or s["end"] > main["end"])
                    ):
                        op = s["attrs"].get("rpc.method")
                        need(op in r.RPC)
                        conflicts.append(
                            [
                                verb,
                                op,
                                s["start"] - main["start"],
                                s["end"] - main["start"],
                                main["end"] - main["start"],
                            ]
                        )
            need(not conflicts or item.get("invalid"))
            result.append([*timing, conflicts])
    need(len(result) == 192)
    return {"source": edges.DIGEST, "observations": result}


def limits(observed, n=24):
    """Unknown nonnegative values can occupy either extreme of the sample."""
    need(type(n) is int and n == 24 and len(observed) <= n)
    need(all(type(v) is int and v >= 0 for v in observed))
    values = sorted(observed)
    low = [0] * (n - len(values)) + values
    return {
        "median": [median(low), median(values[11:13]) if len(values) >= 13 else None],
        "p95": [low[22], values[22] if len(values) >= 23 else None],
    }


def delta(a, b):
    lo = a[0] - b[1] if b[1] is not None else None
    hi = a[1] - b[0] if a[1] is not None else None
    need(lo is None or hi is None or lo <= hi)
    return [lo, hi]


def state(interval):
    a, b = interval
    if a is not None and a >= grade.THRESHOLD_NS:
        return "yes"
    if b is not None and b < grade.THRESHOLD_NS:
        return "no"
    return "unknown"


def window(paths, observations, stage):
    need(len(paths) == len(observations) == 24)
    times = []
    missing = Counter()
    dropped = []
    for j, (rec, (post, get, elapsed, conflicts)) in enumerate(
        zip(paths, observations, strict=True), 1
    ):
        need(rec["window"] == stage and rec["seq"] == j and post + get == elapsed)
        if rec.get("invalid"):
            missing["order" if conflicts else "primary_other"] += 1
            dropped.append(j)
            continue
        need(rec["http_ns"] == [post, get] and not conflicts)
        add = edges.inspect(rec["POST"], "POST")["add"]
        page = edges.inspect(rec["GET"], "GET")
        if add > post or page["read"] + page["recommend"] > get:
            missing["exceeds_http"] += 1
            dropped.append(j)
            continue
        times.append(add + page["read"])
    outer = {}
    for col, metric in enumerate(grade.OUTER):
        values = [row[col] for row in observations]
        need(all(type(t) is int and t > 0 for t in values))
        outer[metric] = {"median": median(values), "p95": sorted(values)[22]}
    return {
        "stage": stage,
        "arm": grade.ORDER[stage - 1],
        "http": outer,
        "unknown": dict(missing),
        "omitted": dropped,
        "cart": limits(times),
    }


def pair(a, b):
    if a["arm"] == "B":
        a, b = b, a
    need(a["arm"] == "A" and b["arm"] == "B")
    cart = {k: delta(a["cart"][k], b["cart"][k]) for k in ("median", "p95")}
    outer = {
        key: {k: a["http"][key][k] - b["http"][key][k] for k in cart}
        for key in grade.OUTER
    }
    lo, hi = cart["median"]
    reverse = state([None if hi is None else -hi, None if lo is None else -lo])
    gain = state(cart["median"])
    return {
        "stages": [a["stage"], b["stage"]],
        "cart": cart,
        "http": outer,
        "gain": gain,
        "reverse": reverse,
        "hidden": gain
        if all(x["median"] < grade.THRESHOLD_NS for x in outer.values())
        else "no",
    }


def report(paths, observations):
    need(len(paths) == len(observations) == 192)
    windows = [
        window(paths[j : j + 24], observations[j : j + 24], j // 24 + 1)
        for j in range(0, 192, 24)
    ]
    pairs = [pair(windows[j], windows[j + 1]) for j in range(0, 8, 2)]
    return {
        "windows": windows,
        "pairs": pairs,
        "counts": {
            k: dict(Counter(p[k] for p in pairs)) for k in ("gain", "reverse", "hidden")
        },
    }


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["source"] == edges.DIGEST)
    return report(edges.verified(), obj["observations"])


if __name__ == "__main__":
    print(h.encode(verified()))
