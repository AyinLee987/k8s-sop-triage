"""R442. Look back by interval intersection without using the proxy's start to select."""

from collections import Counter

from scripts import stall_history as t

h, need, MS = t.h, t.need, t.MS
DOC = t.DOC.with_name("PROBE_OVERLAP.json")
DIGEST = "95e1f07e5021d76f6bfe88ec91af242e2c06dc9aef788ec29f76e9899d671094"
METHODS = ("tail", "forward", "all", "lower", "shift", "launched")


def intersects(a, b, c, d):
    return max(0, min(b, d) - max(a, c))


def tail(probes, end, grace):
    """Select using only probe intervals and end time, clipping before subtraction."""
    left = end - 150 * MS
    return [
        i
        for i, a, b in probes
        if b <= end + grace * MS and intersects(a, b, left, end) >= 100 * MS
    ]


def check(probes, c, r, grace):
    samples = [(i, a, b) for i, (_, a, b) in enumerate(probes, 1) if a is not None]
    x, y, z = c["call"], c["sent"], c["end"]
    cutoff = z + grace * MS
    delay = round(r["control_ms"] * MS)
    clip = z - 400 * MS
    view = {
        "tail": tail(samples, z, grace),
        "forward": [],
        "all": [],
        "lower": [],
        "shift": [] if clip >= 150 * MS else None,
        "launched": [],
    }
    for i, a, b in samples:
        if b > cutoff:
            continue
        whole = intersects(a, b, x, z)
        if whole >= 100 * MS:
            view["all"].append(i)
        if whole - delay >= 100 * MS:
            view["lower"].append(i)
        if intersects(a, b, y, z) >= 100 * MS:
            view["forward"].append(i)
        if y <= a < z and b - a >= 100 * MS:
            view["launched"].append(i)
        if (
            view["shift"] is not None
            and intersects(a, b, clip - 150 * MS, clip) >= 100 * MS
        ):
            view["shift"].append(i)
    earlier = [i for i in view["tail"] if probes[i - 1][1] < y]
    verified = sorted(set(earlier) & set(view["forward"]))
    return {**view, "early": earlier, "early_verified": verified}


def tally(cases):
    counts = Counter()
    uses = Counter()
    for i, row in enumerate(cases):
        counts["n"] += 1
        for m in METHODS:
            counts[m] += bool(row[m])
        counts["eligible_shift"] += row["shift"] is not None
        counts["paired_tail"] += bool(row["tail"]) and row["shift"] is not None
        counts["early"] += bool(row["early"])
        counts["later"] += bool(set(row["tail"]) - set(row["early"]))
        counts["gain"] += bool(row["tail"]) and not row["launched"]
        counts["loss"] += bool(row["launched"]) and not row["tail"]
        counts["checked_gain"] += bool(row["early_verified"]) and not row["launched"]
        counts["tail_verified"] += bool(set(row["tail"]) & set(row["forward"]))
        uses.update((row["window"], p) for p in row["tail"])
    return {
        **counts,
        "distinct_pings": len(uses),
        "max_bills": max(uses.values(), default=0),
    }


def calculate(data, key, grace):
    rows = data["control_group"]["rows"]
    items = []
    for i, (c, r) in enumerate(zip(data["calls"], rows, strict=True)):
        probes = data["periods"][i // 4][key]
        evidence = check(probes, c, r, grace)
        items.append({"seq": i + 1, "window": i // 4 + 1, "arm": r["arm"], **evidence})
    summary = {a: tally([x for x in items if x["arm"] == a]) for a in "HAB"}
    for a in summary:
        need(
            summary[a]["launched"] == data["totals"][str(grace)][key][a].get("slow", 0)
        )
    windows = [
        tally(items[i : i + 4])
        for i in range(0, len(items), 4)
        if items[i]["arm"] == "B"
    ]
    return {"cases": items, "summary": summary, "windows": windows}


def collect():
    data = t.verified()["formal"]
    need(data["quality"])
    results = {
        f: {str(g): calculate(data, f, g) for g in t.BUDGETS} for f in ("100", "1000")
    }
    main = results["100"]["500"]
    summary = main["summary"]
    b = summary["B"]
    keep = (
        sum(bool(w["checked_gain"]) for w in main["windows"]) >= 2
        and all(w["tail"] >= 3 for w in main["windows"])
        and not summary["A"]["tail"]
        and not summary["H"]["tail"]
        and b["paired_tail"] > b["shift"]
    )
    return {"source": t.DIGEST, "results": results, "keep": keep}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(collect()))
    return data


if __name__ == "__main__":
    d = verified()
    print(d["keep"])
    for key, result in d["results"].items():
        print(key, h.encode(result["500"]["summary"]))
