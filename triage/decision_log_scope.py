"""Cross-check one exclusion field against previously displayed pages at handoff.

The field may rely on other evidence. An omission is a property of one display,
not a finding of missed errors. No archive, model reasoning or edits are used.
"""

from __future__ import annotations

from triage import (
    cart_claim,
    cart_request_review,
    decision_format,
    dispatch_review,
    log_coverage,
    log_funnel,
    log_stages,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
    visible_claims,
    visible_failures,
    wording,
)

_LOG = "fetch_pod_logs"


def _partial_claim(item):
    # Preserve the old reviewer's service/replica checks. Also require the
    # narrower wording test so a condition or quotation cannot become a claim.
    scope = log_coverage._claim(item)
    if not scope:
        return None
    why = item["why"]
    matches = list(wording._LOG.finditer(why))
    if len(matches) != 1 or why.count("日志") != 1:
        return None
    start, end = matches[0].span("claim")
    if wording._observations(why, start, end):
        return (*scope, [start, end])


def _partial_page(req, reply):
    fn = req["function"]
    if (
        fn["name"] != _LOG
        or reply.get("name") != _LOG
        or reply.get("status", "success") != "success"
        or not tool_retry_context._plain(req, reply)
    ):
        return None
    params = query_review._object(fn["arguments"])
    service = log_stages._scope(params)
    if not service or len(params["pod_name"]) > 63:
        return None
    state, text = turn_replay.visible_body(params, reply, _LOG)
    if state != "verified" or not (page := log_funnel.visible_totals(params, text)):
        return None
    if page["available"] <= page["shown"]:
        return None
    return (
        service,
        params["pod_name"],
        {key: page[key] for key in ("shown", "available", "multiple_containers")},
    )


def _partials(arrivals):
    for pos, req, reply in arrivals:
        try:
            if page := _partial_page(req, reply):
                service, pod, numbers = page
                yield service, pod, {**pos, **numbers}
        except tool_coach._INVALID:
            continue


def _pairs(arrivals):
    # Inspect the full visible prefix for conflicts, but never pair across pages.
    pages, facts, conflicts = cart_request_review._read_pages(arrivals)
    by_issue = {pos["issued"]: req for pos, req, _ in arrivals}
    for pos, page, _ in pages:
        for item in visible_failures._observations(page, facts, conflicts):
            if item.status != 500 or item.error_line is None or item.error_line >= item.completion_line:
                continue
            req = by_issue[pos["issued"]]
            pod = query_review._object(req["function"]["arguments"])["pod_name"]
            yield pod, {**pos, "error_line": item.error_line, "completion_line": item.completion_line}


def _order(row):
    return row["visible_from"], row["issued"]


def review(history, pending):
    """Called only with a verified single investigation and the current unsigned draft."""
    try:
        if not history or history[-1]["role"] != "tool" or len(pending["content"]) > 131072:
            return []
        state = decision_format.inspect(pending)
        if not state or state["final"] != "complete" or not (report := cart_claim._report(pending)):
            return []
        turn, _ = dispatch_review._inventory([*history, pending])
        arrivals = list(tool_coach._arrivals(history, latest_only=False))
        parts = pairs = None
        found = []
        for index, item in enumerate(report.get("not_causes", [])):
            base = {"turn": turn, "field": f"not_causes.{index}.why"}
            if claim := _partial_claim(item):
                service, pod, span = claim
                if parts is None:
                    parts = list(_partials(arrivals))
                pages = [p for s, name, p in parts if s == service and (not pod or name == pod)]
                if pages:
                    found.append(
                        {
                            **base,
                            "kind": "partial_display",
                            "service": service,
                            "span": span,
                            "pages": sorted(pages, key=_order),
                        }
                    )
            target = visible_claims.frontend_target(item["object"])
            if not target or not (denial := visible_claims.denial(item.get("why"))):
                continue
            if pairs is None:
                pairs = list(_pairs(arrivals))
            candidates = [p for name, p in pairs if not target["pod"] or name == target["pod"].lower()]
            if candidates:
                found.append(
                    {
                        **base,
                        "kind": "visible_pair",
                        "service": "frontend",
                        "measure": denial["measure"],
                        "span": [denial["start"], denial["end"]],
                        "pages": [min(candidates, key=_order)],
                    }
                )
        dispatch_review._require(
            all(0 < p["turn"] < p["visible_from"] <= turn for r in found for p in r["pages"])
        )
        return found
    except dispatch_review._INVALID:
        return []
