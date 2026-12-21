"""Choose a complete checkout-refusal witness without deleting competing requests.

Private request IDs are used only during grouping. The running check needs one
example per page. The report check needs one candidate per business request,
including a candidate that will fail its final selection check.
"""

from __future__ import annotations

from triage import card_refusal, cart_request_review, latency_filters, tool_coach
from triage import visible_failures as vf


def examples(arrivals, pages, facts, conflicts, *, per_page=False, completion_times=None):
    by_issue = {pos["issued"]: (req, reply) for pos, req, reply in arrivals}
    admissible = {}

    def rank(ref):
        issued = ref["issued"]
        if issued not in admissible:
            page = cart_request_review._page(*by_issue[issued])
            admissible[issued] = bool(page and latency_filters.admitted(page[0], page[2]))
        return not admissible[issued], ref["visible_from"], issued

    found = {}
    for pos, page, counts in pages:
        keys = {v[vf._DONE]: k for k, v in page.items() if vf._DONE in v}
        if completion_times is not None:
            for line, key in keys.items():
                completion_times[pos["issued"], line] = facts[key, vf._DONE].get("timestamp")
        for item in vf._observations(page, facts, conflicts):
            if (item.method, item.path, item.status) != ("POST", "/cart/checkout", 500):
                continue
            if (
                item.error_line is None
                or item.error_line >= item.completion_line
                or not card_refusal.reason_matches(item.reason)
            ):
                continue
            key = pos["issued"] if per_page else keys[item.completion_line]
            ref = {
                **pos,
                "kind": "card_rejection",
                "path": item.path,
                "count": 1,
                "shown": counts["shown"],
                "omitted": counts["available"] - counts["shown"],
                "error_line": item.error_line,
                "completion_lines": [item.completion_line],
            }
            if key not in found or (not per_page and rank(ref) < rank(found[key])):
                found[key] = ref
    return found


def archived_choices(record, observations):
    """Resolve duplicate refusal locations only. Do not reorder burst observations."""
    from triage.holmes_io import evidence_history

    copies = {}
    for event, failed in observations:
        for req, (_, _, refused) in failed.items():
            if refused:
                copies.setdefault(req, []).append(event["call"])
    repeated = {req: calls for req, calls in copies.items() if len(calls) > 1}
    if not repeated:
        return {}
    # Restrict the check to the supplied observations. Full transcripts can
    # contain later pages outside the prefix being reviewed.
    try:
        allowed = {event["call"]: event["visible_from"] for event, _ in observations}
        archived = {tool["tool_call_id"]: i for i, tool in enumerate(record["tool_calls"], 1)}
        arrivals = []
        issue_to_call = {}
        for pos, command, reply in tool_coach._arrivals(evidence_history(record), latest_only=False):
            call = archived.get(command["id"])
            if call in allowed and allowed[call] == pos["visible_from"]:
                arrivals.append((pos, command, reply))
                issue_to_call[pos["issued"]] = call
        pages, facts, conflicts = cart_request_review._read_pages(arrivals)
        chosen = examples(arrivals, pages, facts, conflicts)
        sent = {call: issue for issue, call in issue_to_call.items()}
        result = {}
        for req, calls in repeated.items():
            ref = chosen.get(req)
            if ref and (call := issue_to_call[ref["issued"]]) in calls:
                result[req] = call
            elif all(c in sent for c in calls):
                # Even if no strict witness exists, a parallel legacy copy
                # must not win just because it was archived first.
                result[req] = min(calls, key=lambda c: (allowed[c], sent[c]))
        return result
    except cart_request_review._INVALID:
        # Legacy records without fully indexed tool calls keep their original
        # candidate. The consumer must still verify it before citing or editing.
        return {}
