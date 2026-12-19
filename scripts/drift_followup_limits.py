"""On a fixed first follow-up, isolate the last-N operation. Never read an unseen row."""

from __future__ import annotations

import json

from scripts import drift_proposal_scope, redecision
from triage import (
    decision_log_time,
    drift_log_followup,
    log_preview,
    query_review,
    tool_coach,
)
from triage.drift_scope_changes import _target
from triage.redecision import require


def _compare(old, new, totals, lines):
    available, shown = totals["available"], totals["shown"]
    if (
        not all(type(n) is int and n > 0 for n in (old, new, available, shown))
        or shown != len(lines)
        or shown != min(new, available)
        or any(log_preview.TRUNCATION_PREFIX in line for line in lines)
    ):
        return {"state": "missing"}
    before = min(old, available)
    counts = {"before": before, "shown": shown, "available": available, "same_limit": old == new}
    if before > shown:
        return {**counts, "state": "unseen"}
    tail = lines[-before:]

    # Only the observed, later sequence, with its own order (including ties).
    def signals(page):
        return set(log_preview.log_signals("\n".join(page)))

    previous, current = signals(tail), signals(lines)
    require(previous <= current)
    result = {**counts, "state": "observed", "added": sorted(current - previous)}
    if not totals["multiple_containers"]:
        result["new_cooccurrence"] = bool(log_preview.failed_pairs(lines)) and not log_preview.failed_pairs(
            tail
        )
    return result


def _link(arrivals, source, current):
    original = arrivals.get(source["issued"])
    follow = arrivals.get(current["issued"])
    missing = {"state": "missing"}
    if not original or not follow:
        return missing
    pos, req, reply = original
    when, later, receipt = follow
    if (
        pos["turn"] != source["turn"]
        or when["turn"] != current["turn"]
        or pos["visible_from"] > when["turn"]
        or not decision_log_time._fields(req)
        or not decision_log_time._matches(req, reply)
    ):
        return missing
    first, second = req["function"], later["function"]
    if not _target(first) or _target(first) != _target(second):
        return missing
    old, new = (query_review._object(f["arguments"]) for f in (first, second))
    if not (page := drift_log_followup._page(new, later, receipt)):
        return missing
    return _compare(old.get("limit"), new.get("limit"), *page)


def inspect(history):
    rows = drift_proposal_scope.inspect(history)
    arrivals = {
        p["issued"]: (p, req, reply) for p, req, reply in tool_coach._arrivals(history, latest_only=False)
    }
    return [
        {"source": row["issued"], "current": peer["issued"], **_link(arrivals, row, peer)}
        for row in rows
        if row["kind"] == "literal_log_time"
        for peer in row["peers"]
    ]


def collect():
    cases = {run: group for run, h, _ in redecision.histories() if (group := inspect(h))}
    require(
        {k: [(v["source"], v["current"]) for v in group] for k, group in cases.items()}
        == {"FL03-r1": [(9, 10)], "FL03-r3": [(5, 7), (6, 8)], "FL05-r1": [(8, 10)], "FL07-r2": [(7, 9)]}
    )
    control = cases["FL05-r1"][0]
    require(control["same_limit"] and control["before"] == control["shown"] and not control["added"])
    return cases


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True))
    except Exception:  # noqa: BLE001
        raise SystemExit("Could not verify the frozen follow-up comparison.") from None
