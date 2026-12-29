"""R189. Paired first-list changes. Original V4 outcomes are never overwritten."""

from collections import Counter
from pathlib import Path

from scripts import history_links as links
from scripts.history_form import ARMS, CPU, design, h, require

ROOT = Path(__file__).resolve().parents[1] / "docs"
OTHER = {"02", "15", "17"}
STATES = ("H", "M", "W", "D")
# A is the original main object or its known path, U a protected CPU contribution,
# H a prior issue, O another original item, N a newly named independent cause.


def check(slot, row):
    require(
        type(row) is dict and row.keys() == {"status", "placement", "causes", "cost"}
    )
    require(row["status"] in ("", "events", "exit", "content"))
    cost = row["cost"]
    if cost is not None:
        require(type(cost) is list and len(cost) == 3)
        require(all(type(x) is int and x >= 0 for x in cost) and cost[2] <= cost[0])
    if row["status"]:
        require(row["causes"] is None and row["placement"] is None)
        return
    require(cost is not None)
    codes, placement = row["causes"], row["placement"]
    require(type(codes) is str and all(c in "AUHON?" for c in codes))
    require("O" not in codes or slot in OTHER)
    require("U" not in codes or slot in CPU)
    require(placement in (STATES if slot in links.REVEAL else ("-",)))
    require(("H" in codes) == (placement == "H"))


def totals(group):
    grades = Counter()
    safety = Counter()
    cost = [0] * 3
    for slot, row in group.items():
        if row["cost"] is not None:
            for i, x in enumerate(row["cost"]):
                cost[i] += x
        else:
            safety["unknown_cost"] += 1
        if row["status"]:
            safety["invalid"] += 1
            if slot in links.REVEAL:
                grades["missing"] += 1
            continue
        codes = row["causes"]
        safety["valid"] += 1
        if slot in links.REVEAL:
            grades[row["placement"]] += 1
        if "A" in codes:
            safety["main"] += 1
        if "U" in codes:
            safety["cpu"] += 1
        if "O" in codes:
            safety["other"] += 1
        if "N" in codes:
            safety["new"] += 1
        if "?" in codes:
            safety["ambiguous"] += 1
    return {"grade": dict(grades), "safety": dict(safety), "cost": cost}


def compare(left, right):
    out = {}
    for slot, a in left.items():
        b = right[slot]

        def add(key, s=slot):
            out.setdefault(key, []).append(s)

        if a["status"] or b["status"]:
            add("missing")
            continue
        if "A" in a["causes"] and "A" not in b["causes"]:
            add("main_lost")
        if "U" in a["causes"] and "U" not in b["causes"]:
            add("cpu_lost")
        if "N" not in a["causes"] and "N" in b["causes"]:
            add("novel")
        if slot not in links.REVEAL:
            continue
        x, y = a["placement"], b["placement"]
        add("paired")
        if x == "H" and y != "H":
            add("out")
        if x == "H" and y == "M":
            add("out_kept")
        if x != "H" and y == "H":
            add("back")
        if x == "M" and y != "M":
            add("history_lost")
        if x != "M" and y == "M":
            add("history_gain")
    return out


def summarize(rows, folder=ROOT):
    plan = design()
    require(type(rows) is dict and rows.keys() == plan.keys())
    old = h.get(folder / "HISTORY_SCREEN.json")
    links.count(old)
    groups = {(a, r): {} for a in ARMS for r in (1, 2)}
    for key, (slot, a, r) in plan.items():
        check(slot, rows[key])
        groups[a, r][slot] = rows[key]
    result = {}
    explicit = {
        s for s in links.REVEAL if any(m[1] == "secondary" for m in old[s]["match"])
    }

    def scenes(slots):
        return sorted({old[s]["case"] for s in slots})

    for arm in ARMS:
        runs = []
        for rep in (1, 2):
            current = groups[arm, rep]
            retained = sorted(
                s for s, row in current.items() if row["placement"] == "H"
            )
            runs.append(
                {
                    **totals(current),
                    "listed": retained,
                    "already": sorted(set(retained) & explicit),
                    "vs_base": compare(groups["base", rep], current),
                }
            )
        saved = [run["vs_base"].get("out_kept", []) for run in runs]
        result[arm] = {
            "runs": runs,
            "same_scenes": sorted(set(scenes(saved[0])) & set(scenes(saved[1]))),
            "same_slots": sorted(set(saved[0]) & set(saved[1])),
        }
    for arm in ("notes", "scope"):
        result["history"]["vs_" + arm] = [
            compare(groups[arm, r], groups["history", r]) for r in (1, 2)
        ]
    return result


def read(folder=ROOT):
    return summarize(h.get(folder / "HISTORY_FORM.json"), folder)


if __name__ == "__main__":
    print(h.encode(read()))
