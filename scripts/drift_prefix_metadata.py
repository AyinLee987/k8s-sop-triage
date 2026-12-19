"""Metadata seen on a later jq page, from the decision prefix alone.

This reader uses the messages only. It cannot attest to an archived object
or an object's UID. The archive audit retains its separate binding checks.
"""

from __future__ import annotations

from scripts import drift_followup, drift_metadata_followup, drift_metadata_rows
from triage import decision_drift, tool_coach

_SCOPE = ("namespace", "kind", "label_selector", "field_selector")


def _comparison(source, page):
    if source.args["kind"] != "replicasets" or source.state != "nonempty":
        return None
    try:
        rows = drift_metadata_rows._visible(source)
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    result = drift_metadata_rows._match(rows, page)
    if result["state"] != "compared":
        return None
    return {
        "original_rows": len(rows),
        "same_name_and_creation": result["same_name_and_creation"],
        "with_revision": result["with_revision"],
    }


def _page(source, read):
    if read.pos["turn"] < source.pos["visible_from"]:
        return None
    if any(source.args.get(key) != read.args.get(key) for key in _SCOPE):
        return None
    facts = drift_metadata_followup._values(read)
    if not facts or not facts["nonblank"]:
        return None
    item = {
        **read.pos,
        "prior_turn": source.pos["turn"],
        "prior_issued": source.pos["issued"],
        "prior_visible_from": source.pos["visible_from"],
        "resource": source.args["kind"],
        "table_filter": bool(source.args.get("filter_pattern")),
        "projection": facts,
    }
    if facts["named"] and (comparison := _comparison(source, read)):
        item["comparison"] = comparison
    return item


def trace(messages, first):
    """Only a confirmed dotted-key issue and a later, verified receipt qualify."""
    origins = {(a["turn"], a["issued"]) for a in first if a["kind"] == "metadata_path"}
    if not origins:
        return []
    sources, pages = [], []
    for pos, request, reply in tool_coach._arrivals(messages, latest_only=False):
        if (pos["turn"], pos["issued"]) in origins:
            if drift_metadata_followup._issue(pos, request) != "metadata_path":
                continue
            read = drift_followup._read(pos, request, reply)
            if (
                read
                and not read.problem
                and read.state in ("empty", "nonempty")
                and decision_drift._namespace(read.args.get("namespace"))
            ):
                sources.append(read)
        elif sources and request["function"]["name"] == "kubernetes_jq_query":
            read = drift_followup._read(pos, request, reply)
            if read and not read.problem and read.state == "nonempty":
                pages.extend(item for source in sources if (item := _page(source, read)))
    return pages
