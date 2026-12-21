"""Describe every request in the first comparable batch, regardless of its reply.

Compare it in the original draft slot. Same namespace and resource text
do not establish the same goal, time interval, evidence or object identity.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter

from scripts import drift_proposal_matches as proposals
from scripts import redecision
from triage.drift_scope_changes import (
    _coordinates,
    _difference,
    _explicit_name,
    _first,
    _target,
)
from triage.redecision import require


def inspect(history, *, same_kind_only=False, later=False):
    """Select the original issue cohort only. Always take the earliest comparable later batch.

    same_kind_only restores the older comparison that ignores explicit name conflicts.
    same_tool_later describes the whole history and never selects the comparison.
    """
    require(type(same_kind_only) is bool and type(later) is bool)
    original = proposals.inspect(history, compacted=False)
    require(original)
    calls, ends = _coordinates(history)
    summary = []
    for origin in original["rows"]:
        if origin["first"] == later or not origin["options"]:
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
        named = None if same_kind_only else _explicit_name(calls[n][1])
        peers = _first(calls, turn, target, named=named)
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
    first = proposals.counts(original, first=True)["with_proposal"]
    expected = proposals.counts(original, first=False)["with_proposal"] - first if later else first
    require(len(summary) == expected)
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


def collect(*, same_kind_only=False, later=False):
    details = {}
    totals = Counter()
    for run, history, _ in redecision.histories():
        rows = inspect(history, same_kind_only=same_kind_only, later=later)
        if rows:
            details[run] = rows
            totals.update(summarize(rows))
    if later:
        require(totals["origins"] == 6 and totals["same_tool_later"] == 4 and totals["candidate_exact"] == 1)
    else:
        require(totals["origins"] == 15 and totals["same_tool_later"] == 12 and not totals["candidate_exact"])
    return {"counts": totals, "cases": details}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--same-kind-only",
        action="store_true",
        help="use the earlier grouping even for two distinct explicit object names",
    )
    cli.add_argument(
        "--later",
        action="store_true",
        help="only origins after the first verified issue batch, keeping all ties in the first follow-up",
    )
    args = cli.parse_args()
    try:
        print(json.dumps(collect(same_kind_only=args.same_kind_only, later=args.later), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify the first comparable batch.") from None
