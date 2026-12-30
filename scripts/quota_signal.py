"""R324. Emit a single signal at the first eligible batch for each method."""

from collections import defaultdict
from fractions import Fraction

from scripts import quota_signal_input as source

h, require = source.h, source.require
DOC = source.DOC.with_name("QUOTA_SIGNAL.json")
DIGEST = "4ff8132e0ce5160a2f8018372b582fbdc5e6b22e99909686c4543d1a50a3c609"
MODES = ("top", "drop", "paired", "adjacent")


def merge(rows):
    by_id = defaultdict(dict)
    basis = defaultdict(set)
    for pos, _, identity, fields in rows:
        record = by_id[identity]
        basis[identity].add(pos[0])
        for k, v in fields.items():
            if v is None:
                continue
            if record.setdefault(k, v) != v:
                return "conflict", None
    if len(by_id) != 2:
        return "versions", None
    if any("copies" not in x for x in by_id.values()):
        return "no_count", None
    (old, x), (new, y) = sorted(by_id.items(), key=lambda z: z[1]["copies"])
    if (x["copies"], y["copies"]) != (0, 1) or x["basis"] != y["basis"]:
        return "counts", None
    if any("limit" not in z for z in (x, y)):
        return "no_limits", None
    mode = None
    if "created" in x and "created" in y:
        if x["created"] >= y["created"]:
            return "time_order", None
        mode = "created"
    if "rev" in x and "rev" in y:
        if x["rev"] + 1 != y["rev"]:
            return "nonadjacent", None
        mode = "adjacent"
    if not mode:
        return "no_order", None
    if x["limit"] <= y["limit"]:
        return "no_drop", None
    return "drop", {
        "version": new,
        "method": mode,
        "limits": [x["limit"], y["limit"]],
        "basis": x["basis"],
        "requests": sorted(basis[old] | basis[new]),
    }


def candidate(metric):
    # Use the most recent visible table per service. Within a batch, two
    # readings of a service must agree on the ratio for a single ranking.
    latest = defaultdict(list)
    for pos, name, _, hit, total, _ in sorted(metric):
        if not total:
            continue
        if latest[name] and pos[2] > latest[name][-1][0][2]:
            latest[name].clear()
        latest[name].append((pos, hit, total))
    values = {}
    for name, row in latest.items():
        ratios = {Fraction(n, d) for _, n, d in row}
        if len(ratios) == 1:
            values[name] = ratios.pop()
    best = max(values.values(), default=0)
    leaders = sorted(s for s, v in values.items() if v == best and best > 0)
    return sorted(values), leaders


def project(d):
    metric, records = d["readings"], d["rs"]
    for pos, name, *_ in metric + records:
        require(
            0 < pos[1] < pos[2] == pos[1] + 1 <= d["turns"] and name in source.SERVICES
        )
    for _, _, _, hit, total, seconds in metric:
        require((hit is total is None) or 0 <= hit <= total and total > 0)
        require(seconds > 0)
    result = {}
    batches = sorted({row[0][2] for row in metric + records})
    for turn in batches:
        seen = [r for r in metric if r[0][2] <= turn]
        pool, leaders = candidate(seen)

        def freeze(mode, options, turn=turn, pool=pool, leaders=leaders):
            if mode in result:
                return
            names = sorted(options)
            selected = names[0] if len(names) == 1 else None
            result[mode] = {
                "visible": turn,
                "names": names,
                "selected": selected,
                "pool": pool,
                "top": leaders,
                "evidence": options.get(selected),
            }

        if seen:
            freeze("top", {name: None for name in leaders})
        groups = defaultdict(list)
        for row in records:
            if row[0][2] <= turn:
                groups[row[1]].append(row)
        states = {name: merge(rows) for name, rows in sorted(groups.items())}
        dropped = {
            name: item for name, (state, item) in states.items() if state == "drop"
        }
        combined = {}
        for name, item in dropped.items():
            match = sorted(
                (p, n, t, w)
                for p, s, identity, n, t, w in seen
                if s == name and identity == item["version"] and n and t
            )
            if match:
                p, n, t, w = match[0]
                combined[name] = {**item, "metric": [p, n, t, w]}
        for mode, options in (
            ("drop", dropped),
            ("paired", combined),
            (
                "adjacent",
                {k: v for k, v in combined.items() if v["method"] == "adjacent"},
            ),
        ):
            if options:
                freeze(mode, options)
    require(batches and "top" in result)
    return {
        "final": {s: state for s, (state, _) in states.items()},
        "choices": {mode: result.get(mode) for mode in MODES},
    }


def replay(data):
    return {k: project(d) for k, d in data.items()}


def verified():
    obj = h.get(DOC)
    require(h.digest(obj) == DIGEST and replay(source.verified()) == obj)
    return obj
