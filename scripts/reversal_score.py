"""R400. Locate real service changes with opposite outcomes on distinct incidents."""

from collections import Counter
from itertools import product

from scripts.reversal_matching import solve

LEVELS = (
    "strict",
    "both_sent",
    "new_send",
    "last_hold",
    "ignore_first_dispatch",
    "ignore_arm",
    "ignore_dispatch",
    "undirected",
)
STATES = ("missing", "invalid", "same_hit", "same_wrong", "gain", "loss", "other_wrong")


def classify(row, target):
    a, b = row["first"], row["last"]
    if a is None or b is None:
        return "missing"
    if not a["service"] or not b["service"]:
        return "invalid"
    first, last = a["service"], b["service"]
    if first == last:
        return "same_hit" if first == target else "same_wrong"
    if first == target:
        return "loss"
    return "gain" if last == target else "other_wrong"


def direction(row):
    return row["first"]["service"] + ">" + row["last"]["service"]


def eligible(row, level):
    early, late = (row[step]["dispatch"] for step in ("first", "last"))
    if level in ("ignore_dispatch", "undirected"):
        return True
    if level == "last_hold":
        return late == "hold"
    if late != "send":
        return False
    return (level != "both_sent" or early == "send") and (
        level != "new_send" or early == "hold"
    )


def compatible(x, y, level):
    if x["case"] == y["case"] or x["case"][0] != y["case"][0]:
        return False
    if level == "undirected":
        return {x["first"]["service"], x["last"]["service"]} == {
            y["first"]["service"],
            y["last"]["service"],
        }
    if direction(x) != direction(y):
        return False
    if level in ("ignore_dispatch", "ignore_arm"):
        return True
    if (x["version"], x["arm"]) != (y["version"], y["arm"]):
        return False
    return (
        level == "ignore_first_dispatch"
        or x["first"]["dispatch"] == y["first"]["dispatch"]
    )


def analyze(rows, states, level):
    def ids(side):
        return sorted(
            k for k, r in rows.items() if states[k] == side and eligible(r, level)
        )

    gain, loss = ids("gain"), ids("loss")
    edges = []
    for a, b in product(gain, loss):
        x, y = rows[a], rows[b]
        if compatible(x, y, level):
            edges.append(
                {
                    "gain": a,
                    "loss": b,
                    "u": x["case"],
                    "v": y["case"],
                    "direction": direction(x),
                    "reversed": direction(x) != direction(y),
                }
            )
    examine = level in ("strict", "both_sent")
    result = solve(edges, examine=examine)
    chosen = [edges[i] for i in result["chosen"]]
    selected = {e[k] for e in chosen for k in ("u", "v")}
    if len(selected) != 2 * result["size"]:
        raise ValueError("incident reused")
    full = {e[k] for e in edges for k in ("u", "v")}
    dirs = sorted({e["direction"] for e in chosen})
    return {
        "gain": gain,
        "loss": loss,
        "gain_cases": sorted({rows[j]["case"] for j in gain}),
        "loss_cases": sorted({rows[j]["case"] for j in loss}),
        "eligible_cases": sorted(full),
        "selected_cases": sorted(selected),
        "edges": edges,
        "directions": dirs,
        **result,
        "passed": (len(dirs) >= 3 and len(chosen) >= 5) if examine else None,
    }


def score(rows, targets):
    if {r["case"] for r in rows.values()} != targets.keys():
        raise ValueError("unmatched labels")
    states = {j: classify(v, targets[v["case"]]) for j, v in rows.items()}

    def totals(keys):
        c = Counter(states[k] for k in keys)
        return {s: c[s] for s in STATES}

    parts = sorted({(v["version"], v["arm"]) for v in rows.values()})
    return {
        "states": states,
        "totals": totals(rows),
        "arms": {
            str(version) + "_" + a: totals(
                k for k, v in rows.items() if (v["version"], v["arm"]) == (version, a)
            )
            for version, a in parts
        },
        "levels": {level: analyze(rows, states, level) for level in LEVELS},
    }
