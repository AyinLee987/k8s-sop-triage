"""Did a visible GET /cart failure later acquire caller evidence?

A hint, an action matching its text, and a verified reply are separate
observations. This module only reads completed, checked cart experiments.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from triage import (
    cart_exclusion,
    cart_exclusion_retry,
    cart_feedback,
    cart_hint_followup,
    cart_request_review,
    cart_retry_evidence,
    cart_rpc_review,
    holmes_io,
    log_pages,
    log_preview,
    query_arguments,
    tool_coach,
)
from triage import visible_failures as vf
from triage.log_time import timestamp_ns


@dataclass(frozen=True, repr=False)
class _Hit:
    ref: dict
    params: dict
    clock: int | None
    completion: str
    error: str | None


def _clock(params, body):
    """Require fixed, closed bounds and the formatter's verified UTC clock."""
    _, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    if any(
        timestamp_ns(params.get(k)) is None for k in ("start_time", "end_time")
    ) or not log_pages._time_bounds(params, footer, require_closed=True):
        return None
    line = next((s for s in footer.splitlines() if s.startswith("- Query executed at: ")), None)
    return timestamp_ns(line.split()[-2]) if line else None


def _pages(data, sources):
    archive = {c["tool_call_id"]: (i, c) for i, c in enumerate(data["tool_calls"], 1)}
    messages = holmes_io.evidence_history(data)
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    # Within a visibility tie a pre-existing call must precede any reaction.
    arrivals.sort(key=lambda a: (a[0]["visible_from"], a[0]["issued"]))
    seen = set()
    for pos, req, reply in arrivals:
        if req["function"]["name"] != cart_feedback.TOOL:
            continue
        call, receipt = archive[req["id"]]
        if receipt["result"]["status"] != "success":
            continue
        if not query_arguments.receipt_consistent(receipt, req, reply):
            raise ValueError("ambiguous log receipt")
        if not (page := cart_request_review._page(req, reply)):
            continue
        params, body, text, _ = page
        ref = {"call": call, "turn": pos["turn"], "visible_from": pos["visible_from"]}
        if call in sources:
            seen.add(call)
        yield ref, params, text, _clock(params, body)
    if seen != sources:
        raise ValueError("unverified hint source")


def _collect(data, sources):
    # Keep the original single-page anchors even if a later identity
    # contradiction withdraws a previously plausible pair.
    hints, pairs = defaultdict(list), defaultdict(list)
    identities, facts, conflicts = {}, {}, set()
    for ref, params, text, clock in _pages(data, sources):
        pod = params["pod_name"]
        vf._collect(text, pod, pod, identities, facts, conflicts, check_start=True, single_stream=True)
        lines = [s.removeprefix(f"{pod}/server: ") for s in text.splitlines()]
        for obs in vf.current_page(text, params):
            if (obs.method, obs.path, obs.status) != ("GET", "/cart", 500):
                continue
            done = lines[obs.completion_line - 1]
            key = holmes_io.parse_object(done)["http.req.id"]
            cite = {**ref, "completion_line": obs.completion_line}
            if ref["call"] in sources:
                hints[key].append(_Hit(cite, params, clock, done, None))
            elif (group := cart_rpc_review._group(obs))[0] == "caller":
                cite.update(error_line=obs.error_line, rpc=group[1], code=group[2])
                pairs[key].append(_Hit(cite, params, clock, done, lines[obs.error_line - 1]))
    for key in hints:
        # A start seen on another page can veto a pair, never complete one.
        if pairs[key] and (start := facts.get((key, vf._START))):
            began = timestamp_ns(start.get("timestamp"))
            error = timestamp_ns(facts[key, vf._ERROR].get("timestamp"))
            if began is None or error is None or began > error:
                conflicts.add(key)
    return hints, pairs, conflicts


def _method(anchor, pair):
    """Compare only the visible pair, without assuming both reads saw one snapshot."""
    before, after = anchor.params, pair.params
    if anchor.completion != pair.completion or any(
        before[k] != after[k] for k in ("pod_name", "namespace", "start_time", "end_time")
    ):
        return None
    if anchor.clock is None or pair.clock is None:
        return None
    if pair.ref["turn"] >= anchor.ref["visible_from"] and pair.clock < anchor.clock:
        return None
    # Never compile or evaluate a saved expression. Reject literal
    # contradictions on the two actual witnesses.
    lines = (pair.error, pair.completion)
    include = cart_exclusion._literal_branches(after["filter"])
    if include and any(not any(t in s.lower() for t in include) for s in lines):
        return None
    if after["filter"] == before["filter"] and not cart_exclusion_retry._admitted("\n".join(lines), after):
        return None
    if holmes_io._same_json(after, {**before, "exclude_filter": None}):
        return "open"
    if after["exclude_filter"] == cart_exclusion_retry._replacement(before):
        keep = [s for s in cart_exclusion._terms(before) if s != "ping"]
        if any(cart_retry_evidence._WORD.search(s) or any(t in s.lower() for t in keep) for s in lines):
            return None
        if holmes_io._same_json(after, {**before, "exclude_filter": after["exclude_filter"]}):
            return "narrow"
    else:
        exclude = cart_exclusion._terms(after) or ()
        if any(t in s.lower() for t in exclude for s in lines):
            return None
    return "other"


def _result(anchors, candidates, conflict):
    if conflict:
        return {"state": "conflict"}
    if not candidates:
        return {"state": "unresolved" if any(h.clock is not None for h in anchors) else "unverified"}
    # The earliest paired page takes precedence. A later replay of known
    # evidence cannot earn new credit, even when its scope is a better match.
    pair = candidates[0]
    first = anchors[0].ref["visible_from"]
    if pair.ref["visible_from"] <= first:
        state = "already_visible"
    elif pair.ref["turn"] < first:
        state = "issued_before_hint"
    else:
        state = "recovered"
    cutoff = pair.ref["turn"] if state == "recovered" else first
    match = None
    for anchor in anchors:
        if anchor.ref["visible_from"] > cutoff:
            break
        if method := _method(anchor, pair):
            # Prefer an exact one-field change to another eligible query.
            # Identical repeated hints still contribute only one location.
            if match is None or method != "other":
                match = {**pair.ref, "method": method, "hint_call": anchor.ref["call"]}
            if method != "other":
                break
    return {"state": state, "evidence": match} if match else {"state": "unverified"}


def followup(data):
    """Return the verified hint counters and one row per distinct hinted request.

    Only 'recovered' denotes a new same-window pair from a request issued
    after a matching hint became visible. No result implies causation, the
    absence of an error, or complete log coverage.
    """
    try:
        events = cart_hint_followup.audit(data)
        sources = {r["call"] for r in events if r["kind"] == "ping"}
        if not sources:
            return events, []
        hints, pairs, conflicts = _collect(data, sources)
        return events, [
            {"hints": [h.ref for h in anchors], **_result(anchors, pairs[key], key in conflicts)}
            for key, anchors in hints.items()
        ]
    except cart_request_review._INVALID:
        raise ValueError("cannot verify cart recovery history") from None


def audit(data):
    """Only the request-level results, never identifiers or raw log text."""
    return followup(data)[1]
