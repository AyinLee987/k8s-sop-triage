"""Compare two uses of a tool error against the frozen decision rules, without reading grades.

Sending the offending request and seeing its receipt are different boundaries.
A timing overlap is not a causal link, an annotation or an accuracy metric.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_drift as cli
from triage.redecision import require


def _first(errors, issues):
    """Compare every tied request coordinate, including a report action with no call."""
    if not errors or not issues:
        if errors:
            return "error_only"
        return "issue_only" if issues else "neither"
    sources = {(e["turn"], e["issued"]) for e in errors}
    actions = {(e["turn"], e["issued"]) for e in issues}
    if sources == actions:
        return "same_requests"
    if sources & actions:
        return "partial_overlap"
    if {t for t, _ in sources} & {t for t, _ in actions}:
        return "different_actions_same_turn"
    return "issue_before_request" if issues[0]["turn"] < min(t for t, _ in sources) else "issue_after_request"


def summarize(records):
    """Only called with verified reports. Count decisions once within each investigation."""
    require(records and len({r["run"] for r in records}) == len(records))
    totals = Counter()
    pairs = {"first_issue": Counter(), "first_conflict": Counter()}
    comparison = {}
    traces = []
    for row in records:
        errors = {e["issued"]: e for e in row["errors"]}
        require(len(errors) == len(row["errors"]))
        visible = {e["visible_from"] for e in errors.values()}
        require(all(1 <= e["turn"] < e["visible_from"] <= row["turns"] for e in errors.values()))
        totals.update(runs=1, decisions=row["turns"], errors=len(errors), error_turns=len(visible))
        syntax = {e["turn"] for e in row["syntax"]}
        conflicts = {e["turn"] for e in row["events"]}
        first = row["first_error"]
        pairs["first_issue"][_first(first, row["first_issue"])] += 1
        pairs["first_conflict"][_first(first, row["first"])] += 1
        links = []
        for event in row["events"]:
            for n in event["prior"]:
                if n not in errors:
                    continue
                seen = errors[n]["visible_from"]
                require(seen <= event["turn"])
                links.append(
                    {"source": n, "visible_from": seen, "turn": event["turn"], "issued": event["issued"]}
                )
        # A turn can have both a malformed request and a different conflicting one.
        for name, turns in {
            "first_issue": {e["turn"] for e in row["first_issue"]},
            "first_conflict": {e["turn"] for e in row["first"]},
            "syntax": syntax,
            "conflicts": conflicts,
            "any_issue": syntax | conflicts,
            "conflicts_citing_errors": {p["turn"] for p in links},
        }.items():
            counts = comparison.setdefault(name, Counter())
            counts.update(turns=len(turns), same_turn_as_new_error=len(turns & visible))
        if visible or syntax or conflicts:
            traces.append(
                {
                    "run": row["run"],
                    "error_arrivals": [[n, e["turn"], e["visible_from"]] for n, e in sorted(errors.items())],
                    "syntax_turns": sorted(syntax),
                    "conflict_turns": sorted(conflicts),
                    "explicit_links": links,
                }
            )
    return {
        "version": 1,
        "totals": totals,
        "first_request_comparison": pairs,
        "on_new_error": comparison,
        "records": traces,
    }


def collect():
    report = cli.collect(Namespace(learn=True, run=None, stdin=False, verify=True))
    return summarize(report["records"])


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never disclose inputs in failure details
        raise SystemExit("Could not verify timing on the learning cohort.") from None
