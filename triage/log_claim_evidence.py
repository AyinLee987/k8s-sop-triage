"""Trace supported log parse failures to verified pages and terminal report mentions.

This is a local, post-investigation index. A name match cannot establish which
page the author relied on, whether the service failed, or whether an edit helps.
"""

from __future__ import annotations

import re

from triage import (
    claim_subject,
    grading_feedback,
    holmes_io,
    log_arguments,
    log_funnel,
    log_pages,
    query_arguments,
    tool_followup,
    trajectory,
)


def _require(ok):
    if not ok:
        raise ValueError("cannot reconcile log evidence")


def _claims(report, service, pods, target):
    claims = []
    for key, text in (("root_causes", "cause"), ("not_causes", "why")):
        for index, item in enumerate(report.get(key, [])):
            obj = item["object"]
            names = trajectory.object_services(obj)
            if service not in names:
                continue
            relation = claim_subject.resolution(obj, pods)
            if len(names) > 1:
                relation = "group_mention"
            elif relation == "queried_pod":
                relation = (
                    "target_pod"
                    if target in pods and claim_subject.resolution(obj, {target}) == "queried_pod"
                    else "other_pod"
                )
            elif relation == "unresolved":
                relation = "mention"
            reason = item.get(text)
            claims.append(
                {
                    "id": f"{key}.{index}",
                    "relation": relation,
                    "mentions_logs": isinstance(reason, str)
                    and bool(re.search(r"日志|\blogs?\b", reason, re.IGNORECASE | re.ASCII)),
                }
            )
    return claims


def _consistent(call, request, reply):
    cid = request["id"]
    name = "fetch_pod_logs"
    return (
        query_arguments._unambiguous(request, reply)
        and query_arguments._single_receipt(call)
        and not {"params", "arguments", "result"}.intersection(request)
        and not {"arguments", "function"}.intersection(reply)
        and all(
            entry.get("tool_call_id", cid) == cid
            and entry.get("name", name) == entry.get("tool_name", name) == name
            and entry.get("role", "tool") == "tool"
            and entry.get("images") in (None, [])
            for entry in (call, call["result"], reply)
        )
        and request.get("type", "function") == request["function"].get("type", "function") == "function"
        and all(e.get("images") in (None, []) for e in (request, request["function"]))
        and all(e.get("data") in (None, "") for e in (call, reply, request, request["function"]))
    )


def _pages(raw, trace, services, requests, replies):
    args, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, args, conflicts=conflicts)
    _require(events)
    pages = []
    for event, _, _, counts in log_pages.validated_pages(raw, events, args, services):
        n = event["call"]
        call = raw["tool_calls"][n - 1]
        cid = call["tool_call_id"]
        if (
            n in conflicts
            or not _consistent(call, requests[cid], replies[cid])
            or not tool_followup._verified(raw, replies, n, args[n])
        ):
            continue
        totals = log_funnel.visible_totals(args[n], call["result"]["data"])
        if not totals or totals["multiple_containers"]:
            continue
        _require(tuple(totals[k] for k in ("total", "shown", "available")) == counts[:3])
        pages.append((event, args[n], counts))
    return sorted(pages, key=lambda p: (p[0]["visible_from"], p[0]["turn"], p[0]["call"]))


def _compare(event, params, counts, source, problem):
    # The two clocks matter when a second query was already in flight.
    if event["visible_from"] <= source["turn"]:
        phase = "prior"
    elif event["turn"] >= source["visible_from"]:
        phase = "later"
    else:
        phase = "parallel"
    same = all(params[k] == problem.params[k] for k in ("namespace", "pod_name"))
    row = {
        "call": event["call"],
        "turn": event["turn"],
        "visible_from": event["visible_from"],
        "phase": phase,
        "same_pod": same,
        "shown": counts[1],
        "available": counts[2],
        "omitted": counts[3],
    }
    if same:
        # A missing scalar remains unknown, even when a later query supplied null.
        keys = ("filter", "exclude_filter", "start_time", "end_time", "limit")
        row["changed"] = [
            k
            for k in keys
            if (problem.quoted or k != problem.key) and not holmes_io._same_json(params[k], problem.params[k])
        ]
        row["exact"] = bool(problem.quoted and not row["changed"])
    return row


def _row(raw, report, source, hit, requests, replies, pages):
    call = raw["tool_calls"][source["call"] - 1]
    cid = call["tool_call_id"]
    request = requests[cid]
    _require(_consistent(call, request, replies[cid]))
    problem = log_arguments.diagnose(request["function"]["arguments"])
    _require(problem is not None and source["service"] == problem.service)
    same_service = [p for p in pages if p[0]["service"] == problem.service]
    references = [_compare(*p, source, problem) for p in same_service]
    later = [p for p in references if p["same_pod"] and p["phase"] == "later"]
    if not problem.quoted:
        status = "unknown_value"
    elif any(p["exact"] for p in later):
        status = "exact"
    elif later:
        status = "changed"
    else:
        status = "unseen"
    # Report stricter page coverage independently. A missing page is not evidence of no activity.
    old = {p["call"]: p["exact"] for p in hit["followups"]}
    _require(all(not p["exact"] or old.get(p["call"]) is True for p in later))
    _require(all(hit[k] == source[k] for k in ("call", "turn", "visible_from")))
    _require(hit["code"] == "log_" + source["defect"])
    return {
        **{k: source[k] for k in ("call", "turn", "visible_from", "service", "field", "defect")},
        "status": status,
        "pages": references,
        "claims": _claims(
            report, problem.service, {p[1]["pod_name"] for p in same_service}, problem.params["pod_name"]
        ),
    }


def _audit(raw):
    _require(not grading_feedback.FIELDS.intersection(raw))
    trace = trajectory.review(raw)
    history = holmes_io.evidence_history(raw)
    report = trajectory.parse_report(raw)
    _require(history and report and trace["state"] in {"review", "no_flags"})
    checked = tool_followup.audit(raw)
    _require(checked["state"] == "ready")
    hits = {r["call"]: r for r in checked["rows"] if r["code"].startswith("log_")}
    sources = (log_arguments.inspect(raw, trace) or {}).get("rows", [])
    _require(hits.keys() == {r["call"] for r in sources})
    if not sources:
        return []
    requests = {q["id"]: q for m in history for q in m.get("tool_calls") or ()}
    replies = {m["tool_call_id"]: m for m in history if m.get("role") == "tool"}
    pages = _pages(raw, trace, {s["service"] for s in sources}, requests, replies)
    return [_row(raw, report, r, hits[r["call"]], requests, replies, pages) for r in sources]


def audit(raw):
    """Return local service names, categories, counts and coordinates, never a proposed diagnosis."""
    try:
        return {"state": "ready", "rows": _audit(raw)}
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError, OverflowError):
        return {"state": "abstain", "rows": []}
