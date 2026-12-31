"""R334. Compute evidence for review without consulting incident or decision labels."""

from collections import Counter, defaultdict

from scripts import path_pairs as p
from scripts import path_priority

b, need = p.b, p.need


def panel(source):
    """Count matched spans across neighbors, never counting one span in two roles."""
    available = {(w, svc, op): n for w, svc, op, n in source["groups"]}
    used = Counter()
    roles = defaultdict(set)
    by_pair = defaultdict(dict)
    for w, a, c, op, n, left, right, gap, _ in source["pairs"]:
        for svc, role in ((a, "parent"), (c, "child")):
            roles[svc, op].add(role)
            used[w, svc, op] += n
        need(w not in by_pair[a, c, op])
        by_pair[a, c, op][w] = (n, left, right, gap)
    need(all(len(x) == 1 for x in roles.values()))
    need(all(0 < n <= available[key] for key, n in used.items()))
    # Count unmatched service-operation groups too, even when neither side
    # could be identified. Such groups never supply a negative control.
    side_groups = [
        [w, svc, op, n, used[w, svc, op]]
        for (w, svc, op), n in sorted(available.items())
    ]
    edges = []
    for key, windows in sorted(by_pair.items()):
        a, c, op = key
        state = "unpaired"
        if set(windows) == {0, 1}:
            ns, left, right, gap = zip(windows[0], windows[1], strict=True)
            if min(ns) < b.MIN:
                state = "sparse"
            elif any(
                5 * used[w, k, op] < 4 * available[w, k, op]
                for w in (0, 1)
                for k in (a, c)
            ):
                state = "coverage"
            elif b.asymmetric(left, right):
                state = "gap" if b.change(gap) >= b.JUMP else "sides"
            elif all(b.quiet(x) for x in (left, right, gap)):
                state = "stable"
            else:
                state = "other"
        edges.append([a, c, op, state])
    return {"sides": side_groups, "edges": edges}


def evidence(summary, raw):
    data = panel(raw)
    slow = [r[:3] for r in data["edges"] if r[3] == "gap"]
    marginal = [r[:3] for r in data["edges"] if r[3] in ("sides", "gap")]
    stable = [r[:3] for r in data["edges"] if r[3] == "stable"]
    advice = path_priority.suggest(
        {(a, c) for a, c, _ in slow}, {(a, c) for a, c, _ in stable}
    )
    return {
        "B": summary["slow"],
        "P": marginal,
        "C": slow,
        "stable": stable,
        "suggestion": advice,
        "states": dict(sorted(Counter(x[3] for x in data["edges"]).items())),
    }


def endpoints(record):
    return {
        name: {svc for a, c, _ in record[name] for svc in (a, c)}
        for name in ("B", "P", "C")
    }


def overview(groups):
    states = Counter()
    for row in groups.values():
        states.update(row["states"])
    return {
        "states": dict(sorted(states.items())),
        "triggers": {
            m: sum(bool(v[m]) for v in groups.values()) for m in ("B", "P", "C")
        },
        "with_stable": sum(bool(v["stable"]) for v in groups.values()),
        "eligible": sum(
            any(z in r["states"] for z in ("gap", "sides", "stable", "other"))
            for r in groups.values()
        ),
    }


def build():
    summaries = b.verified()
    pairs = p.verified()
    need(pairs.keys() == summaries.keys())
    return {
        mode: {k: evidence(summaries[k][mode], row[mode]) for k, row in pairs.items()}
        for mode in p.MODES
    }
