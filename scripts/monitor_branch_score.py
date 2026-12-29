"""R227. Attribute the only allowed edit, retaining all assigned investigations."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import monitor_branch as t

a, need, h = t.a, t.need, t.h
DOC = t.trial.ROOT / "MONITOR_BRANCH.json"
DIGEST = "4da1b9b97da4f4a2f33e85170cb7890055d500f27c49b970a7d087e6dce340ab"


def read(row, case, n):
    calls = row["calls"]
    need(not row["issue"] and len(calls) == n)
    need(n == 1 or calls[0]["end"] < calls[1]["batch"])
    for i, r in enumerate(calls, 1):
        need(r["ok"] is True and r["attempt"] == i and type(r["issued"]) is int)
        need(
            1 <= r["issued"] <= len(case["pages"]) + 1
            and 0 <= r["batch"] <= r["start"] < r["end"]
        )
    answer = row["answer"]
    need(
        t.trial.checked_answer(
            dict(zip(t.trial.SHAPE["properties"], answer, strict=True))
        )
        == answer
    )
    return [r["issued"] for r in calls]


def decision(case, path, actual=None):
    report = a.score.describe(case, a.mask(path), actual, simulated=actual is None)
    cause = a.attribute(case, path)
    return {
        "issued": cause["issued"],
        "loss": report["loss"],
        "exact": report["equal"],
        "reported": None if actual is None else report["current"],
        "success": report["exact"],
        "lost": cause["lost"],
        "partial": cause["partial"],
        "already": len(cause["already"]),
        "pages": report["pages"],
        "cost": report["cost"],
        "alert": report["alert_returned"],
    }


def grade(case, proposal, forks):
    if proposal["issue"]:
        need(not forks)
        return {"issue": proposal["issue"]}
    need(forks.keys() == {"A", "B"})
    first, draft = read(proposal, case, 2)
    stop = len(case["pages"]) + 1
    need(t.reader.draft_allowed(first, draft, stop))
    start = () if first == stop else (first,)
    path = start if draft == stop else (*start, draft)
    raw = a.effects(case, start)
    out = {
        "issue": "",
        "blocked": bool(a.best_loss(case, ())),
        "first_complete": not a.loss(case, start),
        "first_reported": proposal["answer"] == [*raw, max(raw[1:]) > 0],
        "can_finish": first != stop and not a.best_loss(case, start),
        "draft": decision(case, path),
    }
    for key, r in forks.items():
        if r["issue"]:
            out[key] = {"issue": r["issue"]}
            continue
        (last,) = read(r, case, 1)
        if not t.reader.draft_allowed(first, last, stop):
            out[key] = {"issue": "illegal"}
            continue
        path = start if last == stop else (*start, last)
        out[key] = decision(case, path, r["answer"])
    return out


def aggregate(results):
    groups = {name: Counter() for name in ("draft", "A", "B")}
    for item in results.values():
        for key, stats in groups.items():
            stats["assigned"] += 1
            if item["issue"] or item[key].get("issue"):
                stats["failed"] += 1
                continue
            r = item[key]
            draft = item["draft"]
            stats.update(
                complete=int(r["exact"]),
                success=int(r["success"]),
                changed=int(r["issued"] != draft["issued"]),
                gain=int(r["exact"] and not draft["exact"]),
                regression=int(not r["exact"] and draft["exact"]),
                misreported=int(r["reported"] is False),
                lost_first=int(r["lost"] == 1),
                lost_second=int(r["lost"] == 2),
                redundant=r["already"],
                reads=r["pages"],
                cost=r["cost"],
                alerts=int(r["alert"]),
            )
    return {k: dict(v) for k, v in groups.items()}


def summarize(data):
    initial, reviews = data["proposal"], data["review"]
    jobs, _, sig = t.prepare()
    slots, _, lock = t.prepare(initial)
    need(sig == t.PROPOSAL_LOCK and lock == t.REVIEW_LOCK)
    need(jobs.keys() == initial.keys() and slots.keys() == reviews.keys())
    phase, cases = t.first_gap.cohort()
    results = {}
    for k, (name, _) in jobs.items():
        forks = {arm: reviews[j] for j, (c, arm) in slots.items() if name == c}
        results[name] = grade(cases[name], initial[k], forks)
    usage = Counter()
    for r in [*initial.values(), *reviews.values()]:
        usage.update(size=r["size"], calls=len(r["calls"]))
        if u := r["usage"]:
            usage.update(
                seconds=round(u["seconds"] * 1000),
                input=u["tokens"] - u["output"],
                cached=u["cached"],
                output=u["output"],
                completed=1,
            )
    usage["seconds"] = usage["seconds"] / 1000
    return {
        "phase": phase,
        "totals": aggregate(results),
        "usage": dict(usage),
        "cases": results,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", nargs=2, type=Path, metavar=("PROPOSALS", "REVIEWS"))
    args = parser.parse_args()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    if args.runs:
        p, r = args.runs
        proposals = t.recover(p)
        need(
            h.digest({"proposal": proposals, "review": t.recover(r, proposals)})
            == DIGEST
        )
    print(h.encode(summarize(data)))
