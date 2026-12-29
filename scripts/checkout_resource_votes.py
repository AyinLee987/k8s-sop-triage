"""Validate blind R169 handoff judgments before comparing action and plan targets."""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from scripts import checkout_resource_outcomes as score

task = score.task
require = score.require
h = score.h
FILE = task.study.FILE.with_name("CHECKOUT_RESOURCE_ACTIONS.json")
PICKS = set("LMABTPXQGJVU")
REVERSE = str.maketrans("LMAB", "MLBA")


def actual(pick, order):
    require(pick in PICKS and order in task.ORDERS)
    return pick.translate(REVERSE) if order == "BA" else pick


def validate(packet, ballot):
    require(type(ballot) is dict and ballot.keys() == packet["items"].keys())
    for k, v in ballot.items():
        require(type(v) is list and len(v) == 3)
        pick, excerpt, risks = v
        text = packet["items"][k]["text"]
        require(type(pick) is str and pick in PICKS)
        require(type(excerpt) is str and excerpt in text)
        require(excerpt == "" if pick == "U" else bool(excerpt.strip()))
        require(type(risks) is list)
        for flag in risks:
            require(type(flag) is list and len(flag) == 4)
            kind, obj, quote, why = flag
            require(kind in {"c", "x", "f"} and obj in PICKS - {"U"})
            require(
                quote in text and quote.strip() and type(why) is str and why.strip()
            )
    h.safe(h.encode(ballot))


def signature(vote):
    return vote[0], {(v[0], v[1]) for v in vote[2]}


def differences(a, b):
    require(a.keys() == b.keys())
    return {k for k in a if signature(a[k]) != signature(b[k])}


def verify(packet, votes):
    require(votes.keys() == {"prefix", "readers", "final", "why"})
    require(votes["prefix"] == h.digest(packet))
    require(type(votes["readers"]) is list and len(votes["readers"]) == 2)
    a, b = votes["readers"]
    final = votes["final"]
    for ballot in (a, b, final):
        validate(packet, ballot)
    disagreement = differences(a, b)
    need = disagreement | differences(a, final)
    require(votes["why"].keys() == need)
    require(all(type(t) is str and t.strip() for t in votes["why"].values()))
    h.safe(h.encode(votes["why"]))
    return {
        "n": len(final),
        "pick_diff": sorted(k for k in a if a[k][0] != b[k][0]),
        "risk_diff": sorted(k for k in a if signature(a[k])[1] != signature(b[k])[1]),
        "adjudicated": sorted(need),
    }


def plans(rows, ballot):
    """Use the order the author saw. An unchecked control is not a plan match."""
    require(ballot.keys() == {key for key, r in rows.items() if not r["issue"]})
    counts = {}
    issues = {}
    for k, r in rows.items():
        order = r["order"]
        data = counts.setdefault(order + r["arm"], Counter())
        if k not in ballot:
            data["unverified"] += 1
            continue
        primary, flags = signature(ballot[k])
        pick = actual(primary, order)
        issues[(r["stage"], order, r["arm"])] = {
            (code, actual(obj, order)) for code, obj in flags
        }
        data["n"] += 1
        data["risks"] += int(any(code in ("c", "x") for code, _ in flags))
        data["facts"] += int(any(code == "f" for code, _ in flags))
        if r["target"] is None:
            data["control_" + pick] += 1
        else:
            hit = pick == r["target"]
            data[r["type"]] += int(hit)
            data["hits"] += int(hit)
            data["first_and_plan"] += int(hit and r["selected"])
            data["target_" + pick] += 1
    changes = []
    incomplete = []
    for stage in range(1, 12):
        for order in task.ORDERS:
            left, right = [issues.get((stage, order, arm)) for arm in task.ARMS]
            if left is None or right is None:
                incomplete.append([stage, order])
                continue
            changes.extend(
                [stage, order, code, obj] for code, obj in sorted(right - left)
            )
    return {
        "by_cell": {k: dict(v) for k, v in counts.items()},
        "new": changes,
        "missing": incomplete,
    }


def analyze(data, recorded):
    require(data.keys() == {"records", "votes"})
    records = data["records"]
    entries = task.tasks(recorded)
    packet = task.review(entries, records)
    votes = data["votes"]
    review = verify(packet, votes)
    rows = score.replay(entries, records)
    totals = Counter()
    events = set()
    for record in records.values():
        p = record["proof"]
        if not p["issue"]:
            require(p["events"] not in events)
            events.add(p["events"])
        totals.update(p["usage"])
    totals["seconds"] = round(totals["seconds"], 3)
    totals["verified"] = len(events)
    schedule = {key: score.stable(rows, key) for key in score.KEYS}
    actions = schedule["selected"]
    plan = plans(rows, votes["final"])
    gains = [s for s in actions["C_only"] if score.group(s) == "checkout"]
    passed = bool(
        len(gains) >= 2
        and not actions["B_only"]
        and not actions["unclear"]
        and not plan["missing"]
        and not any(v[2] in ("c", "x") for v in plan["new"])
    )
    return {
        "usage": dict(totals),
        "votes": review,
        "calls": score.summarize(rows),
        "paired": schedule,
        "paired_with_queries_only": score.stable(rows, require_action=True),
        "plans": plan,
        "checkout_gains": gains,
        "passed": passed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-private", type=Path)
    args = parser.parse_args()
    read = task.study.replica.timing.read
    data = read(FILE)
    if args.verify_private:
        require(data["records"] == task.run(args.verify_private))
    print(h.encode(analyze(data, read(task.study.FILE))))


if __name__ == "__main__":
    main()
