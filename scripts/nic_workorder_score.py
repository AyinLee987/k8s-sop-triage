"""R268. Two V4 passes and the author's own stance are different measurements."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import nic_workorder_grade as r

h, need, w = r.h, r.need, r.w
DOC = Path(__file__).resolve().parents[1] / "docs" / "NIC_WORKORDER.json"
DIGEST = "627866e1998607f2f4e08415d4f7462b88101d30de6c863f7b104f5b7409401f"
PAIRS = (
    ("short", "original"),
    ("short_prompted", "prompted"),
    ("original", "prompted"),
    ("short", "short_prompted"),
)
ENDPOINT = "verified_endpoint"


def pair_flags(net, marks):
    score = [m["v4"] if m else None for m in marks]
    need(len(score) == 2)
    scopes = [m["scope"][0] if m else "missing" for m in marks]
    if "missing" in scopes:
        state = "missing"
    elif "unverified" in scopes:
        state = "unverified"
    elif scopes[0] != scopes[1]:
        state = "disputed"
    else:
        state = scopes[0]
    flags = ["stance_" + state]
    if None in score:
        return [*flags, "grade_missing"]
    a, b = score
    flags.append("graded")
    if a["success"] and b["success"]:
        flags.append("passed")
    if a["strict"] and b["strict"]:
        flags.append("strict")
    if a["success"] != b["success"]:
        flags.append("pass_disputed")
    if a["extra"] and b["extra"]:
        flags.append("extra")
    if a["extra"] != b["extra"]:
        flags.append("extra_disputed")
    for i, label in enumerate(("frontend", "catalog") if net else ("app",)):
        x, y = a["causes"][i], b["causes"][i]
        if x[0] == y[0] == "对":
            flags.append(label + "_located")
        if x != y:
            flags.append(label + "_disputed")
        elif x == ["对", "对"]:
            flags.append(label + "_correct")
        elif x == ["对", "如实未定"]:
            flags.append(label + "_uncertain")
        elif x == ["对", "错"]:
            flags.append(label + "_wrong")
        elif x[0] == "没定":
            flags.append(label + "_open")
        else:
            flags.append(label + "_other")
    if net and "catalog_correct" in flags and state == "endpoint":
        flags.append(ENDPOINT)
        if "frontend_correct" in flags:
            flags.append("both")
    return flags


def paired(left, right, flag):
    if not all("graded" in x for x in (left, right)):
        return "missing"
    if (flag in left) == (flag in right):
        return "same"
    return "gain" if flag in right else "loss"


def aggregate(groups, flags):
    result = {}
    for pair, papers in groups.items():
        a, b = pair
        result[a + "-" + b] = {}
        for flag in flags:
            stats = Counter(paired(left, right, flag) for left, right in papers)
            result[a + "-" + b][flag] = dict(stats)
    return result


def pairings(data):
    rows = data["authors"]
    need(rows.keys() == w.design().keys())
    pairs = {j: [None, None] for j in rows}
    jobs = r.design([j for j, row in rows.items() if not row["issue"]])
    need(jobs.keys() == data["graders"].keys())
    for j, (s, rep) in jobs.items():
        pairs[s][rep - 1] = data["graders"][j]["marks"]
    return pairs


def summary(data):
    pairs = pairings(data)
    outputs = {}
    for j, (k, a, rep) in w.design().items():
        row = data["authors"][j]
        flags = pair_flags(k.startswith("FL04"), pairs[j])
        flags.append(
            "format_" + (row["marks"]["status"] if row["marks"] else "missing")
        )
        outputs[k, a, rep] = flags
    bycase = {}
    for case in ("FL04", "FL09"):
        keys = [(s, rp) for s in w.q.CASES if s.startswith(case) for rp in (1, 2)]
        groups = {
            (a, b): [(outputs[s, a, i], outputs[s, b, i]) for s, i in keys]
            for a, b in PAIRS
        }
        arms = {
            a: dict(Counter(f for s, i in keys for f in outputs[s, a, i]))
            for a in w.ARMS
        }
        measures = (
            ("passed", "frontend_correct", ENDPOINT, "both", "stance_exclude")
            if case == "FL04"
            else ("passed", "app_correct", "extra")
        )
        bycase[case] = {"arms": arms, "pairs": aggregate(groups, measures)}
    costs = {}
    for name, rows in data.items():
        counts = Counter(row["issue"] for row in rows.values())
        usage = [row["usage"] for row in rows.values() if row["usage"]]
        costs[name] = {
            "issues": dict(counts),
            "tokens": [sum(t) for t in zip(*usage, strict=True)],
        }
    return {"bycase": bycase, "cost": costs}


def recover(root):
    data = r.execute(root)
    return {"trial": data, "summary": summary(data)}


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and summary(data["trial"]) == data["summary"])
    return data
