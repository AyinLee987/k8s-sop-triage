"""Independent R400 audit using keyed joins and Edmonds matching on incident IDs."""

from collections import defaultdict
from itertools import combinations

# First dispatch filter, last dispatch filter, join on experiment, join on first intent.
LAYERS = {
    "strict": (None, "send", True, True),
    "both_sent": ("send", "send", True, True),
    "new_send": ("hold", "send", True, True),
    "last_hold": (None, "hold", True, True),
    "ignore_first_dispatch": (None, "send", True, False),
    "ignore_arm": (None, "send", False, False),
    "ignore_dispatch": (None, None, False, False),
    "undirected": (None, None, False, False),
}
STATES = ("missing", "invalid", "same_hit", "same_wrong", "gain", "loss", "other_wrong")


def _require(ok, where):
    if not ok:
        raise ValueError(f"R400 independent check failed at {where}")


def _status(r, target):
    if None in (r["first"], r["last"]):
        return "missing"
    a, b = r["first"]["service"], r["last"]["service"]
    if not (a and b):
        return "invalid"
    if a == b:
        return "same_hit" if target == b else "same_wrong"
    return {a: "loss", b: "gain"}.get(target, "other_wrong")


def _join(rows, states, layer):
    pre, post, experiment, intent = LAYERS[layer]
    sides = {"gain": [], "loss": []}
    buckets = defaultdict(lambda: {"gain": [], "loss": []})
    for j in sorted(rows):
        if states[j] not in sides:
            continue
        r = rows[j]
        first, last = r["first"], r["last"]
        if pre and first["dispatch"] != pre or post and last["dispatch"] != post:
            continue
        sides[states[j]].append(j)
        pair = (first["service"], last["service"])
        direction = tuple(sorted(pair)) if layer == "undirected" else pair
        key = (
            r["case"][0],
            direction,
            (r["version"], r["arm"]) if experiment else None,
            first["dispatch"] if intent else None,
        )
        buckets[key][states[j]].append((j, r["case"], pair))
    edges = []
    for group in buckets.values():
        for gain, u, pair in group["gain"]:
            for loss, v, other in group["loss"]:
                if u != v:
                    edges.append(
                        {
                            "u": u,
                            "v": v,
                            "gain": gain,
                            "loss": loss,
                            "direction": ">".join(pair),
                            "reversed": pair != other,
                        }
                    )
    return sides, sorted(edges, key=lambda edge: (edge["gain"], edge["loss"]))


def check(rows, targets, result):
    """Raise on a discrepancy. Return compact counts for all eight layers."""
    import networkx as nx

    _require({r["case"] for r in rows.values()} == targets.keys(), "cases")
    states = {j: _status(r, targets[r["case"]]) for j, r in rows.items()}
    _require(states == result["states"], "individual outcomes")
    arms = defaultdict(list)
    for j, r in rows.items():
        arms[f"{r['version']}_{r['arm']}"].append(states[j])

    def dist(values):
        return {s: values.count(s) for s in STATES}

    _require(result["totals"] == dist(list(states.values())), "distribution")
    _require(
        result["arms"] == {a: dist(v) for a, v in arms.items()}, "arm distribution"
    )
    _require(LAYERS.keys() == result["levels"].keys(), "layers")

    def maximum(edges, omit=None, used=()):
        graph = nx.Graph()
        graph.add_edges_from(
            (e["u"], e["v"])
            for e in edges
            if e["direction"] != omit and e["u"] not in used and e["v"] not in used
        )
        return len(
            nx.algorithms.matching.max_weight_matching(graph, maxcardinality=True)
        )

    report = {}
    for layer, data in result["levels"].items():
        sides, edges = _join(rows, states, layer)
        for side, ids in sides.items():
            _require(data[side] == ids, layer + " " + side)
            _require(
                data[side + "_cases"] == sorted({rows[j]["case"] for j in ids}),
                layer + " tickets",
            )
        _require(data["edges"] == edges, layer + " edges")
        _require(
            sorted({e[k] for e in edges for k in ("u", "v")}) == data["eligible_cases"],
            layer + " eligible",
        )
        n = maximum(edges)
        idx = data["chosen"]
        _require(
            len(idx) == n == data["size"]
            and all(type(i) is int and 0 <= i < len(edges) for i in idx),
            layer + " size",
        )
        tickets = sorted(edges[i][k] for i in idx for k in ("u", "v"))
        _require(
            len(set(tickets)) == 2 * n and tickets == data["selected_cases"],
            layer + " disjoint",
        )
        dirs = {edges[i]["direction"] for i in idx}
        _require(sorted(dirs) == data["directions"], layer + " directions")
        report[layer] = {"edges": len(edges), "size": n}
        if layer not in ("strict", "both_sent"):
            _require(data["passed"] is None, layer + " exploratory")
            continue
        directions = {e["direction"] for e in edges}
        removals = {d: maximum(edges, omit=d) for d in sorted(directions)}
        _require(data["by_removal"] == removals, layer + " direction removal")
        report[layer]["by_removal"] = removals
        # A listed witness suffices. Otherwise test all disjoint triples of
        # distinct directions for extension to a maximum matching.
        if n >= 5 and len(dirs) < 3 <= len(directions):
            triples = {(e["direction"], e["u"], e["v"]) for e in edges}
            for trio in combinations(triples, 3):
                if len({x[0] for x in trio}) < 3:
                    continue
                used = {v for _, u, w in trio for v in (u, w)}
                if len(used) == 6:
                    _require(
                        maximum(edges, used=used) < n - 3, layer + " missed witness"
                    )
        _require(data["passed"] is (n >= 5 and len(dirs) >= 3), layer + " threshold")
    return report
