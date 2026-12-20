"""Compare local incident tool pointers. No grades, raw reports or case identifiers leave the audit."""

from __future__ import annotations

import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift, redecision, review_queue
from triage import decision_drift, holmes_io
from triage.redecision import digest, require


def compare(entry, current):
    """Coordinates only. Sharing an action does not imply the checks diagnose the same problem."""
    visible = entry["hints"] if review_queue.first_visible(entry) else []
    earliest = min((h["visible_from"] for h in visible), default=None)
    old = {(h["turn"], h["call"]) for h in visible if h["visible_from"] == earliest}
    all_old = {(h["turn"], h["call"]) for h in visible}
    extra = {(h["turn"], h["call"]) for k in ("column_checks", "filter_checks") for h in entry.get(k, [])}
    new = {(a["turn"], a["archive"]) for a in current or ()}
    require(len(new) == len(current or ()))
    # Both map uniquely to the original tool ID. Check the issue-order alignment as well.
    issued = {a["archive"]: a["issued"] for a in current or ()}
    require(all(issued.get(h["call"], h["issued"]) == h["issued"] for h in visible))
    counts = Counter(
        runs=1,
        old_runs=int(bool(old)),
        old_first=len(old),
        old_all=len(all_old),
        unverified=int(current is None),
        current_runs=int(bool(new)),
        current_first=len(new),
        old_first_overlap=len(new & old),
        old_all_overlap=len(new & all_old),
        available_overlap=len(new & (all_old | extra)),
        new_to_hints=len(new - all_old),
        new_to_available=len(new - all_old - extra),
        cases_beyond_available=int(bool(new - all_old - extra)),
        old_first_other=len(old - new),
    )
    for row in current or ():
        counts["via_" + row["verified_by"]] += 1
        counts["archive_moved"] += int(row["archive"] != row["issued"])
        if (row["turn"], row["archive"]) not in all_old:
            counts["added_" + row["kind"]] += 1
    if current is None:
        group = "withheld"
    elif not new or not old:
        group = "old_only" if old else "new_only" if new else "neither"
    elif min(new)[0] != min(old)[0]:
        group = "earlier" if min(new)[0] < min(old)[0] else "later"
        if group == "earlier":
            counts["turns_earlier_" + str(min(old)[0] - min(new)[0])] += 1
    elif old == new:
        group = "same"
    else:
        group = "more_ties" if old < new else "other_overlap"
    counts["case_" + group] += 1
    return counts


def run():
    totals, elapsed = Counter(), []
    for _, raw in redecision._records():
        before = digest(raw)
        entry = review_queue.local_entry(raw)
        start = time.perf_counter()
        current = incident_drift.first_tools(raw, entry)
        elapsed.append(1000 * (time.perf_counter() - start))
        history = holmes_io.evidence_history(raw)
        report = decision_drift.locate(history, compacted=False)
        require(report and digest(raw) == before)
        first = [row for row in decision_drift.first_verified(report) if row["issued"] is not None]
        totals["locator_first"] += len(first)
        totals["locator_runs"] += int(bool(first))
        if current is not None:
            require(len(current) == len(first))
            events, _ = holmes_io.completed_tools(history)
            for row, actual in zip(first, current, strict=True):
                require(
                    all(
                        row[k] == actual[k]
                        for k in ("turn", "issued", "kind", "verified_from", "verified_by")
                    )
                )
                require(
                    raw["tool_calls"][actual["archive"] - 1]["tool_call_id"]
                    == list(events)[row["issued"] - 1]
                )
        totals.update(compare(entry, current))
    require(totals["runs"] == 24)
    return {
        "coverage": totals,
        "ms": {
            "median": round(statistics.median(elapsed), 2),
            "p95": round(sorted(elapsed)[22], 2),
            "max": round(max(elapsed), 2),
        },
    }


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
