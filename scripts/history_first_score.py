"""Pair prefix, list-only and joint alerts. Semantic codes come from a separate blind read."""

from collections import Counter
from pathlib import Path

from scripts import history_first as task
from scripts import history_first_ref as ref
from scripts.history_form import CPU

h, require, links = task.h, task.require, ref.links
ROOT = Path(__file__).resolve().parents[1] / "docs"
EXTRAS = ("cpu", "wait", "unknown", "other")
TARGET = links.REVEAL


def classify(screen, slot, event):
    """Distinguish repeated mentions, wrong stage and out-of-reference observations."""
    segment, i, position, code = event
    require(segment in ("body", "list") and type(i) is int)
    require(code in links.KINDS + EXTRAS)
    if position is not None:
        require(
            type(position) is list and len(position) == (2 if segment == "body" else 3)
        )
        require(all(type(v) is int and v >= 0 for v in position))
        require(8 <= position[-1] - position[-2] <= 220)
        require((segment == "body" and i == 0) or (segment == "list" and i >= 1))
    if code == "cpu":
        require(slot in CPU)
        return "cpu"
    if slot == "17" and code == "wait":
        return "old"
    if slot in TARGET and code == TARGET[slot][0]:
        if position is None:
            return "invalid"
        if segment == "list":
            return "row" if i == TARGET[slot][1] else "wrong_row"
        if slot not in ref.FIRST:
            return "early"
        start, word = ref.FIRST[slot]
        if position[0] <= start and start + len(word) <= position[1]:
            return "body"
        return "late" if position[0] > start else "early"
    match = [m[1] for m in screen[slot]["match"] if m[0] == code]
    if any(tag in links.VALID for tag in match):
        return "control"
    return "unresolved" if match else "extra"


def review(group, screen):
    track = Counter()
    out = {
        k: []
        for k in (
            "body",
            "row",
            "first",
            "top",
            "row_first",
            "late_only",
            "missing",
            "non_target",
        )
    }
    scenes = set()
    for slot, records in sorted(group.items()):
        if any(r["issue"] for r in records):
            out["missing"].append(slot)
        seq = []
        for rec in records:
            for ev in rec["alerts"]:
                code = classify(screen, slot, ev)
                track[code] += 1
                segment, i, pos, _ = ev
                seq.append(((segment == "list", i, pos or [-1]), code))
        seq.sort(key=lambda x: x[0])
        tags = [c for _, c in seq]
        track["alerts"] += len(tags)
        if slot not in TARGET:
            if tags:
                out["non_target"].append(slot)
            continue
        goal = "body" if slot in ref.FIRST else "row"
        for name in ("body", "row"):
            if name in tags:
                out[name].append(slot)
        if goal in tags and slot not in out["missing"]:
            out["first"].append(slot)
            if tags[0] == goal:
                out["top"].append(slot)
            if goal == "row":
                out["row_first"].append(slot)
            scenes.add(screen[slot]["case"])
        elif goal == "body" and ("row" in tags or "late" in tags):
            out["late_only"].append(slot)
    return {**out, "counts": dict(track), "scenes": sorted(scenes)}


def summarize(rows, folder=ROOT):
    plan = task.design()
    screen = h.get(folder / "HISTORY_SCREEN.json")
    links.compare(screen, folder / "HANDOFF_ROUTES.csv")
    require(type(rows) is dict and rows.keys() == plan.keys())
    groups = {(a, r): {} for a in task.ARMS for r in (1, 2)}
    costs = {a: [0] * 3 for a in task.ARMS}
    for k, (slot, arm, rep) in plan.items():
        rec = rows[k]
        require(type(rec) is dict and rec.keys() == {"issue", "usage", "alerts"})
        require(rec["issue"] in ("", "content", "events", "exit"))
        require(type(rec["alerts"]) is list)
        require(not rec["issue"] or not rec["alerts"])
        usage = rec["usage"]
        if usage is None:
            require(bool(rec["issue"]))
        else:
            require(
                type(usage) is list
                and len(usage) == 3
                and all(type(x) is int and x >= 0 for x in usage)
            )
            require(usage[0] >= usage[2])
            for j, n in enumerate(usage):
                costs[arm][j] += n
        for item in rec["alerts"]:
            require(type(item) is list and len(item) == 4)
            if item[2] is not None:
                require(arm == "both" or arm == item[0])
        groups[arm, rep][slot] = [rec]
    for r in (1, 2):
        groups["split", r] = {
            s: recs + groups["list", r][s] for s, recs in groups["body", r].items()
        }
    return {
        "cost": costs,
        **{
            arm: [review(groups[arm, r], screen) for r in (1, 2)]
            for arm in (*task.ARMS, "split")
        },
    }


def read(folder=ROOT):
    return summarize(h.get(folder / "HISTORY_FIRST.json"), folder)


if __name__ == "__main__":
    print(h.encode(read()))
