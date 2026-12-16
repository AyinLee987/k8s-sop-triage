"""Fully linked, visible Boutique table replies. Private inputs for local checks only."""

from __future__ import annotations

from triage import holmes_io, query_review, tool_followup, tool_localization, trajectory


def tables(raw):
    trace = trajectory.review(raw)
    if tool_localization.locate(raw)["state"] != "ready":
        return []
    requests, replies = holmes_io.completed_tools(holmes_io.evidence_history(raw))
    tables = []
    for row, pair in query_review._linked_queries(raw, trace):
        if row["kind"] != "table" or not pair:
            continue
        params, body = pair
        if params["namespace"] != "boutique" or body["notes"] != []:
            continue
        if tool_followup._verified(raw, requests, replies, row["call"], params):
            tables.append((row, params, body))
    return tables
