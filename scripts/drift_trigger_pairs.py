"""Paired sensitivity of the first error batch to denied reads on pinned learning histories.

A trigger lets a reviewer see a completed prefix. Its first list of failing
requests is separate from the opportunity to inspect earlier issues.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import pairwise
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_error_scope, drift_failure_triggers, redecision
from triage import decision_drift
from triage.redecision import require

_MODES = ("outer", "all", "separate", "skip")


def _first(rows):
    t = min((r["turn"] for r in rows), default=None)
    return {(r["turn"], r["issued"]) for r in rows if r["turn"] == t}


def _profile(actions, errors, terminal, targets, *, separate=False):
    check = drift_failure_triggers._compare(actions, errors, terminal)
    times = {r["visible_from"] for r in errors}
    require(len(times) == check["triggers"])
    candidates = _first(errors)
    require(bool(candidates and candidates == targets) == bool(check["same_requests"]))
    if separate:
        # Retain the review opportunity, even when no candidates remain.
        candidates -= {(e["turn"], e["issued"]) for e in errors if e["category"] == "denied"}
    start = min((t + 1 for t, _ in targets), default=terminal + 1)
    ready = min((v for v in times if v >= start), default=None)
    require((ready is not None) == bool(check["reachable"]))
    return Counter(
        batches=len(times),
        runs_with_trigger=int(bool(times)),
        without_target_with_trigger=int(bool(times and not targets)),
        without_target_batches=len(times) if not targets else 0,
        first_empty=int(bool(times and not candidates)),
        exact=int(bool(targets and candidates == targets)),
        reachable=int(ready is not None),
        first_reachable_at_handoff=int(ready == terminal),
    ), ready


def compare(actions, errors, terminal):
    require(all(e["layer"] in ("client", "body") for e in errors))
    targets = _first([a for a in actions if a["issued"] is not None])
    outer = [e for e in errors if e["layer"] == "client"]
    kept = [e for e in errors if e["category"] != "denied"]
    result = {
        "cohort": Counter(
            runs=1, with_target=int(bool(targets)), errors=len(errors), denied=len(errors) - len(kept)
        )
    }
    ready = {}
    for k, rows in zip(_MODES, (outer, errors, errors, kept), strict=True):
        result[k], ready[k] = _profile(actions, rows, terminal, targets, separate=k == "separate")
    if not targets:
        return result

    for left, right in pairwise(_MODES):
        before, after = result[left]["exact"], result[right]["exact"]
        change = (("neither", "gained"), ("lost", "both"))[before][after]
        result[left + "_to_" + right] = Counter([change])

    before, after = ready["all"], ready["skip"]
    reach = result["review_opportunity"] = Counter()
    if before is None:
        require(after is None)
        reach["already_unreachable"] += 1
    elif after is None:
        reach["lost"] += 1
    elif before == after:
        reach["same"] += 1
    else:
        require(after > before)
        reach["delayed"] += 1
        reach["rounds_later_" + str(after - before)] += 1
    return result


def run():
    totals = {}
    for _, history, archive in redecision.histories():
        report, scope = drift_error_scope._reconcile(history, archive)
        rows = compare(decision_drift.verified_actions(report), scope["errors"], scope["decisions"])
        for key, counts in rows.items():
            totals.setdefault(key, Counter()).update(counts)
    require(totals["cohort"] == Counter(runs=24, with_target=18, errors=40, denied=8))
    require((totals["outer"]["exact"], totals["all"]["exact"]) == (5, 10))
    for left, right in pairwise(_MODES):
        changes = totals[left + "_to_" + right]
        for key in ("gained", "lost", "both", "neither"):
            changes.setdefault(key, 0)
        require(changes.total() == 18)
        require(changes["both"] + changes["lost"] == totals[left]["exact"])
        require(changes["both"] + changes["gained"] == totals[right]["exact"])
    reach = totals["review_opportunity"]
    for key in ("same", "delayed", "lost", "already_unreachable"):
        reach.setdefault(key, 0)
    require(reach["delayed"] == sum(v for k, v in reach.items() if k.startswith("rounds_later_")))
    require(reach["same"] + reach["delayed"] == totals["skip"]["reachable"])
    require(reach["lost"] + totals["skip"]["reachable"] == totals["all"]["reachable"])
    require(reach["already_unreachable"] + totals["all"]["reachable"] == 18)
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - suppress private input details
        raise SystemExit("Paired trigger comparison could not be verified.") from None
