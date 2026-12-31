"""R376. Join the two archived answer keys only after freezing measurements."""

from collections import Counter

from scripts import request_coverage as source

h, need = source.h, source.need
SPEEDS = ("slow", "fast")


def labels():
    first = {
        k: v["expected"]
        for k, v in source.t.archive.references().items()
        if k in source.t.CASES
    }
    later = source.d.old.r.s.labels(source.d.verified()["meta"])
    need(not first.keys() & later.keys())
    return first | later


def speed(values):
    return [
        sum(v for k, v in values.items() if k.endswith("_" + name)) for name in SPEEDS
    ]


def pairs(rows):
    counts = {}
    for step in ("raw", "clean", "kept"):
        table = Counter()
        for v in rows:
            table.update(v["pairs"][step])
        counts[step] = dict(table)
        counts[step + "_total"] = speed(table)
    return counts


def controls(rows):
    by_route = {}
    for route in sorted(source.ci.ROUTES):
        available = []
        for row in rows:
            counts = [row["pairs"]["raw"].get(route + "_" + s, 0) for s in SPEEDS]
            if all(counts):
                available.append(counts)
        by_route[route] = [
            len(available),
            *[sum(x[i] for x in available) for i in range(2)],
        ]
    return by_route


def calls(v, end):
    events = [kind for n, kind in v["pages"] if n <= end]
    if not events:
        return "none"
    return "body" if "body" in events else "empty" if "empty" in events else "failed"


def summary(rows):
    counts = Counter()
    state = {x: Counter() for x in ("cut", "shown", "total")}
    spans = {s: Counter() for s in SPEEDS}
    for k, name, v, r in rows:
        counts["rows"] += 1
        for step, cnt in state.items():
            cnt[calls(v, r[step])] += 1
        if v["binding"] is None:
            counts["absent"] += 1
        elif not v["binding"]:
            counts["unbound"] += 1
        elif not v["periods"]:
            counts["missing"] += 1
        elif v["interval"] != "aligned":
            counts["bad_endpoints"] += 1
        elif "coverage" not in v:
            counts["no_throttle"] += 1
        else:
            counts["aligned_positive"] += 1
            for i, s in enumerate(SPEEDS):
                dest = Counter()
                for label, values in v["coverage"].items():
                    if label.endswith("_" + s):
                        dest.update(values)
                dest["raw"] = speed(r["pairs"]["raw"])[i]
                spans[s].update(dest)
                for key in ("completed", "whole"):
                    counts[s + "_" + key] += bool(dest[key])
    return {"counts": dict(counts), "states": state, "pair_rows": spans}


def score(cases, truth):
    need(cases.keys() == truth.keys())
    groups = {key: [] for key in ("target_downstream", "target_front", "control")}
    pages = Counter()
    stats = Counter()
    for k, r in cases.items():
        need(truth[k].keys() <= r["services"].keys())
        stats.update(r["stats"])
        for name, v in r["services"].items():
            front = name == "frontend"
            if not front:
                pages.update(status for n, status in v["pages"])
                # A nonzero count would require a separate request-level review.
                # Timing counts alone must never open the recovery gate.
                if v["literal"]["occurrences"] or v["literal"]["any"]:
                    raise ValueError("review individual downstream ID candidates")
            cpu = truth[k].get(name) == "cpu"
            group = (
                "target_front"
                if cpu and front
                else "target_downstream"
                if cpu
                else "control"
            )
            groups[group].append((k, name, v, r))
    initial = [r for r in cases.values() if r["front"] and r["front"] <= r["cut"]]
    targets = {}
    for key in ("target_front", "target_downstream"):
        for k, name, v, r in groups[key]:
            targets[k] = {
                "service": name,
                "stage": "initial" if r["front"] <= r["cut"] else "later",
                "bodies": v["bodies"],
                "hits": v["hits"],
                "cycles": v["periods"],
                **summary([(k, name, v, r)])["pair_rows"],
            }
    return {
        "source": source.DIGEST,
        "initial_pages": len(initial),
        "initial": pairs(initial),
        "all": pairs(cases.values()),
        "missing_front": sum(r["front"] is None for r in cases.values()),
        "comparable": controls(cases.values()),
        "stats": stats,
        "other_logs": pages,
        "downstream_id_hits": 0,
        "groups": {k: summary(g) for k, g in groups.items()},
        "targets": targets,
    }


def verified():
    return score(source.verified(), labels())


if __name__ == "__main__":
    print(h.encode(verified()))
