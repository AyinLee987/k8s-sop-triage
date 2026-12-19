"""First verified log rows after a literal-null time diagnostic. No time coverage claim."""

from __future__ import annotations

from scripts import drift_followup
from triage import decision_filters, tool_coach


def _bounds(args):
    def classify(key):
        if key not in args:
            return "omitted"
        value = args[key]
        if value is None:
            return "unset"
        if not value:
            return "blank"
        if value == "null":
            return "literal_null"
        return "relative" if value.startswith("-") else "absolute"

    return {k: classify(k) for k in ("start_time", "end_time")}


def _milestones(source, pages):
    observed = []
    for page in pages:
        if page.pos["turn"] < source.pos["visible_from"] or not source.same_target(page):
            continue
        facts = drift_followup._text_check({"kind": "literal_log_time"}, source, page)
        observed.append(
            {
                **page.pos,
                "prior_turn": source.pos["turn"],
                "prior_issued": source.pos["issued"],
                "prior_visible_from": source.pos["visible_from"],
                "changed": drift_followup._changed(source.args, page.args),
                "before": _bounds(source.args),
                "after": _bounds(page.args),
                "predicate": drift_followup._predicate(source),
                **facts,
            }
        )
    first_rows = decision_filters._first(observed, "visible_from")
    first_hits = decision_filters._first([p for p in observed if p.get("hits")], "visible_from")
    for p in observed:
        n = p["issued"]
        if n in first_rows or n in first_hits:
            yield {**p, "first_rows": n in first_rows, "first_text": n in first_hits}


def trace(messages, checks):
    """A matching receipt is necessary even when the draft was already known to be invalid."""
    origins = {(a["turn"], a["issued"]) for a in checks if a.get("kind") == "literal_log_time"}
    if not origins:
        return []
    sources, pages = [], []
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        if req["function"]["name"] != "fetch_pod_logs":
            continue
        is_source = (pos["turn"], pos["issued"]) in origins
        if not is_source and not sources:
            continue
        read = drift_followup._read(pos, req, reply)
        if not read or read.problem:
            continue
        if is_source and read.state == "diagnostic":
            sources.append(read)
        elif read.state == "nonempty":
            pages.append(read)
    return [item for src in sources for item in _milestones(src, pages)]
