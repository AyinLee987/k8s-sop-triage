"""Check an unqualified HTTP denial after a verified frontend log correction.

The host supplies the adopted issue number. A displayed completion can refute a
global statement even if the later equivalent request has no verifiable page.
Neither observation establishes the current status or the cause of a failure.
"""

from __future__ import annotations

from triage import (
    cart_claim,
    cart_request_review,
    diagnosis_draft,
    dispatch_review,
    holmes_io,
    log_arguments,
    log_control,
    log_recheck,
    log_retry,
    query_review,
    tool_coach,
    tool_evidence,
    visible_claims,
    visible_failures,
)


def _denial(answer, pod):
    if not cart_claim._pending_answer(answer):
        return None
    # No prose outside the object. It might qualify the denial.
    report = holmes_io.parse_object(answer["content"])
    if not holmes_io._same_json(report, report) or not diagnosis_draft._v4(report):
        return None
    candidates = []
    for index, item in enumerate(report["not_causes"]):
        target = visible_claims.frontend_target(item["object"])
        if not target or target["pod"] not in (None, pod):
            continue
        span = visible_claims.denial(item["why"])
        if span and span["measure"] in ("http_500", "http_5xx"):
            candidates.append((index, span["measure"]))
    return candidates[0] if len(candidates) == 1 else None


def _ref(pos):
    return {"turn": pos["turn"], "issued": pos["issued"]}


def _witness(arrivals, start, params, measure):
    eligible = set()
    for pos, request, reply in arrivals:
        if pos["issued"] != start["issued"] and pos["turn"] <= start["turn"]:
            continue
        fn = request["function"]
        if fn["name"] != log_retry.TOOL or not tool_evidence.parameters_match(
            log_retry.TOOL, query_review._object(fn["arguments"]), params
        ):
            continue
        page = log_recheck._observation(request, reply, params)
        if page["state"] == "nonempty" and not page["multiple_containers"]:
            eligible.add(pos["issued"])
    if not eligible:
        return None
    # Other verified pages can veto a conflicting request identity, but cannot
    # serve as witnesses for this chain. Do not join rows from different pages.
    pages, facts, conflicts = cart_request_review._read_pages(arrivals, fill_log_default=True)
    for pos, page, _ in pages:
        if pos["issued"] not in eligible:
            continue
        for obs in visible_failures._observations(page, facts, conflicts):
            if obs.status == 500 or (measure == "http_5xx" and 500 <= obs.status < 600):
                return {**_ref(pos), "completion_line": obs.completion_line}
    return None


def review(messages, *, source):
    """Return only claim and evidence coordinates, never the draft or log text."""
    try:
        if type(source) is not int or source < 1:
            return None
        dispatch_review._inventory(messages)
        arrivals = tool_coach._arrivals(messages[:-1], latest_only=False)
        ((start, request, _),) = [entry for entry in arrivals if entry[0]["issued"] == source]
        fn = request["function"]
        params = query_review._object(fn["arguments"])
        if fn["name"] != log_retry.TOOL or log_arguments._scope(params) != "frontend":
            return None
        pod = params["pod_name"]
        if not log_control._identified(params["namespace"], pod, "frontend"):
            return None
        claim = _denial(messages[-1], pod)
        if not claim:
            return None
        index, measure = claim
        witness = _witness(arrivals, start, params, measure)
        follow = log_recheck.review(messages, source=source)
        missing = [
            _ref(row) for row in (follow or {}).get("last", ()) if row["state"] in ("unverified", "repeat_text")
        ]
        if not witness and not missing:
            return None
        return {
            "version": 1,
            "source": source,
            "field": f"not_causes.{index}.why",
            "measure": measure,
            "state": "counterexample" if witness else "incomplete",
            "witness": witness,
            "missing": missing,
        }
    except dispatch_review._INVALID:
        return None
