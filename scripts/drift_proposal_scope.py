"""Describe every request in the first comparable batch, regardless of its reply.

Compare it in the original draft slot. Same namespace and resource text
do not establish the same goal, time interval, evidence or object identity.
"""

from __future__ import annotations

import json
from collections import Counter

from scripts import drift_proposal_matches as proposals
from scripts import redecision
from triage import decision_drift, drift_revision, holmes_io, query_review
from triage.redecision import require


def _target(fn):
    if fn["name"] == drift_revision._LOG:
        group, key = "log", "pod_name"
    elif fn["name"] in query_review.TOOLS:
        group, key = "query", "kind"
    else:
        return None
    args = query_review._object(fn["arguments"])
    if not args or not decision_drift._namespace(args.get("namespace")) or args["namespace"] == "null":
        return None
    if type(args.get(key)) is not str or not args[key].strip() or args[key] == "null":
        return None
    return group, args["namespace"], args[key]


def _first(calls, turn, target):
    require(target is not None)
    by_turn = {}
    for n, (t, fn) in calls.items():
        if t > turn and _target(fn) == target:
            by_turn.setdefault(t, []).append((n, fn))
    if not by_turn:
        return []
    earliest = min(by_turn)
    return [(earliest, n, fn) for n, fn in by_turn[earliest]]


def _difference(prefix, origin, options, fn):
    number = origin["issued"]
    compared = drift_revision.compare(prefix, compacted=False, issued=number, replacement=fn)
    if compared["state"] == "invalid":
        return {"state": "invalid"}
    require(compared["turn"] == origin["turn"] and compared["before"] == [origin["kind"]])
    info = {
        "state": compared["state"],
        "switch": compared["tool_changed"],
        "cleared": not compared["after"],
        "peers_changed": compared["peers_changed"],
        "changes": [(r["field"], r["change"]) for r in compared.get("changes", [])],
        "confirm": compared.get("confirm", []),
    }
    # Full parameter presence is compared against a preview of the SAME tool.
    # Never disclose raw field names outside the supported schemas.
    same = [offer for offer in options.values() if fn["name"] == offer["name"]]
    if not same:
        info["candidate"] = "no_same_tool"
        return info
    require(len(same) == 1)
    offer = same[0]
    before = query_review._object(offer["arguments"])
    after = query_review._object(fn["arguments"])
    require(before and after)
    known = (
        drift_revision._FIELDS
        if fn["name"] == drift_revision._LOG
        else query_review._FIELDS[query_review.TOOLS[fn["name"]]]
    )
    if not (before.keys() | after.keys()) <= set(known):
        info["candidate"] = "unknown_keys"
        return info
    presence = sorted(before.keys() ^ after.keys())
    changed = sorted(k for k in before.keys() & after.keys() if not holmes_io._same_json(before[k], after[k]))
    info.update(presence=presence, changed=changed, candidate="different" if presence or changed else "exact")
    require((info["candidate"] == "exact") == proposals._same(offer, fn))
    return info


def _coordinates(history):
    calls, ends = {}, {}
    for i, m in enumerate(history):
        if m["role"] != "assistant":
            continue
        turn = len(ends) + 1
        ends[turn] = i + 1
        for c in m.get("tool_calls") or ():
            calls[len(calls) + 1] = (turn, c["function"])
    return calls, ends


def inspect(history):
    original = proposals.inspect(history, compacted=False)
    require(original)
    calls, ends = _coordinates(history)
    summary = []
    for origin in original["rows"]:
        if not origin["first"] or not origin["options"]:
            continue
        turn, n = origin["turn"], origin["issued"]
        prefix = history[: ends[turn]]
        _, proposed = proposals._available(prefix)
        options = proposed[n]
        require(list(options) == [opt["check"] for opt in origin["options"]])
        targets = {_target(fn) for fn in options.values()}
        require(len(targets) == 1)
        target = targets.pop()
        require(target)
        peers = _first(calls, turn, target)
        comparisons = []
        for t, k, fn in peers:
            data = _difference(prefix, origin, options, fn)
            comparisons.append({"turn": t, "issued": k, **data})
        summary.append(
            {
                "issued": n,
                "turn": turn,
                "kind": origin["kind"],
                "target": target[0],
                "same_tool_later": origin["same_tool"],
                "peers": comparisons,
            }
        )
    require(len(summary) == proposals.counts(original, first=True)["with_proposal"])
    return summary


def summarize(rows):
    counts = Counter(origins=len(rows))
    unique = set()
    for row in rows:
        group = row["peers"]
        counts["with_peer"] += int(bool(group))
        counts["same_tool_later"] += int(row["same_tool_later"])
        counts["multiple"] += int(len(group) > 1)
        counts["next_batch"] += int(bool(group) and group[0]["turn"] == row["turn"] + 1)
        for other in group:
            counts["comparisons"] += 1
            unique.add(other["issued"])
            counts[other["state"]] += 1
            if other["state"] == "invalid":
                continue
            for key in ("switch", "cleared", "peers_changed", "changes", "presence", "confirm"):
                counts[key] += int(bool(other.get(key)))
            counts["candidate_" + other["candidate"]] += 1
    counts["distinct_requests"] = len(unique)
    return counts


def collect():
    details = {}
    totals = Counter()
    for run, history, _ in redecision.histories():
        rows = inspect(history)
        if rows:
            details[run] = rows
            totals.update(summarize(rows))
    require(totals["origins"] == 15 and totals["same_tool_later"] == 12 and not totals["candidate_exact"])
    return {"counts": totals, "cases": details}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify the first comparable batch.") from None
