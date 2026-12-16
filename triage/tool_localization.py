"""Localize supported tool failures in a completed trace. Never infer a failed diagnosis or a grade."""

from __future__ import annotations

import re
from collections import Counter

from triage import (
    endpoint_query,
    holmes_io,
    log_arguments,
    log_pages,
    query_arguments,
    query_review,
    tool_evidence,
    trajectory,
    turn_replay,
)


def _empty(state="abstain"):
    return {"state": state, "hits": [], "first": [], "first_visible": [], "withheld": {}}


def _position(item, code, basis):
    return {k: item[k] for k in ("turn", "visible_from", "call")} | {"code": code, "basis": basis}


def _aligned(raw, trace):
    if trace.get("state") not in ("review", "no_flags"):
        return False
    # Both tool families must pass the same closed-history checks. A new
    # candidate in a partial transcript cannot be called the earliest one.
    return turn_replay.project(raw, trace)["available"]


def _text_only(*entries):
    return all(entry.get("images") in (None, []) for entry in entries)


def _basis(code, pair, issue):
    params, _ = pair
    if code in ("jq_index", "jq_iterate"):
        # Verify the limited projection and the exact diagnostic together.
        expected = "address_index" if code == "jq_index" else "port_iteration"
        return "endpoint_projection" if issue == expected else None

    # These diagnostics identify a failed call, not the faulty token or
    # underlying resource. Do not run a stored expression or a selector.
    if code == "columns" and any(
        index.strip() for index in re.findall(r"\[([^\[\]\r\n]+)\]", params["columns"])
    ):
        return "query_diagnostic"
    if code == "selector" and any((params[k] or "").strip() for k in ("label_selector", "field_selector")):
        return "query_diagnostic"
    if code == "jq_syntax" and not re.fullmatch(
        r"\.(?:[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)?", params["jq_expr"].strip()
    ):
        return "query_diagnostic"
    return None


def _query(raw, row, pair, call, reply, issue):
    if not pair or not _text_only(reply, call, call["result"]):
        return None
    name = call["tool_name"]
    if reply.get("name") != name:
        return None
    state, body = turn_replay.visible_body(pair[0], reply, name, replay_mode=raw.get("endpoint_feedback_mode"))
    if state != "verified" or body != call["result"]["data"].replace("\r\n", "\n"):
        return None
    return _basis(row["category"], pair, issue)


def _log(call, reply):
    # Missing-namespace errors after a JSON parse failure have no argument
    # echo. Require an explicit matching tool header and no competing data.
    return (
        call.get("tool_name") == "fetch_pod_logs"
        and reply.get("name", "fetch_pod_logs") == "fetch_pod_logs"
        and reply["content"].startswith(tool_evidence._META)
        and _text_only(reply, call, call["result"])
        and all(entry.get("data") in (None, "") for entry in (reply, call, call["result"]))
    )


def _first(hits, coordinate):
    if not hits:
        return []
    earliest = min(item[coordinate] for item in hits)
    return sorted((item for item in hits if item[coordinate] == earliest), key=lambda item: item["call"])


def _locate(raw):
    trace = trajectory.review(raw)
    if not _aligned(raw, trace):
        return _empty()
    return _collect(raw, trace, trace["events"])


def _collect(raw, trace, events):
    from triage import grading_feedback

    grading_feedback.verified_assignment(raw)
    messages = holmes_io.evidence_history(raw)
    requests, replies = holmes_io.completed_tools(messages)

    def linked(row):
        call = raw["tool_calls"][row["call"] - 1]
        cid = call["tool_call_id"]
        if query_arguments.receipt_consistent(call, requests[cid], replies[cid]):
            return call, replies[cid]
        return None

    hits, withheld = [], Counter()
    for row in (log_arguments._inspect_events(raw, events) or {}).get("rows", []):
        if (link := linked(row)) and _log(*link):
            hits.append(_position(row, "log_" + row["defect"], "invalid_json"))
        else:
            withheld["unverified_log"] += 1

    issues = {r["call"]: r.get("issue") for r in endpoint_query.assess(raw, trace)}
    for row, pair in query_review._linked_queries(raw, trace):
        code = row["category"]
        if code in ("empty", "nonempty"):
            continue
        if code in ("denied", "kind", "other_stderr", "unknown"):
            withheld[code] += 1
            continue
        link = linked(row)
        basis = link and _query(raw, row, pair, *link, issues.get(row["call"]))
        if basis:
            hits.append(_position(row, code, basis))
        else:
            withheld["unverified_query"] += 1
    return {
        "state": "ready",
        "hits": sorted(hits, key=lambda item: (item["turn"], item["call"])),
        "first": _first(hits, "turn"),
        "first_visible": _first(hits, "visible_from"),
        "withheld": dict(sorted(withheld.items())),
    }


def locate(raw):
    """Return fixed categories and one-based coordinates only. Keep every same-turn tie."""
    try:
        return _locate(raw)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        return _empty()


def supplement(raw):
    """Separate tool-only audit. Never turn an abstained report into a reviewable answer."""
    try:
        trace = trajectory.review(raw)
        if trace["state"] != "abstain":
            return None
        reasons = {row["code"] for row in trace["findings"] if row["action"] == "abstain"}
        if reasons not in ({"malformed_report"}, {"nonfinal_report"}):
            return None
        # An empty or absent final answer also produces malformed_report.
        text = raw.get("result", raw.get("analysis"))
        if holmes_io.terminal_problem(raw, text, chat="result" not in raw):
            return None
        events = log_pages.reviewed_events(raw, trace, {}, allow_abstain=True)
        if not events or not turn_replay.project(raw, trace)["available"]:
            return None
        result = _collect(raw, trace, events)
        return {**result, "state": "tool_only", "report_reason": next(iter(reasons))}
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        return None
