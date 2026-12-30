"""R325. First visible table over services reachable in the pre-existing SOP."""

import re
from collections import defaultdict
from fractions import Fraction

from scripts import quota_signal as signal

h, require = signal.h, signal.require
source = signal.source
DOC = signal.DOC.with_name("QUOTA_ROSTER.json")
ROOT = DOC.parents[1]
SOP = ROOT / "holmes/skills/svc-sop-v0-metrics/boutique-triage-overview/SKILL.md"
MANIFEST = ROOT / source.boutique.BASELINE_FILE
DIGEST = "9ab5dd2e6907457fff722e77b0521be172b6f9108299ec89c083100052aab571"
POLICIES = ("global", "ratio", "count")
PHASES = ("first", "paired", "drop")


def reachable(text):
    graph = {}
    section = text.split("## 2. 调用关系")[1].split("## 3.")[0]
    for line in section.splitlines():
        if " -> " in line:
            parent, *children = re.findall(r"`([a-z0-9-]+)`", line)
            require(parent not in graph and children)
            graph[parent] = children
    seen = set()
    todo = ["frontend"]
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            todo.extend(graph.get(node, []))
    return sorted(seen)


def inventory():
    text = SOP.read_text(encoding="utf8")
    raw = MANIFEST.read_text(encoding="utf8")
    names = re.findall(r"(?m)^kind: Deployment\nmetadata:\n  name: ([a-z0-9-]+)$", raw)
    allowed = reachable(text)
    require(len(names) == len(set(names)) == 12 and len(allowed) == 11)
    require(
        set(names) == set(allowed) | {"loadgenerator"} and set(names) <= source.SERVICES
    )
    return {"manifest": h.digest(raw), "sop": h.digest(text), "services": allowed}


def rank(rows, allowed, kind):
    require(kind in POLICIES)
    totals = defaultdict(lambda: [0, 0])
    unknown = set()
    for _, s, _, n, d, _ in rows:
        if kind != "global" and s not in allowed:
            continue
        if n is None or d is None:
            unknown.add(s)
            continue
        require(0 <= n <= d and d > 0)
        totals[s][0] += n
        totals[s][1] += d
    scores = {
        s: Fraction(n) if kind == "count" else Fraction(n, d)
        for s, (n, d) in totals.items()
        if s not in unknown
    }
    maximum = max(scores.values(), default=0)
    best = sorted(k for k, v in scores.items() if v == maximum and v > 0)
    return {
        "pool": sorted(scores),
        "unknown": sorted(unknown),
        "high": str(maximum),
        "top": best,
        "selected": best[0] if len(best) == 1 else None,
    }


def pick(case, allowed, at):
    tables = defaultdict(list)
    for row in case["readings"]:
        issued, _, visible = row[0]
        if at is None or visible <= at:
            tables[visible, issued].append(row)
    require(tables)
    key = min(tables) if at is None else max(tables)
    require(sum(t == key[0] for t, _ in tables) == 1)
    rows = tables[key]
    (span,) = {r[5] for r in rows}
    now = key[0] if at is None else at
    choices = {p: rank(rows, allowed, p) for p in POLICIES}
    require(choices["ratio"]["pool"] == choices["count"]["pool"])
    return {
        "table": list(key),
        "at": now,
        "left": case["turns"] - now,
        "window": span,
        "choices": choices,
    }


def selection(cases, old, allowed):
    out = {p: {} for p in PHASES}
    for k, r in cases.items():
        archived = old[k]["choices"]
        for phase in PHASES:
            marker = archived.get(phase)
            if phase != "first" and (not marker or not marker["selected"]):
                continue
            x = pick(r, allowed, marker["visible"] if marker else None)
            if phase == "first":
                require(
                    archived["top"]["selected"] == x["choices"]["global"]["selected"]
                )
            else:
                require(marker["selected"] in x["choices"]["ratio"]["pool"])
                x["reference"] = marker["selected"]
            out[phase][k] = x
    require([len(rows) for rows in out.values()] == [42, 14, 7])
    return out


def freeze():
    inv = inventory()
    rows = selection(source.verified(), signal.verified(), inv["services"])
    return {"inventory": inv, "base": [source.DIGEST, signal.DIGEST], "panels": rows}


def verified():
    doc = h.get(DOC)
    require(h.digest(doc) == DIGEST and freeze() == doc)
    return doc["panels"]
