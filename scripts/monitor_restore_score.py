"""Score recovered evidence separately from reported numbers. No model calls."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import monitor_restore as trial

h, require = trial.h, trial.require
DOC = trial.ROOT / "MONITOR_RESTORE.json"
RULES = ("skip", "latest", "last_two", "large", "small", "best_two", "full")
DIGEST = "76718312b884ebf478767b2700eba3a6ddd2ed14ef50251c4bbc011dc74ba3d0"


def mask_of(indexes):
    return sum(1 << i for i in set(indexes))


def cost(case, mask):
    return sum(row[2] for i, row in enumerate(case["pages"]) if mask & (1 << i))


def goal(state):
    return (*state[1:], max(state[1:]) > 0)


def miss(state, reference):
    return sum(abs(x - y) for x, y in zip(state[1:], reference[1:], strict=True))


def best(case, limit=None):
    states = case["states"]
    target = states[-1]

    def key(mask):
        return (miss(states[mask], target), cost(case, mask), mask.bit_count(), mask)

    return min(
        (i for i in range(len(states)) if limit is None or i.bit_count() <= limit),
        key=key,
    )


def rules(case):
    pages = case["pages"]
    order = range(len(pages))
    return {
        "skip": 0,
        "latest": mask_of(order[-1:]),
        "last_two": mask_of(order[-2:]),
        "large": mask_of(sorted(order, key=lambda i: -pages[i][2])[:2]),
        "small": mask_of(sorted(order, key=lambda i: pages[i][2])[:2]),
        "best_two": best(case, 2),
        "full": (1 << len(pages)) - 1,
    }


def picked(case, row):
    calls = row["calls"]
    require(sorted(c["attempt"] for c in calls) == list(range(1, len(calls) + 1)))
    require(
        all(
            type(c["ok"]) is bool and 0 <= c["batch"] <= c["start"] < c["end"]
            for c in calls
        )
    )
    indexes = [c["issued"] - 1 for c in calls if c["ok"]]
    require(all(0 <= i < len(case["pages"]) for i in indexes))
    mask = mask_of(indexes)
    value = row["answer"]
    require(bool(row["issue"]) == (value is None))
    if value is not None:
        require(
            len(calls) <= 2
            and len(value) == 4
            and all(type(x) is int for x in value[:3])
            and type(value[3]) is bool
        )
    return mask


def describe(case, mask, answer, *, simulated=False):
    states = case["states"]
    original, preview, selected = states[-1], states[0], states[mask]
    if simulated:
        answer = [selected[0], *goal(selected)]
    supported = answer == [selected[0], *goal(selected)]
    accurate = goal(selected) == goal(original)
    restored = accurate and supported
    recovered_alert = goal(selected)[-1] and supported
    return {
        "pages": mask.bit_count(),
        "cost": cost(case, mask),
        "equal": accurate,
        "current": supported,
        "exact": restored,
        "alert_returned": not goal(preview)[-1]
        and goal(original)[-1]
        and recovered_alert,
        "loss": miss(selected, original),
        "extra_if_exact": (cost(case, mask) - cost(case, best(case)))
        if restored
        else 0,
    }


def recover(base):
    jobs, packets, lock = trial.prepare()
    require(
        lock == trial.LOCK
        and {f.name for f in base.iterdir() if f.is_dir()} == set(jobs)
    )
    return {k: trial.session(base / k, packets[k], audit=True) for k in jobs}


def summarize(rows):
    cases = trial.archive()
    jobs, _, lock = trial.prepare()
    require(lock == trial.LOCK and jobs.keys() == rows.keys())
    return paired(cases, jobs, rows)


def paired(cases, jobs, rows):
    require(rows.keys() == jobs.keys() and len(jobs) == 2 * len(cases))
    require(
        {tuple(pair) for pair in jobs.values()}
        == {(case, a) for case in cases for a in ("N", "G")}
    )
    usage = Counter()
    groups = {
        name: {part: Counter() for part in ("damaged", "unchanged")}
        for name in (*RULES, "N", "G")
    }
    details = {c: {} for c in cases}
    for case, d in cases.items():
        s = d["states"]
        part = "damaged" if goal(s[0]) != goal(s[-1]) else "unchanged"
        for name, mask in rules(d).items():
            rec = describe(d, mask, None, simulated=True)
            groups[name][part].update(rec, uses=int(bool(mask)))
        details[case].update(
            target=s[-1], initial=s[0], reachable=goal(s[best(d, 2)]) == goal(s[-1])
        )
    for k, (case, arm) in jobs.items():
        row = rows[k]
        d = cases[case]
        s = d["states"]
        part = "damaged" if goal(s[0]) != goal(s[-1]) else "unchanged"
        mask = picked(d, row)
        rec = describe(d, mask, row["answer"])
        calls = row["calls"]
        reads = [
            c["issued"] for c in sorted(calls, key=lambda v: v["attempt"]) if c["ok"]
        ]
        details[case][arm] = dict(
            issued=[d["pages"][i - 1][0] for i in reads],
            state=s[mask],
            answer=row["answer"],
            issue=row["issue"],
            **rec,
        )
        groups[arm][part].update(
            rec,
            uses=int(bool(calls)),
            calls=len(calls),
            bad=sum(not x["ok"] for x in calls),
            issue=int(bool(row["issue"])),
            sequential=int(len(calls) == 2 and calls[0]["end"] < calls[1]["batch"]),
        )
        usage.update(bytes=row["size"])
        if u := row["usage"]:
            usage.update(
                input=u["tokens"] - u["output"],
                output=u["output"],
                cached=u["cached"],
                completed=1,
            )
    return {"groups": groups, "usage": usage, "details": details}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    opts = parser.parse_args()
    rows = h.get(DOC)
    require(h.digest(rows) == DIGEST)
    if opts.runs:
        require(h.digest(recover(opts.runs.resolve())) == DIGEST)
    print(h.encode(summarize(rows)))
