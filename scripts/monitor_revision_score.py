"""Compare registered drafts against the executed last page, never grading a guessed full answer."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from scripts import monitor_revision as t

h, need, a = t.h, t.require, t.a
DOC = t.trial.ROOT / "MONITOR_REVISION.json"
DIGEST = "8a4ed89240fbc980279c601302856c00fbef6c5ee0788b891d53f874b153971f"


def choose(record, issued):
    case, start = record["case"], record["start"]
    lookup = {row[0]: (j, row[2]) for j, row in enumerate(case["pages"], 1)}
    if issued is None:
        path = (start,)
        cost = 0
    else:
        need(issued in lookup and lookup[issued][0] != start)
        item, cost = lookup[issued]
        path = (start, item)
    state = a.effects(case, path)
    loss = a.loss(case, path)
    return {
        "issued": issued,
        "state": state,
        "loss": loss,
        "exact": not loss,
        "best": loss == a.best_loss(case, (start,)),
        "cost": cost,
    }


def by_field(record, column):
    cost = {p[0]: p[2] for p in record["case"]["pages"]}
    row = min(record["stats"], key=lambda p: (-p[column], cost[p[0]], p[0]))
    return choose(record, row[0])


def grade(record, reverse, result):
    if result["issue"]:
        return {"issue": result["issue"]}
    reads = result["calls"]
    need(len(reads) == 2 and reads[0]["end"] < reads[1]["batch"])
    ids = [v[0] for v in t.menu(record, reverse)] + [None]
    for n, read in enumerate(reads, 1):
        need(
            read["ok"] is True
            and read["attempt"] == n
            and type(read["issued"]) is int
            and 1 <= read["issued"] <= len(ids)
        )
    draft, final = (choose(record, ids[c["issued"] - 1]) for c in reads)
    reported = result["answer"]
    need(
        t.trial.checked_answer(
            dict(zip(t.trial.SHAPE["properties"], reported, strict=True))
        )
        == reported
    )
    final["supported"] = reported == [*final["state"], max(final["state"][1:]) > 0]
    return {"issue": "", "draft": draft, "final": final}


def add(totals, row):
    totals["assigned"] += 1
    if row["issue"]:
        totals["failed"] += 1
        return
    before, after = row["draft"], row["final"]
    totals.update(
        {
            "valid": 1,
            "draft": int(before["exact"]),
            "final": int(after["exact"]),
            "supported": int(after["supported"]),
            "success": int(after["exact"] and after["supported"]),
            "gained": int(after["exact"] and not before["exact"]),
            "lost": int(before["exact"] and not after["exact"]),
            "changed": int(before["issued"] != after["issued"]),
            "reads_draft": int(before["issued"] is not None),
            "reads": int(after["issued"] is not None),
            "draft_cost": before["cost"],
            "cost": after["cost"],
            "matched_best_draft": int(before["best"]),
            "matched_best": int(after["best"]),
            "closer": int(before["loss"] > after["loss"]),
            "further": int(before["loss"] < after["loss"]),
        }
    )


def references(records):
    # Use historical arms only where the same starting point exists.
    observations = h.get(a.DOC)
    need(h.digest(observations) == a.DIGEST)
    earlier = defaultdict(dict)
    for _, case, arm, r in observations:
        ids = r["issued"]
        if ids and (case, ids[0]) in records:
            earlier[case, ids[0]][arm] = ids[1] if len(ids) > 1 else None
    need(earlier.keys() == records.keys())
    controls = {}
    for key, record in records.items():
        if record["status"] != "open":
            continue
        historical = set(earlier[key].values())
        need(len(historical) == 1)
        controls[key] = {
            "history": choose(record, next(iter(historical))),
            "added": by_field(record, 1),
            "order": by_field(record, 2),
            "slow": by_field(record, 3),
        }
    return controls


def summarize(rows):
    slots, _, sign = t.prepare()
    need(sign == t.LOCK and rows.keys() == slots.keys())
    records = t.material()
    controls = references(records)
    stats = defaultdict(lambda: {arm: Counter() for arm in t.ARMS})
    usage = Counter()
    pairs = defaultdict(dict)
    for k, (c, f, b, arm) in slots.items():
        record = records[c, f]
        group = "reversed" if b else record["status"]
        need(not b or record["status"] == "open")
        row = rows[k]
        g = grade(record, b, row)
        add(stats[group][arm], g)
        pairs[c, f, b][arm] = g
        usage.update(bytes=row["size"], calls=len(row["calls"]))
        if u := row["usage"]:
            usage.update(
                input=u["tokens"] - u["output"],
                output=u["output"],
                cached=u["cached"],
                completed=1,
            )
    for r in pairs.values():
        need(set(r) == set(t.ARMS))
    return {
        "counts": dict(stats),
        "usage": dict(usage),
        "references": {
            name: sum(row[name]["exact"] for row in controls.values())
            for name in ("added", "order", "slow", "history")
        },
        "cases": [
            {
                "case": c,
                "first": f,
                "reverse": b,
                "status": records[c, f]["status"],
                "arms": arms,
            }
            for (c, f, b), arms in pairs.items()
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    opts = parser.parse_args()
    rows = h.get(DOC)
    need(h.digest(rows) == DIGEST)
    if opts.runs:
        need(h.digest(t.recover(opts.runs.resolve())) == DIGEST)
    print(h.encode(summarize(rows)))
