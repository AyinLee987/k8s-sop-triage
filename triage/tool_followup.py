"""Look for specific evidence after a supported error. No inferred model intent, score or new requests."""

from __future__ import annotations

from triage import (
    endpoint_binding,
    endpoint_repair,
    endpoint_retry,
    holmes_io,
    log_arguments,
    log_funnel,
    query_arguments,
    query_review,
    tool_evidence,
    tool_localization,
    trajectory,
    turn_replay,
)


def _verified(raw, requests, replies, number, params, *, expected="success"):
    call = raw["tool_calls"][number - 1]
    cid = call["tool_call_id"]
    reply = replies[cid]
    result, name = call["result"], call["tool_name"]
    if (
        reply.get("name") != name
        or result.get("status") != expected
        or not isinstance(result.get("params"), dict)
        or not isinstance(result.get("data"), str)
        or not query_arguments.receipt_consistent(call, requests[cid], reply)
        or tool_evidence.result_problem(call, params, message=reply)
    ):
        return False
    state, body = turn_replay.visible_body(params, reply, name, replay_mode=raw.get("endpoint_feedback_mode"))
    return state == "verified" and body == result["data"].replace("\r\n", "\n")


def _log(raw, requests, replies, row):
    followups = []
    for check in row["comparisons"]:
        number = check["call"]
        result = raw["tool_calls"][number - 1]["result"]
        params = result["params"]
        # inspect already verifies the request against the exact saved
        # parameters, log target and footer. Also bind the full visible body.
        if _verified(raw, requests, replies, number, params) and log_funnel.visible_totals(
            params, result["data"]
        ):
            followups.append(check)
    if row["defect"] == "missing_value":
        status = "unknown_value"
    elif any(item["exact"] for item in followups):
        status = "exact"
    else:
        status = "changed" if followups else "unseen"
    return {"status": status, "followups": followups}


def _endpoints(raw, trace, messages, requests, replies):
    indices = {c["tool_call_id"]: i for i, c in enumerate(raw["tool_calls"], 1)}
    scan = endpoint_retry.scan(messages, indices, replay_mode=raw.get("endpoint_feedback_mode"))
    observations = {r["call"]: r for r in scan["observations"]}
    decisions = {r["call"]: r for r in scan["decisions"]}
    # Keep the reported diagnostic, but a scope veto must also reach the
    # two field checks. Merely dropping its draft would allow a fuzzy match.
    plans = {
        p.summary["call"]: p for p in endpoint_repair.proposals(raw, trace) if p.params or p.scope_unverified
    }
    originals = {n: raw["tool_calls"][n - 1]["result"]["params"]["jq_expr"] for n in plans}
    responses = {}
    for row, pair in query_review._bound_queries(raw, trace):
        n = row["call"]
        if n not in decisions or not pair or row["category"] != "nonempty":
            continue
        observation = observations[n]
        if (
            observation["category"] == "nonempty"
            and not observation.get("inconsistent")
            and _verified(raw, requests, replies, n, pair[0])
        ):
            responses[n] = pair
    return decisions, observations, plans, responses, originals


def _witness(targets, params, data, reply, plan, original, *, matching):
    """Check one response without assuming that it was prompted by the error."""
    if plan is not None and plan.scope_unverified:
        return None
    exact = plan is not None and holmes_io._same_json(plan.params, params)
    if exact and "slice_ports" in plan.summary["edits"]:
        # Generated bindings are outside the ordinary projection grammar.
        found = endpoint_binding.fields(original, data)
        expr = original
    elif matching:
        found = [
            field
            for field, key in (("addresses", "addresses"), ("ports", "slices_with_ports"))
            if reply.get(key)
        ]
        expr = params["jq_expr"]
    else:
        return None
    fields = [field for field in targets if field in found]
    if not fields:
        return None
    try:
        ready = endpoint_binding.ready_check(expr, data)
    except ValueError:
        return None
    return fields, ready, exact


def _endpoint(number, decisions, observations, plans, responses, originals):
    request = decisions[number]
    targets = []
    if request["address"] in ("strings", "string_index"):
        targets.append("addresses")
    if request["ports"] not in ("unknown", "not_read"):
        targets.append("ports")
    if not targets:
        raise ValueError("missing endpoint projection")
    followups = []
    plan = plans.get(number)
    for other, (params, data) in responses.items():
        decision, reply = decisions[other], observations[other]
        if decision["turn"] < observations[number]["visible_from"]:
            continue
        evidence = _witness(
            targets, params, data, reply, plan, originals.get(number), matching=number in decision["prior"]
        )
        if not evidence:
            continue
        fields, ready, exact = evidence
        followups.append(
            {
                "call": other,
                "turn": decision["turn"],
                "visible_from": reply["visible_from"],
                "fields": fields,
                "exact": exact,
                "ready_label": ready,
            }
        )
    # Never union address and port evidence across snapshots.
    full = [item for item in followups if item["fields"] == targets]
    if full:
        status = "exact" if any(item["exact"] for item in full) else "fields"
    else:
        status = "partial" if followups else "unseen"
    result = {"targets": targets, "status": status, "followups": followups}
    if sources := observations[number].get("possible_sources"):
        result["possible_sources"] = sources
    return result


def _audit(raw, found):
    """Use only the localization just computed for this record."""
    if found["state"] != "ready":
        return {"state": "abstain", "rows": []}
    trace = trajectory.review(raw)
    messages = holmes_io.evidence_history(raw)
    requests, replies = holmes_io.completed_tools(messages)
    logs = {r["call"]: r for r in (log_arguments.inspect(raw, trace) or {}).get("rows", [])}
    endpoints = None
    rows = []
    for hit in found["hits"]:
        number = hit["call"]
        if hit["code"].startswith("log_"):
            detail = _log(raw, requests, replies, logs[number])
        elif hit["code"] in ("jq_index", "jq_iterate"):
            if endpoints is None:
                endpoints = _endpoints(raw, trace, messages, requests, replies)
            detail = _endpoint(number, *endpoints)
        else:
            detail = {"status": "unsupported", "followups": []}
        detail["followups"].sort(key=lambda r: (r["visible_from"], r["turn"], r["call"]))
        rows.append({**hit, **detail})
    return {"state": "ready", "rows": rows}


def audit(raw):
    """Only local post-investigation summaries. A different snapshot cannot prove the effect of an edit."""
    try:
        return _audit(raw, tool_localization.locate(raw))
    except (AttributeError, ValueError, TypeError, KeyError, IndexError, RecursionError):
        return {"state": "abstain", "rows": []}
