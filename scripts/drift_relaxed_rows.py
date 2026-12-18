"""Hold each later displayed log excerpt fixed, then restore only the earlier text filters.

All positions exposed as issued are derived from the wire calls. Historical
comparison inputs use archive positions. Never join the two ordinals directly.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_request_links, log_relaxation_followup, redecision
from triage import (
    decision_recovery,
    log_preview,
    log_retry_bounds,
    log_selection,
    query_review,
    tool_coach,
)
from triage.redecision import require


def _rule(params):
    if any(
        text and not log_retry_bounds._literals(text) for text in (params["filter"], params["exclude_filter"])
    ):
        return None
    include, exclude = (decision_recovery._literal(params[k]) for k in ("filter", "exclude_filter"))

    def keeps(line):
        return (not include or include.search(line) is not None) and (
            not exclude or exclude.search(line) is None
        )

    return keeps


def _removed(before, after, body, actual):
    old, new = _rule(before), _rule(after)
    if old is None or new is None:
        return None
    text, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    lines = text.splitlines()
    if not footer or len(lines) != actual["shown"] or not lines:
        return None
    removed = set()
    for number, line in enumerate(lines, 1):
        content = log_selection._content(line, actual["multiple_containers"], after["pod_name"])
        if content is None or not new(content):
            return None
        if not old(content):
            removed.add(number)
    return removed


def _references(row, links, removed):
    """A number collision across namespaces is not evidence of a link."""
    linked, collisions = [], []
    for query in links:
        source = query.get("source")
        if not source:
            continue
        if source["issued"] != row["issued"]:
            if source["issued"] == row["archive"]:
                collisions.append(query["issued"])
            continue
        require(row["visible_from"] == source["visible_from"] <= query["turn"])
        require(1 <= source["line"] <= row["shown"])
        linked.append(
            {
                "turn": query["turn"],
                "issued": query["issued"],
                "line": source["line"],
                "would_hide": source["line"] in removed if removed is not None else None,
            }
        )
    return {"links": linked, "ordinal_collisions": collisions}


def audit(history, archive):
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    selected = log_relaxation_followup.audit(raw)
    _, queries = drift_request_links.audit(history, archive)
    arrivals = {req["id"]: (pos, req) for pos, req, _ in tool_coach._arrivals(history, latest_only=False)}
    require(len(arrivals) == len(archive))
    rows = []
    for item in selected["rows"]:
        prior = archive[item["prior"] - 1]
        current = archive[item["call"] - 1]
        start, old = arrivals[prior["tool_call_id"]]
        pos, req = arrivals[current["tool_call_id"]]
        first, second = [query_review._object(c["function"]["arguments"]) for c in (old, req)]
        require(start["visible_from"] == item["prior_visible"] <= pos["turn"] == item["turn"])
        outcome = item["actual"]
        require(outcome["state"] in ("empty", "nonempty"))
        row = {
            "prior_issued": start["issued"],
            "prior_archive": item["prior"],
            "prior_visible": start["visible_from"],
            "issued": pos["issued"],
            "archive": item["call"],
            "turn": pos["turn"],
            "visible_from": pos["visible_from"],
            "only_removal": not item["other_changes"],
            "clock": item["clock"],
            "fields": item["fields"],
            "old_total": item["old_total"],
            "new_total": outcome["total"],
            "shown": outcome["shown"],
            "available": outcome["available"],
            "multiple_containers": outcome["multiple_containers"],
        }
        if outcome["state"] == "nonempty":
            removed = _removed(first, second, current["result"]["data"], outcome)
            row["would_hide"] = None if removed is None else len(removed)
            row.update(_references(row, queries, removed))
        rows.append(row)
    return rows


def collect():
    records = {}
    counts = Counter()
    for label, history, archive in redecision.histories():
        rows = audit(history, archive)
        counts["runs"] += 1
        if rows:
            records[label] = rows
        for row in rows:
            counts["contrasts"] += 1
            counts["positions_differ"] += int(
                row["archive"] != row["issued"] or row["prior_archive"] != row["prior_issued"]
            )
            if not row["shown"]:
                counts["empty"] += 1
                continue
            counts.update(
                nonempty=1, links=len(row["links"]), ordinal_collisions=len(row["ordinal_collisions"])
            )
            if row["would_hide"] is None:
                counts["unverified"] += 1
                continue
            counts.update(
                verified=1,
                shown=row["shown"],
                hidden=row["would_hide"],
                none_hidden=int(not row["would_hide"]),
                all_hidden=int(row["shown"] == row["would_hide"]),
            )
    return {"counts": dict(counts), "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - never display input data after a failed binding
        raise SystemExit("Could not verify an archived log comparison.") from None
