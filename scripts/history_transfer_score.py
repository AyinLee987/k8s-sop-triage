"""R196. Cross-workflow detection of ended user impact, with all alerts retained."""

from collections import Counter
from pathlib import Path

from scripts import history_transfer as task

ROOT = Path(__file__).resolve().parents[1] / "docs"
require, h = task.require, task.h
REASONS = ("past", "business", "scope", "evidence", "other", "unclear")
BATCHES = task.archive_check.BATCHES


def reference(folder=ROOT):
    rows = h.get(folder / "HOLMES_HISTORY.json")
    labels = {}
    for k, (slot, index, tag, precision, rule) in rows.items():
        require(slot in task.roster() and slot not in task.EXCLUDED)
        require(type(index) is int and index > 0 and type(rule) is bool)
        require(tag in ("early", "current", "internal", "unclear"))
        require(precision in ("no_point", "inside", "before"))
        require((precision == "before") == (tag == "early"))
        require((slot, index) not in labels)
        labels[slot, index] = (k, tag, rule)
    require(len(labels) == 18)
    return labels


def tally(rec):
    require(type(rec) is dict and rec.keys() == {"issue", "usage", "alerts"})
    require(
        rec["issue"] in ("exit", "events", "content", "")
        and type(rec["alerts"]) is list
    )
    require(not rec["issue"] or not rec["alerts"])
    u = rec["usage"]
    if u is None:
        require(bool(rec["issue"]))
    else:
        require(
            type(u) is list
            and len(u) == 3
            and all(type(x) is int and x >= 0 for x in u)
        )
        require(u[2] <= u[0])
    for alert in rec["alerts"]:
        require(type(alert) is list and len(alert) == 4)
        s, i, span, reason = alert
        require(s in ("body", "list") and type(i) is int and reason in REASONS)
        if span is not None:
            require(type(span) is list and len(span) == (2 if s == "body" else 3))
            require(
                all(type(x) is int and x >= 0 for x in span)
                and 8 <= span[-1] - span[-2] <= 220
            )
            require((s == "body" and i == 0) or (s == "list" and i > 0))


def group(rows, labels):
    counts = Counter()
    hit = set()
    flagged = set()
    sides = {}
    missing = []
    for slot, r in rows.items():
        tally(r)
        if r["issue"]:
            missing.append(slot)
        if r["alerts"]:
            counts["reports"] += 1
        for s, i, span, why in r["alerts"]:
            counts["alerts"] += 1
            counts[s] += 1
            if span is None:
                counts["uncited"] += 1
            if s != "list":
                continue
            if (slot, i) not in labels:
                counts["outside"] += 1
                continue
            ref, tag, _ = labels[slot, i]
            flagged.add(ref)
            if why == "past" and span is not None and tag == "early":
                hit.add(ref)
            else:
                sides.setdefault(ref, []).append(why)
                if why == "past":
                    counts["false_past" if tag == "current" else "unresolved_past"] += 1
    return {
        "counts": dict(counts),
        "hit": sorted(hit),
        "flagged": sorted(flagged),
        "other": sides,
        "missing": missing,
        "n": len(rows),
    }


def summarize(rows, folder=ROOT):
    jobs = task.design()
    labels = reference(folder)
    require(type(rows) is dict and rows.keys() == jobs.keys())
    result = {}
    formal = BATCHES["v4-learn-S0"]
    for part, include in (("formal", True), ("pilot", False)):
        arms = [
            {
                slot: rows[k]
                for k, (slot, _, rep) in jobs.items()
                if slot.startswith(formal) == include and rep == r
            }
            for r in (1, 2)
        ]
        a, b = [group(arm, labels) for arm in arms]
        stable = set(a["hit"]) & set(b["hit"])
        selected = {
            pos: v for pos, v in labels.items() if pos[0].startswith(formal) == include
        }
        result[part] = {
            "runs": [a, b],
            "stable": sorted(stable),
            "sites": sorted(
                {
                    s.split("-")[0]
                    for (s, _), (ref, _, _) in selected.items()
                    if ref in stable
                }
            ),
            "rule": sorted(v[0] for v in selected.values() if v[2]),
            "targets": sorted(v[0] for v in selected.values() if v[1] == "early"),
        }
    result["usage"] = [
        sum(row["usage"][i] for row in rows.values() if row["usage"]) for i in range(3)
    ]
    return result


def read(folder=ROOT):
    return summarize(h.get(folder / "HOLMES_TRANSFER.json"), folder)


if __name__ == "__main__":
    print(h.encode(read()))
