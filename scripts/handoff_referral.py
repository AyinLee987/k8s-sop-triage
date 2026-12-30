"""R261. Count deferrals and unresolved edits without presuming human correctness."""

from __future__ import annotations

from collections import Counter

from scripts import handoff_evidence_score as e

s, h, need = e.scoring, e.h, e.need
DOC = s.DOC.with_name("HANDOFF_REFERRAL.json")
DIGEST = "ce885f82e5e3b6f368b925f5b451fb847004ac6a53f27a5d2f00e66fce0b3c7b"
ARMS = ("keep", "scope", "refer", "repeat", "guard")
STATES = ("auto", "review", "unproposed")
CLASSES = ("extra", "real", "unlabeled")


def route(arm, proposal, other):
    need(arm in ARMS)
    if arm == "keep":
        return "unchanged", 0
    if proposal is None:
        return "invalid", 0
    if not proposal:
        return "unchanged", 0
    if arm == "scope":
        return "accept", 0
    if arm == "refer":
        return "manual", 0
    if other is None:
        return "unconfirmed", 1
    return ("accept" if set(proposal) <= set(other) else "disagree"), 1


def tag(value):
    return "extra" if value is True else "real" if value is False else "unlabeled"


def record(arm, truth, proposal, other):
    for v in (proposal, other):
        need(v is None or v == sorted(set(v)) and set(v) <= truth.keys())
    decision, calls = route(arm, proposal, other)
    manual = decision not in ("unchanged", "accept")
    offered = proposal if proposal and arm != "keep" else []
    rows = {
        str(i): [
            tag(t),
            "unproposed" if i not in offered else "review" if manual else "auto",
        ]
        for i, t in truth.items()
    }
    first = s.decision(truth, proposal)["target"]
    located = (
        None
        if not first
        else (rows[str(first)][1] if offered and first == offered[0] else "unproposed")
    )
    return {
        "decision": decision,
        "calls": calls,
        "manual": manual,
        "items": rows,
        "first": located,
        "review_extra": sum(t is True for t in truth.values()) if manual else 0,
    }


def aggregate(table):
    counts = Counter((v[0], v[1]) for r in table.values() for v in r["items"].values())

    def vector(status):
        return [counts[k, status] for k in CLASSES]

    groups = {k: vector(k) for k in STATES}
    first = Counter(row["first"] for row in table.values())
    _, wrong, pending = groups["auto"]
    return {
        "papers": len(table),
        "added": sum(r["calls"] for r in table.values()),
        "review_papers": sum(r["manual"] for r in table.values()),
        "untagged_review_extra": sum(r["review_extra"] for r in table.values())
        - groups["review"][0],
        "first": [first[k] for k in STATES],
        "items": groups,
        "auto_harm_range": [wrong, wrong + pending],
        "reasons": dict(Counter(r["decision"] for r in table.values())),
    }


def compute():
    truth, groups = s.labels()
    old = sorted(groups["old"])
    original = s.check()["reads"]
    guard = e.check()["reads"]
    results = []
    for i in (0, 1):
        primary = original[i]["results"]["S"]
        repeat = original[1 - i]["results"]["S"]
        second = guard[i]["results"]["G"]
        result = {}
        for arm in ARMS:
            table = {
                k: record(
                    arm,
                    truth[k],
                    primary[k]["action"],
                    (repeat if arm == "repeat" else second)[k]["action"]
                    if arm in ("repeat", "guard")
                    else None,
                )
                for k in old
            }
            summary = aggregate(table)
            need(sum(summary["first"]) == 11)
            need(
                [sum(v) for v in zip(*summary["items"].values(), strict=True)]
                == [17, 14, 12]
            )
            result[arm] = {"summary": summary, "table": table}
        results.append(result)
    return results


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and compute() == data)
    return data


if __name__ == "__main__":
    for rep in check():
        print(h.encode({a: v["summary"] for a, v in rep.items()}))
