"""Reconcile supported readiness group counts with the pinned learning archive. Aggregate only."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_followup, drift_ready_defaults, redecision
from triage import query_review, readiness_groups, tool_coach
from triage.redecision import require


def audit(history, archive):
    totals = Counter(runs=1)
    checked = []
    for pos, request, reply in tool_coach._arrivals(history, latest_only=False):
        fn = request["function"]
        if fn["name"] != "kubernetes_jq_query":
            continue
        args = query_review._object(fn["arguments"])
        if (
            not args
            or not isinstance(args.get("kind"), str)
            or args["kind"].strip().lower() not in drift_ready_defaults._KINDS
        ):
            continue
        totals["slice_queries"] += 1
        if not readiness_groups._shape(args):
            totals["outside_pattern"] += 1
            continue
        checked.append(pos["issued"])
        result = readiness_groups.inspect(request, reply)
        if result is None:
            totals["unverified"] += 1
            continue
        read = drift_followup._read(pos, request, reply)
        require(read and not read.problem and read.state == "nonempty")
        totals["verified"] += 1
        totals["other_nonempty"] += int(result.other > 0)
        for k in ("rows", "explicit_true", "other"):
            totals[result.form + "_" + k] += getattr(result, k)
        totals[result.form + "_calls"] += 1
    drift_followup.bind(history, archive, {"rows": []}, additional=checked)
    require(totals["slice_queries"] == totals["outside_pattern"] + totals["verified"] + totals["unverified"])
    return totals


def run():
    totals = Counter()
    for _, h, archive in redecision.histories():
        record = audit(h, archive)
        totals.update(record)
        totals["runs_with_pattern"] += int(record["verified"] + record["unverified"] > 0)
    require(totals["runs"] == 24 and totals["slice_queries"] == 31)
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - suppress private archive details
        raise SystemExit("Could not verify readiness groups.") from None
